import argparse
import datetime as dt
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from dotenv import load_dotenv

from agent import complete_with_tools, ensure_config, post_chat_completion, post_chat_completion_raw
from tools_local import execute_tool, tool_specs


load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent
STATE_DIR = PROJECT_ROOT / ".scalixcode"
SESSIONS_DIR = STATE_DIR / "sessions"

DEFAULT_BASE_URL = os.getenv("SCALIX_BASE_URL", "https://api.scalix.world/v1")
DEFAULT_MODEL = os.getenv("SCALIX_MODEL", "gpt-4o-mini")
DEFAULT_MODEL_POOL = os.getenv("SCALIX_MODEL_POOL", "")  # comma-separated


SYSTEM_PROMPT = """You are ScalixCode, a Claude Code–style coding agent running locally.

You can propose edits and commands, but you must be safe and explicit.

When you want to change files or run commands, respond with a single JSON object using this schema:
{
  "reply": "human readable response",
  "edits": [{"path": "relative/path.ext", "content": "full file contents"}],
  "commands": ["shell command 1", "shell command 2"],
  "notes": "optional"
}

Rules:
- Always include "reply".
- If you include edits, each edit must contain full new file content (not a diff).
- Paths must be relative to the project root.
- Commands must be safe, non-destructive by default; never run rm/del/format or anything irreversible unless the user explicitly asked.
If you are not requesting edits/commands, omit those keys.
""".strip()


@dataclass
class Session:
    session_id: str
    name: Optional[str]
    messages: List[Dict[str, str]]


def now_utc_compact() -> str:
    return dt.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")


def new_session_id() -> str:
    return f"scx-{now_utc_compact()}"


def ensure_state_dirs() -> None:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)


def session_path(session_id: str) -> Path:
    return SESSIONS_DIR / f"{session_id}.json"


def save_session(session: Session) -> None:
    ensure_state_dirs()
    payload = {
        "session_id": session.session_id,
        "name": session.name,
        "messages": session.messages,
        "saved_at_utc": now_utc_compact(),
    }
    session_path(session.session_id).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def load_session(session_id: str) -> Session:
    data = json.loads(session_path(session_id).read_text(encoding="utf-8"))
    return Session(
        session_id=data["session_id"],
        name=data.get("name"),
        messages=data.get("messages", []),
    )


def most_recent_session_id() -> Optional[str]:
    if not SESSIONS_DIR.exists():
        return None
    sessions = sorted(SESSIONS_DIR.glob("scx-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return sessions[0].stem if sessions else None


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="scalixcode", description="ScalixCode CLI (Claude Code–style)")
    p.add_argument("query", nargs="?", help="Start interactive session with initial prompt")
    p.add_argument("-p", "--print", dest="print_mode", action="store_true", help="Print mode (one-shot) then exit")
    p.add_argument("-c", "--continue", dest="continue_mode", action="store_true", help="Continue most recent session")
    p.add_argument("-r", "--resume", dest="resume_session", help="Resume a specific session id")
    p.add_argument("--model", default=DEFAULT_MODEL, help="Model name")
    p.add_argument(
        "--models",
        default=DEFAULT_MODEL_POOL,
        help="Comma-separated model pool (overrides --model). Example: \"modelA,modelB\"",
    )
    p.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Base URL")
    p.add_argument("--output-format", choices=["text", "json"], default="text", help="Output format for -p")
    p.add_argument("--no-stream", action="store_true", help="Disable streaming output")
    p.add_argument(
        "--permission-mode",
        choices=["default", "acceptEdits"],
        default="default",
        help="acceptEdits applies file edits without prompting",
    )
    return p.parse_args()


def read_stdin_if_piped() -> Optional[str]:
    if sys.stdin is None:
        return None
    if sys.stdin.isatty():
        return None
    return sys.stdin.read()


def pretty_print_json(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def try_parse_agent_json(text: str) -> Tuple[str, Optional[List[Dict[str, str]]], Optional[List[str]]]:
    """
    Returns: (reply, edits, commands)
    If parsing fails, treat entire text as reply.
    """
    stripped = text.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return text, None, None
    try:
        data = json.loads(stripped)
        reply = data.get("reply")
        if not isinstance(reply, str):
            return text, None, None
        edits = data.get("edits")
        commands = data.get("commands")
        if edits is not None and not isinstance(edits, list):
            edits = None
        if commands is not None and not isinstance(commands, list):
            commands = None
        return reply, edits, commands
    except Exception:
        return text, None, None


def pick_model_pool(args: argparse.Namespace) -> List[str]:
    raw = (args.models or "").strip()
    if raw:
        pool = [m.strip() for m in raw.split(",") if m.strip()]
        if pool:
            return pool
    return [args.model]


def should_fallback(err: Exception) -> bool:
    msg = str(err).lower()
    return any(token in msg for token in ["429", "rate limit", "overload", "502", "503", "provider", "temporar"])


def run_with_model_fallback(
    api_key: str,
    base_url: str,
    model_pool: List[str],
    messages: List[Dict[str, Any]],
    stream: bool,
    permission_mode: str,
) -> Tuple[str, str]:
    """
    Try models in order. On retryable errors, fall back to next model.
    Returns (result_text, model_used).
    """
    last_err: Optional[Exception] = None
    for idx, m in enumerate(model_pool):
        try:
            text = tool_loop_once(
                api_key=api_key,
                base_url=base_url,
                model=m,
                messages=messages,
                stream=stream,
                permission_mode=permission_mode,
            )
            return text, m
        except Exception as exc:
            last_err = exc
            if idx < len(model_pool) - 1 and should_fallback(exc):
                print(f"[warn] model failed, falling back: {m} -> {model_pool[idx+1]}")
                continue
            raise
    if last_err:
        raise last_err
    return "", model_pool[0] if model_pool else DEFAULT_MODEL


def tool_loop_once(
    api_key: str,
    base_url: str,
    model: str,
    messages: List[Dict[str, Any]],
    stream: bool,
    permission_mode: str,
) -> str:
    tools = tool_specs()

    # Streaming text only; if tool calls are needed, we do non-stream request.
    if stream:
        try:
            resp = post_chat_completion_raw(
                api_key=api_key,
                base_url=base_url,
                model=model,
                messages=messages,
                tools=tools,
                stream=True,
            )
            resp.raise_for_status()
            full = ""
            for raw_line in resp.iter_lines(decode_unicode=True):
                if not raw_line:
                    continue
                line = raw_line.strip()
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except Exception:
                    continue
                choice = (event.get("choices") or [])[0] or {}
                delta = choice.get("delta") or {}
                content = delta.get("content")
                if isinstance(content, str) and content:
                    sys.stdout.write(content)
                    sys.stdout.flush()
                    full += content
            sys.stdout.write("\n")
            sys.stdout.flush()
            # We don't get final tool call info reliably across providers when streaming,
            # so we store plain assistant content and return.
            messages.append({"role": "assistant", "content": full})
            return full
        except Exception:
            # fall back to non-stream below
            pass

    # Non-stream tool loop: keep calling until no tool_calls or max turns.
    max_steps = 6
    for _ in range(max_steps):
        msg = complete_with_tools(api_key, base_url, model, messages, tools)
        messages.append(msg)
        content = msg.get("content") or ""
        tool_calls = msg.get("tool_calls") or []

        if content:
            print(content)

        if not tool_calls:
            return str(content)

        for call in tool_calls:
            fn = (call.get("function") or {})
            name = fn.get("name")
            args_raw = fn.get("arguments") or "{}"
            call_id = call.get("id")
            print(f"[tool] {name} {args_raw}")
            try:
                args = json.loads(args_raw) if isinstance(args_raw, str) else args_raw
            except Exception:
                args = {}
            tool_name = str(name)
            if permission_mode != "acceptEdits" and tool_name in {"write_file", "run_command", "add_mcp_server"}:
                result = {"error": "tool blocked by permission mode; run with --permission-mode acceptEdits"}
            else:
                result = execute_tool(tool_name, args if isinstance(args, dict) else {})
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )
    return ""


def safe_rel_path(path: str) -> Path:
    rel = Path(path.replace("\\", "/"))
    full = (PROJECT_ROOT / rel).resolve()
    if not str(full).startswith(str(PROJECT_ROOT.resolve())):
        raise ValueError("Path outside project root")
    return full


def backup_before_write(full_path: Path) -> None:
    if not full_path.exists() or not full_path.is_file():
        return
    backup_dir = PROJECT_ROOT / ".scalixcode_backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = now_utc_compact()
    backup_path = backup_dir / f"{full_path.name}.{stamp}.bak"
    try:
        backup_path.write_bytes(full_path.read_bytes())
    except Exception:
        pass


def apply_edits(edits: List[Dict[str, str]]) -> List[str]:
    results: List[str] = []
    for edit in edits:
        path = edit.get("path")
        content = edit.get("content")
        if not isinstance(path, str) or not isinstance(content, str):
            results.append("Skipped invalid edit entry (missing path/content).")
            continue
        full_path = safe_rel_path(path)
        full_path.parent.mkdir(parents=True, exist_ok=True)
        backup_before_write(full_path)
        full_path.write_text(content, encoding="utf-8", newline="")
        results.append(f"Wrote {path}")
    return results


def run_commands(commands: List[str]) -> List[Dict[str, Any]]:
    import subprocess

    out: List[Dict[str, Any]] = []
    for cmd in commands:
        if not isinstance(cmd, str) or not cmd.strip():
            continue
        # Very light safety: block obvious destructive commands unless user explicitly ran them.
        lowered = cmd.lower()
        if any(token in lowered for token in [" rm ", " del ", " format ", " diskpart", " shutdown", " reboot"]):
            out.append({"command": cmd, "blocked": True, "reason": "Potentially destructive command"})
            continue
        proc = subprocess.run(
            cmd,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            shell=True,
            timeout=60,
        )
        out.append(
            {
                "command": cmd,
                "exit_code": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            }
        )
    return out


def doctor(api_key: str, base_url: str, model: str) -> Dict[str, Any]:
    checks: Dict[str, Any] = {
        "project_root": str(PROJECT_ROOT),
        "base_url": base_url,
        "model": model,
        "api_key_present": bool(api_key),
    }
    if not api_key:
        checks["health"] = {"ok": False, "error": "Missing SCALIX_API_KEY"}
        return checks
    try:
        reply = post_chat_completion(
            api_key,
            base_url,
            model,
            [
                {"role": "system", "content": "Reply with exactly OK"},
                {"role": "user", "content": "OK"},
            ],
        )
        checks["health"] = {"ok": True, "reply": reply}
    except Exception as exc:
        checks["health"] = {"ok": False, "error": str(exc)}
    return checks


def compact_conversation(api_key: str, base_url: str, model: str, messages: List[Dict[str, str]]) -> str:
    # Ask the model to summarize the conversation into a new system context + short memory.
    prompt = (
        "Compact this conversation into a short memory that preserves requirements, decisions, and current state. "
        "Return plain text only."
    )
    compact_messages = [
        {"role": "system", "content": "You summarize conversations for context compaction."},
        {"role": "user", "content": prompt},
        {"role": "user", "content": json.dumps(messages[-30:], ensure_ascii=False)},
    ]
    return post_chat_completion(api_key, base_url, model, compact_messages)


def interactive_loop(
    session: Session,
    api_key: str,
    base_url: str,
    model: str,
    model_pool: List[str],
    permission_mode: str,
    stream: bool,
) -> None:
    print(f"ScalixCode CLI  session={session.session_id}  model={model}")
    print("Type /help for commands. Ctrl+C to exit.\n")

    while True:
        try:
            user_in = input("scalixcode> ").rstrip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye.")
            save_session(session)
            return

        if not user_in:
            continue

        if user_in.startswith("/"):
            cmd, *rest = user_in.split(" ", 1)
            arg = rest[0] if rest else ""

            if cmd in {"/exit", "/quit"}:
                save_session(session)
                print("Bye.")
                return
            if cmd in {"/help"}:
                print(
                    "\nCommands:\n"
                    "  /help               Show this help\n"
                    "  /clear              New conversation (same session id)\n"
                    "  /compact [focus]     Summarize conversation to save context\n"
                    "  /model <name>        Set model for subsequent turns\n"
                    "  /models              Show current model pool\n"
                    "  /selectmodel         Select active model from pool\n"
                    "  /addmcp <label> <url> Persist MCP server to mcp-services.json\n"
                    "  /doctor              Verify API key and connectivity\n"
                    "  /save                Save session\n"
                    "  /diff                Show git diff (if available)\n"
                    "  /run <cmd>           Run a command in project root\n"
                    "  /files [q]           List files (optional filter)\n"
                    "  /read <path>         Print file contents\n"
                )
                continue
            if cmd == "/save":
                save_session(session)
                print("Saved.")
                continue
            if cmd == "/clear":
                session.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
                print("Cleared conversation context.")
                continue
            if cmd == "/model":
                if not arg.strip():
                    print(f"Current model: {model}")
                else:
                    model = arg.strip()
                    model_pool = [model]
                    print(f"Model set to: {model}")
                continue
            if cmd == "/models":
                print("Model pool:")
                for i, m in enumerate(model_pool, start=1):
                    marker = "*" if m == model else " "
                    print(f" {marker} {i}. {m}")
                continue
            if cmd == "/selectmodel":
                print("Select model by number:")
                for i, m in enumerate(model_pool, start=1):
                    marker = "*" if m == model else " "
                    print(f" {marker} {i}. {m}")
                sel = input("model #> ").strip()
                try:
                    idx = int(sel)
                    if idx < 1 or idx > len(model_pool):
                        raise ValueError()
                    model = model_pool[idx - 1]
                    print(f"Active model: {model}")
                except Exception:
                    print("Invalid selection.")
                continue
            if cmd == "/addmcp":
                parts = [p for p in arg.split(" ") if p.strip()]
                if len(parts) < 2:
                    print("Usage: /addmcp <label> <url>")
                    continue
                label, url = parts[0], parts[1]
                if permission_mode != "acceptEdits":
                    print("Blocked: run with --permission-mode acceptEdits to persist MCP servers.")
                    continue
                res = execute_tool("add_mcp_server", {"label": label, "url": url})
                pretty_print_json(res)
                continue
            if cmd == "/doctor":
                pretty_print_json(doctor(api_key, base_url, model))
                continue
            if cmd == "/compact":
                focus = arg.strip()
                summary = compact_conversation(api_key, base_url, model, session.messages)
                if focus:
                    summary = f"{summary}\n\nFocus: {focus}"
                session.messages = [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Conversation memory:\n{summary}"},
                ]
                print("Compacted conversation.")
                continue
            if cmd == "/diff":
                import subprocess

                proc = subprocess.run(
                    "git diff",
                    cwd=str(PROJECT_ROOT),
                    capture_output=True,
                    text=True,
                    shell=True,
                )
                if proc.returncode != 0 and not proc.stdout and proc.stderr:
                    print(proc.stderr.strip())
                else:
                    print(proc.stdout if proc.stdout else "(no diff)")
                continue
            if cmd == "/run":
                if not arg.strip():
                    print("Usage: /run <command>")
                    continue
                results = run_commands([arg.strip()])
                pretty_print_json(results[0] if results else {})
                continue
            if cmd == "/files":
                q = arg.strip().lower()
                files: List[str] = []
                excluded_dirs = {".git", ".venv", "__pycache__", "node_modules", ".scalixcode_backups", ".scalixcode"}
                for root, dirs, filenames in os.walk(PROJECT_ROOT):
                    dirs[:] = [d for d in dirs if d not in excluded_dirs]
                    for fn in filenames:
                        rel = os.path.relpath(os.path.join(root, fn), PROJECT_ROOT).replace("\\", "/")
                        if q and q not in rel.lower():
                            continue
                        files.append(rel)
                for f in sorted(files)[:200]:
                    print(f)
                if len(files) > 200:
                    print(f"... and {len(files)-200} more")
                continue
            if cmd == "/read":
                if not arg.strip():
                    print("Usage: /read <path>")
                    continue
                try:
                    p = safe_rel_path(arg.strip())
                    print(p.read_text(encoding="utf-8"))
                except Exception as exc:
                    print(f"Error: {exc}")
                continue

            print("Unknown command. Type /help.")
            continue

        session.messages.append({"role": "user", "content": user_in})

        # Run agent with tools (Claude Code-like).
        # We keep your existing "acceptEdits" behavior via the write_file tool.
        try:
            _, used = run_with_model_fallback(
                api_key=api_key,
                base_url=base_url,
                model_pool=model_pool,
                messages=session.messages,
                stream=stream,
                permission_mode=permission_mode,
            )
            model = used
        except Exception as exc:
            print(f"Error: {exc}")

        save_session(session)


def run_print_mode(
    api_key: str,
    base_url: str,
    model: str,
    permission_mode: str,
    output_format: str,
    session: Session,
    prompt: str,
) -> int:
    session.messages.append({"role": "user", "content": prompt})
    try:
        result_text = tool_loop_once(
            api_key=api_key,
            base_url=base_url,
            model=model,
            messages=session.messages,
            stream=False,
            permission_mode=permission_mode,
        )
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 1

    save_session(session)

    if output_format == "json":
        pretty_print_json({"result": result_text, "session_id": session.session_id})
    else:
        print(result_text)
    return 0


def main() -> int:
    args = parse_args()
    api_key = os.getenv("SCALIX_API_KEY")
    ensure_config(api_key)
    assert api_key is not None

    stdin_text = read_stdin_if_piped()

    model_pool = pick_model_pool(args)
    model = model_pool[0] if model_pool else args.model

    # Session selection
    if args.resume_session:
        session = load_session(args.resume_session)
    elif args.continue_mode:
        sid = most_recent_session_id()
        session = load_session(sid) if sid else Session(new_session_id(), None, [{"role": "system", "content": SYSTEM_PROMPT}])
    else:
        session = Session(new_session_id(), None, [{"role": "system", "content": SYSTEM_PROMPT}])

    # Determine prompt
    prompt = args.query or ""
    if stdin_text:
        prompt = f"{prompt}\n\n[Piped input]\n{stdin_text}".strip()

    if args.print_mode:
        if not prompt:
            print("Missing prompt for -p mode.", file=sys.stderr)
            return 2
        return run_print_mode(
            api_key=api_key,
            base_url=args.base_url,
            model=model,
            permission_mode=args.permission_mode,
            output_format=args.output_format,
            session=session,
            prompt=prompt,
        )

    if prompt:
        session.messages.append({"role": "user", "content": prompt})
        try:
            _, used = run_with_model_fallback(
                api_key=api_key,
                base_url=args.base_url,
                model_pool=model_pool,
                messages=session.messages,
                stream=not args.no_stream,
                permission_mode=args.permission_mode,
            )
            model = used
        except Exception as exc:
            print(f"Error: {exc}")
        save_session(session)

    interactive_loop(
        session,
        api_key,
        args.base_url,
        model,
        model_pool,
        args.permission_mode,
        stream=not args.no_stream,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

