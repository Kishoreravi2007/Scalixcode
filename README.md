# Scalix Coding Agent

A minimal Python coding agent CLI that uses your `scalix.world` API key.

## 1) Setup

1. Create and activate a virtual environment:
   - Windows PowerShell:
     - `python -m venv .venv`
     - `.venv\Scripts\Activate.ps1`
2. Install dependencies:
   - `pip install -r requirements.txt`
3. Configure environment:
   - Copy `.env.example` to `.env`
   - Put your real key in `SCALIX_API_KEY`

## 2) Run health check first

`python agent.py --check`

If this succeeds, your key, base URL, and model are valid.

## 3) Start the agent

`python agent.py`

Then chat with your coding agent in the terminal.

## Notes

- The API key is loaded from environment variables or `.env`.
- Do not hardcode or commit your real API key.
- If your account uses a different model name, change `SCALIX_MODEL`.
- You can override settings:
  - `python agent.py --model your-model`
  - `python agent.py --base-url https://api.scalix.world/v1`
- Local commands inside the chat:
  - `/help` for command list
  - `/save` to write `chat_history.json`
  - `/exit` to quit

## 4) Start green web UI

1. Install latest dependencies:
   - `pip install -r requirements.txt`
2. Run:
   - `python ui_app.py`
3. Open in browser:
   - `http://127.0.0.1:5000`

The web UI is themed in green for ScalixCode and includes:
- Chat interface
- API health check button
- Theme toggle (green variants)
- Chat history persistence in browser storage
- Copy button for assistant messages
- Same backend key/model/base URL from your `.env`

## Claude Code CLI-style features added

ScalixCode now includes practical features inspired by coding CLI workflows:
- Project file search/listing in the UI
- File preview
- Add selected file content as chat context
- Built-in command runner panel (runs commands in project root)

## ScalixCode CLI (Claude Code–style)

There is also a terminal-first CLI inspired by Claude Code:

- Start interactive CLI:
  - `python scalixcode_cli.py`
- Print mode (one-shot):
  - `python scalixcode_cli.py -p "Summarize this project"`
- Continue last session:
  - `python scalixcode_cli.py -c`
- Output JSON in print mode:
  - `python scalixcode_cli.py -p "Say hi" --output-format json`
- Auto-apply file edits the agent proposes:
  - `python scalixcode_cli.py -p "Fix X" --permission-mode acceptEdits`

In PowerShell, `scalixcode` now launches the CLI by default.
Use `scalixcode ui` to start the green web UI.

### Model pool (like your my-agent OR_AGENT_MODEL)

You can provide multiple fallback models as a comma-separated pool:

- In `.env`:
  - `SCALIX_MODEL_POOL=modelA,modelB,modelC`

Or pass at runtime:

- `scalixcode --models "modelA,modelB"`

### Tooling (Claude Code–like)

The CLI can request local tools (similar to your `my-agent`):
- `run_command`
- `read_file`
- `write_file`
- `list_files`
- `add_mcp_server` (persists to `mcp-services.json`)

For safety, file writes and command execution are blocked unless you run:
- `scalixcode --permission-mode acceptEdits`
