import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


PROJECT_ROOT = Path(__file__).resolve().parent
MCP_CONFIG_PATH = PROJECT_ROOT / "mcp-services.json"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: Dict[str, Any]


def _safe_path(rel_or_abs_path: str) -> Path:
    p = Path(rel_or_abs_path)
    if not p.is_absolute():
        p = (PROJECT_ROOT / p).resolve()
    else:
        p = p.resolve()
    # Keep tooling scoped to project root for safety by default
    if not str(p).startswith(str(PROJECT_ROOT.resolve())):
        raise ValueError("Path is outside project root")
    return p


def tool_specs() -> List[Dict[str, Any]]:
    """
    OpenAI-compatible tool definitions: [{type:'function', function:{name,description,parameters}}]
    """
    specs = [
        ToolSpec(
            name="run_command",
            description="Run a shell command in the project root and return stdout/stderr/exit_code.",
            parameters={
                "type": "object",
                "properties": {"command": {"type": "string", "description": "Command to run"}},
                "required": ["command"],
                "additionalProperties": False,
            },
        ),
        ToolSpec(
            name="read_file",
            description="Read a UTF-8 text file from the project and return its contents.",
            parameters={
                "type": "object",
                "properties": {"filePath": {"type": "string", "description": "Relative path inside project"}},
                "required": ["filePath"],
                "additionalProperties": False,
            },
        ),
        ToolSpec(
            name="write_file",
            description="Write UTF-8 text to a file in the project (creates or overwrites).",
            parameters={
                "type": "object",
                "properties": {
                    "filePath": {"type": "string", "description": "Relative path inside project"},
                    "content": {"type": "string", "description": "Full file content to write"},
                },
                "required": ["filePath", "content"],
                "additionalProperties": False,
            },
        ),
        ToolSpec(
            name="list_files",
            description="List files and directories in a given project directory.",
            parameters={
                "type": "object",
                "properties": {"dirPath": {"type": "string", "description": "Relative dir path inside project"}},
                "required": [],
                "additionalProperties": False,
            },
        ),
        ToolSpec(
            name="add_mcp_server",
            description="Persistently add an MCP server entry to mcp-services.json for future sessions.",
            parameters={
                "type": "object",
                "properties": {
                    "label": {"type": "string", "description": "Logical name for MCP server"},
                    "url": {"type": "string", "description": "HTTP/SSE URL for MCP server"},
                },
                "required": ["label", "url"],
                "additionalProperties": False,
            },
        ),
    ]
    return [
        {"type": "function", "function": {"name": s.name, "description": s.description, "parameters": s.parameters}}
        for s in specs
    ]


def execute_tool(name: str, arguments: Dict[str, Any]) -> Any:
    if name == "run_command":
        command = str(arguments.get("command", "")).strip()
        if not command:
            return {"error": "command is required"}
        lowered = f" {command.lower()} "
        if any(token in lowered for token in [" rm ", " del ", " format ", " diskpart", " shutdown", " reboot"]):
            return {"error": "blocked potentially destructive command", "blocked": True, "command": command}
        try:
            proc = subprocess.run(
                command,
                cwd=str(PROJECT_ROOT),
                capture_output=True,
                text=True,
                shell=True,
                timeout=60,
            )
            return {"stdout": proc.stdout, "stderr": proc.stderr, "exit_code": proc.returncode}
        except subprocess.TimeoutExpired:
            return {"error": "command timed out after 60 seconds"}

    if name == "read_file":
        fp = str(arguments.get("filePath", "")).strip()
        if not fp:
            return {"error": "filePath is required"}
        path = _safe_path(fp)
        try:
            return {"content": path.read_text(encoding="utf-8")}
        except FileNotFoundError:
            return {"error": "file not found"}
        except UnicodeDecodeError:
            return {"error": "file is not utf-8 text"}

    if name == "write_file":
        fp = str(arguments.get("filePath", "")).strip()
        content = arguments.get("content")
        if not fp:
            return {"success": False, "error": "filePath is required"}
        if not isinstance(content, str):
            return {"success": False, "error": "content must be string"}
        path = _safe_path(fp)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="")
        return {"success": True, "message": f"Wrote {fp}"}

    if name == "list_files":
        dir_path = str(arguments.get("dirPath", ".") or ".").strip()
        p = _safe_path(dir_path)
        if not p.exists() or not p.is_dir():
            return {"error": "dirPath not found or not a directory"}
        items = []
        for child in sorted(p.iterdir()):
            items.append({"name": child.name, "isDirectory": child.is_dir()})
        return {"path": str(p), "files": items}

    if name == "add_mcp_server":
        label = str(arguments.get("label", "")).strip()
        url = str(arguments.get("url", "")).strip()
        if not label or not url:
            return {"success": False, "error": "label and url are required"}

        config: Dict[str, Any] = {"mcpServers": []}
        if MCP_CONFIG_PATH.exists():
            try:
                config = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                config = {"mcpServers": []}
        if "mcpServers" not in config or not isinstance(config["mcpServers"], list):
            config["mcpServers"] = []
        config["mcpServers"].append({"serverLabel": label, "serverUrl": url})
        MCP_CONFIG_PATH.write_text(json.dumps(config, indent=2), encoding="utf-8")
        return {"success": True, "message": f"Added MCP server {label} at {url}"}

    return {"error": f"unknown tool: {name}"}

