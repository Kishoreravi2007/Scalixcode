import argparse
import os
import sys
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv
from textual import on
from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal, Vertical
from textual.widgets import Footer, Header, Input, RichLog, Static

from agent import ensure_config
from scalixcode_cli import (
    Session,
    load_session,
    most_recent_session_id,
    new_session_id,
    pick_model_pool,
    run_with_model_fallback,
    save_session,
)


load_dotenv()


@dataclass
class Runtime:
    api_key: str
    base_url: str
    model_pool: List[str]
    permission_mode: str
    stream: bool


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="scalixcode", add_help=True)
    p.add_argument("query", nargs="?", help="Initial prompt")
    p.add_argument("-c", "--continue", dest="continue_mode", action="store_true", help="Continue last session")
    p.add_argument("-r", "--resume", dest="resume_session", help="Resume a specific session id")
    p.add_argument("--base-url", default=os.getenv("SCALIX_BASE_URL", "https://api.scalix.world/v1"))
    p.add_argument("--model", default=os.getenv("SCALIX_MODEL", "gpt-4o-mini"))
    p.add_argument("--models", default=os.getenv("SCALIX_MODEL_POOL", ""))
    p.add_argument("--no-stream", action="store_true")
    p.add_argument(
        "--permission-mode",
        choices=["default", "acceptEdits"],
        default="default",
    )
    p.add_argument(
        "--plain",
        action="store_true",
        help="Run plain CLI instead of TUI (fallback option)",
    )
    return p.parse_args()


class StatusPill(Static):
    def set(self, text: str, status: str) -> None:
        color = "green" if status == "ready" else "yellow" if status == "thinking" else "red"
        self.update(f"[b {color}]{text}[/b {color}]")


class ScalixCodeTUI(App):
    CSS = """
    Screen { background: #06120a; color: #dfffe7; }
    #topbar { height: 5; padding: 1 2; background: #0d1d12; border: solid #29503a; }
    #title { content-align: left middle; }
    #right { content-align: right middle; }
    #status { width: 14; content-align: center middle; }
    #model { color: #9fd5ad; }
    #body { padding: 1 2; }
    #log { height: 1fr; border: round #274a36; background: #122619; }
    #inputrow { height: 3; }
    #prompt { border: round #2f6b47; background: #0f2216; }
    """

    BINDINGS = [
        ("ctrl+c", "quit", "Quit"),
        ("escape", "quit", "Quit"),
        ("ctrl+l", "clear", "Clear"),
    ]

    def __init__(self, runtime: Runtime, session: Session, initial_prompt: str = "") -> None:
        super().__init__()
        self.runtime = runtime
        self.session = session
        self.active_model = runtime.model_pool[0] if runtime.model_pool else os.getenv("SCALIX_MODEL", "gpt-4o-mini")
        self.initial_prompt = initial_prompt

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Container(id="topbar"):
            with Horizontal():
                yield Static("[b blue]SCALIXCODE[/b blue]  [dim]TUI[/dim]", id="title")
                yield Static("", id="right")
                yield StatusPill("[b green]READY[/b green]", id="status")
        with Vertical(id="body"):
            yield Static(f"[dim]Model:[/dim] [b]{self.active_model}[/b]", id="model")
            yield RichLog(id="log", markup=True, highlight=True, wrap=True, auto_scroll=True)
            with Container(id="inputrow"):
                yield Input(placeholder="Type a message (or /help)...", id="prompt")
        yield Footer()

    def on_mount(self) -> None:
        self._set_status("READY", "ready")
        log = self.query_one("#log", RichLog)
        log.write("[green]ScalixCode TUI is ready.[/green] Type /help for commands.")
        # Restore history (last ~40 messages)
        for m in self.session.messages[-40:]:
            role = m.get("role")
            content = m.get("content")
            if not content:
                continue
            if role == "user":
                log.write(f"[cyan][b]YOU[/b][/cyan] {content}")
            elif role == "assistant":
                log.write(f"[green][b]AGENT[/b][/green] {content}")

        if self.initial_prompt.strip():
            self.call_later(lambda: self._handle_submit(self.initial_prompt.strip()))

    def _set_status(self, label: str, state: str) -> None:
        pill = self.query_one("#status", StatusPill)
        pill.set(label, state)

    def action_clear(self) -> None:
        self.session.messages = [self.session.messages[0]] if self.session.messages else []
        self.query_one("#log", RichLog).clear()
        self.query_one("#log", RichLog).write("[yellow]Cleared conversation.[/yellow]")
        save_session(self.session)

    @on(Input.Submitted, "#prompt")
    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = (event.value or "").strip()
        event.input.value = ""
        if not text:
            return
        self._handle_submit(text)

    def _handle_submit(self, text: str) -> None:
        log = self.query_one("#log", RichLog)

        if text.startswith("/"):
            self._handle_command(text)
            return

        log.write(f"[cyan][b]YOU[/b][/cyan] {text}")
        self.session.messages.append({"role": "user", "content": text})
        save_session(self.session)

        self._set_status("THINKING", "thinking")
        self.run_worker(self._run_agent_turn(), exclusive=True)

    def _handle_command(self, text: str) -> None:
        log = self.query_one("#log", RichLog)
        cmd, *rest = text.split(" ", 1)
        arg = rest[0].strip() if rest else ""

        if cmd in {"/help"}:
            log.write(
                "[yellow]Commands:[/yellow]\n"
                "/help\n"
                "/clear\n"
                "/models\n"
                "/selectmodel\n"
                "/doctor (use CLI for now)\n"
            )
            return
        if cmd == "/clear":
            self.action_clear()
            return
        if cmd == "/models":
            lines = ["Model pool:"]
            for i, m in enumerate(self.runtime.model_pool, start=1):
                marker = "*" if m == self.active_model else " "
                lines.append(f" {marker} {i}. {m}")
            log.write("[yellow]" + "\n".join(lines) + "[/yellow]")
            return
        if cmd == "/selectmodel":
            try:
                idx = int(arg)
                if idx < 1 or idx > len(self.runtime.model_pool):
                    raise ValueError()
                self.active_model = self.runtime.model_pool[idx - 1]
                self.query_one("#model", Static).update(f"[dim]Model:[/dim] [b]{self.active_model}[/b]")
                log.write(f"[yellow]Active model set to {self.active_model}[/yellow]")
            except Exception:
                log.write("[red]Usage: /selectmodel <number>  (see /models)[/red]")
            return

        log.write("[red]Unknown command.[/red] Try /help.")

    async def _run_agent_turn(self) -> None:
        try:
            # Use model fallback loop (tool-calling and/or streaming internally).
            _, used_model = run_with_model_fallback(
                api_key=self.runtime.api_key,
                base_url=self.runtime.base_url,
                model_pool=[self.active_model] + [m for m in self.runtime.model_pool if m != self.active_model],
                messages=self.session.messages,  # mutated
                stream=self.runtime.stream,
                permission_mode=self.runtime.permission_mode,
            )
            self.active_model = used_model
            self.query_one("#model", Static).update(f"[dim]Model:[/dim] [b]{self.active_model}[/b]")

            # Find last assistant message content to display
            last = next((m for m in reversed(self.session.messages) if m.get("role") == "assistant"), None)
            if last and last.get("content"):
                self.query_one("#log", RichLog).write(f"[green][b]AGENT[/b][/green] {last['content']}")
            save_session(self.session)
        except Exception as exc:
            self.query_one("#log", RichLog).write(f"[red]Error:[/red] {exc}")
        finally:
            self._set_status("READY", "ready")


def load_session_for_args(args: argparse.Namespace) -> Session:
    if args.resume_session:
        return load_session(args.resume_session)
    if args.continue_mode:
        sid = most_recent_session_id()
        if sid:
            return load_session(sid)
    return Session(new_session_id(), None, [{"role": "system", "content": "You are ScalixCode."}])


def main() -> int:
    args = parse_args()
    api_key = os.getenv("SCALIX_API_KEY")
    ensure_config(api_key)
    assert api_key is not None

    # If terminal doesn't support TUI, fall back to plain CLI.
    if args.plain or not sys.stdin.isatty() or not sys.stdout.isatty():
        from scalixcode_cli import main as cli_main

        return int(cli_main())

    # Build runtime
    model_pool = pick_model_pool(args)
    runtime = Runtime(
        api_key=api_key,
        base_url=args.base_url,
        model_pool=model_pool,
        permission_mode=args.permission_mode,
        stream=not args.no_stream,
    )
    session = load_session_for_args(args)

    app = ScalixCodeTUI(runtime=runtime, session=session, initial_prompt=args.query or "")
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

