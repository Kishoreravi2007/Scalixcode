import datetime
import os
import subprocess
from typing import Dict, List

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

from agent import ensure_config, post_chat_completion


load_dotenv()

DEFAULT_BASE_URL = "https://api.scalix.world/v1"
DEFAULT_MODEL = "gpt-4o-mini"

app = Flask(__name__)
PROJECT_ROOT = os.path.abspath(os.path.dirname(__file__))
BACKUP_DIR = os.path.join(PROJECT_ROOT, ".scalixcode_backups")


def get_runtime_config() -> Dict[str, str]:
    return {
        "api_key": os.getenv("SCALIX_API_KEY", ""),
        "base_url": os.getenv("SCALIX_BASE_URL", DEFAULT_BASE_URL),
        "model": os.getenv("SCALIX_MODEL", DEFAULT_MODEL),
    }


def safe_path_from_project(relative_path: str) -> str:
    full_path = os.path.abspath(os.path.join(PROJECT_ROOT, relative_path))
    if not full_path.startswith(PROJECT_ROOT):
        raise ValueError("Path is outside project root")
    return full_path


def ensure_backup_dir() -> None:
    os.makedirs(BACKUP_DIR, exist_ok=True)


def backup_file(full_path: str) -> None:
    if not os.path.exists(full_path) or not os.path.isfile(full_path):
        return
    ensure_backup_dir()
    timestamp = datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    base_name = os.path.basename(full_path)
    backup_path = os.path.join(BACKUP_DIR, f"{base_name}.{timestamp}.bak")
    try:
        with open(full_path, "rb") as src, open(backup_path, "wb") as dst:
            dst.write(src.read())
    except Exception:
        # Best-effort backups; never block save.
        pass


@app.get("/")
def index():
    config = get_runtime_config()
    return render_template(
        "index.html",
        model=config["model"],
        base_url=config["base_url"],
    )


@app.get("/api/health")
def health():
    config = get_runtime_config()
    try:
        ensure_config(config["api_key"])
    except SystemExit:
        return (
            jsonify(
                {
                    "ok": False,
                    "message": "Missing SCALIX_API_KEY. Set it in .env or environment.",
                }
            ),
            400,
        )

    try:
        answer = post_chat_completion(
            config["api_key"],
            config["base_url"],
            config["model"],
            [
                {"role": "system", "content": "You are a concise assistant."},
                {"role": "user", "content": "Reply with exactly: OK"},
            ],
        )
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 500

    return jsonify({"ok": True, "message": answer})


@app.post("/api/chat")
def chat():
    config = get_runtime_config()
    try:
        ensure_config(config["api_key"])
    except SystemExit:
        return jsonify({"error": "Missing SCALIX_API_KEY"}), 400

    payload = request.get_json(silent=True) or {}
    messages: List[Dict[str, str]] = payload.get("messages", [])
    if not messages:
        return jsonify({"error": "messages is required"}), 400

    try:
        answer = post_chat_completion(
            config["api_key"], config["base_url"], config["model"], messages
        )
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

    return jsonify({"answer": answer})


@app.get("/api/files")
def list_files():
    query = request.args.get("q", "").strip().lower()
    limit = min(int(request.args.get("limit", "50")), 200)
    results: List[str] = []

    excluded_dirs = {".git", ".venv", "__pycache__", "node_modules"}
    excluded_suffixes = {".pyc"}

    for root, dirs, files in os.walk(PROJECT_ROOT):
        dirs[:] = [d for d in dirs if d not in excluded_dirs]
        for filename in files:
            if any(filename.endswith(suffix) for suffix in excluded_suffixes):
                continue
            rel_path = os.path.relpath(os.path.join(root, filename), PROJECT_ROOT)
            if query and query not in rel_path.lower():
                continue
            results.append(rel_path.replace("\\", "/"))
            if len(results) >= limit:
                return jsonify({"files": results})

    return jsonify({"files": results})


@app.get("/api/read-file")
def read_file():
    rel_path = request.args.get("path", "").strip()
    if not rel_path:
        return jsonify({"error": "path is required"}), 400

    try:
        full_path = safe_path_from_project(rel_path)
        with open(full_path, "r", encoding="utf-8") as file_handle:
            content = file_handle.read()
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except FileNotFoundError:
        return jsonify({"error": "file not found"}), 404
    except UnicodeDecodeError:
        return jsonify({"error": "file is not a utf-8 text file"}), 400
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

    return jsonify({"path": rel_path, "content": content})


@app.post("/api/run-command")
def run_command():
    payload = request.get_json(silent=True) or {}
    command = (payload.get("command") or "").strip()
    if not command:
        return jsonify({"error": "command is required"}), 400

    try:
        result = subprocess.run(
            command,
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            shell=True,
        )
    except subprocess.TimeoutExpired:
        return jsonify({"error": "command timed out after 30 seconds"}), 408
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

    return jsonify(
        {
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }
    )


@app.post("/api/write-file")
def write_file():
    payload = request.get_json(silent=True) or {}
    rel_path = (payload.get("path") or "").strip()
    content = payload.get("content")
    if not rel_path:
        return jsonify({"error": "path is required"}), 400
    if not isinstance(content, str):
        return jsonify({"error": "content must be a string"}), 400

    try:
        full_path = safe_path_from_project(rel_path)
        if os.path.isdir(full_path):
            return jsonify({"error": "path points to a directory"}), 400
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        backup_file(full_path)
        with open(full_path, "w", encoding="utf-8", newline="") as file_handle:
            file_handle.write(content)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500

    return jsonify({"ok": True})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
