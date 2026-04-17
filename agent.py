import argparse
import json
import os
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests
from dotenv import load_dotenv


load_dotenv()

DEFAULT_BASE_URL = "https://api.scalix.world/v1"
DEFAULT_MODEL = "gpt-4o-mini"


def ensure_config(api_key: Optional[str]) -> None:
    if not api_key:
        print("Missing SCALIX_API_KEY.")
        print("Set it in your environment or in a local .env file.")
        sys.exit(1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Scalix Coding Agent CLI")
    parser.add_argument(
        "--model",
        default=os.getenv("SCALIX_MODEL", DEFAULT_MODEL),
        help="Model name exposed by scalix.world (default: env SCALIX_MODEL or gpt-4o-mini)",
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("SCALIX_BASE_URL", DEFAULT_BASE_URL),
        help="Base API URL (default: env SCALIX_BASE_URL or https://api.scalix.world/v1)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Run connectivity/auth check and exit",
    )
    return parser.parse_args()


def extract_text_from_response(data: Dict) -> str:
    choices = data.get("choices")
    if not choices or not isinstance(choices, list):
        raise ValueError("Invalid API response: missing choices array")

    message = choices[0].get("message", {})
    content = message.get("content")
    if isinstance(content, str):
        return content

    # Some compatible APIs may return structured content blocks.
    if isinstance(content, list):
        text_chunks: List[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text_value = block.get("text")
                if isinstance(text_value, str):
                    text_chunks.append(text_value)
        if text_chunks:
            return "\n".join(text_chunks)

    raise ValueError("Invalid API response: unable to extract assistant content")


def extract_message_from_response(data: Dict[str, Any]) -> Dict[str, Any]:
    choices = data.get("choices")
    if not choices or not isinstance(choices, list):
        raise ValueError("Invalid API response: missing choices array")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ValueError("Invalid API response: missing message object")
    return message


def post_chat_completion(
    api_key: str,
    base_url: str,
    model: str,
    messages: List[Dict[str, str]],
) -> str:
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
    }
    response = requests.post(url, headers=headers, json=payload, timeout=120)
    response.raise_for_status()
    return extract_text_from_response(response.json())


def post_chat_completion_raw(
    api_key: str,
    base_url: str,
    model: str,
    messages: List[Dict[str, Any]],
    tools: Optional[List[Dict[str, Any]]] = None,
    tool_choice: Optional[str] = None,
    stream: bool = False,
) -> requests.Response:
    url = f"{base_url.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "temperature": 0.2,
        "stream": stream,
    }
    if tools:
        payload["tools"] = tools
    if tool_choice:
        payload["tool_choice"] = tool_choice
    return requests.post(url, headers=headers, json=payload, timeout=120, stream=stream)


def iter_openai_sse_events(resp: requests.Response) -> Iterable[Dict[str, Any]]:
    """
    OpenAI-style SSE: lines starting with `data: {json}` and `data: [DONE]`.
    """
    for raw_line in resp.iter_lines(decode_unicode=True):
        if not raw_line:
            continue
        line = raw_line.strip()
        if not line.startswith("data:"):
            continue
        data = line[len("data:") :].strip()
        if data == "[DONE]":
            return
        try:
            yield json.loads(data)
        except Exception:
            continue


def iter_openai_sse_text_deltas(resp: requests.Response) -> Iterable[Tuple[str, Dict[str, Any]]]:
    """
    Yields (delta_text, event_json) for events that include text deltas.
    """
    for event in iter_openai_sse_events(resp):
        try:
            choice = (event.get("choices") or [])[0] or {}
            delta = choice.get("delta") or {}
            content = delta.get("content")
            if isinstance(content, str) and content:
                yield content, event
        except Exception:
            continue


def complete_with_tools(
    api_key: str,
    base_url: str,
    model: str,
    messages: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
) -> Dict[str, Any]:
    resp = post_chat_completion_raw(
        api_key=api_key,
        base_url=base_url,
        model=model,
        messages=messages,
        tools=tools,
        stream=False,
    )
    resp.raise_for_status()
    return extract_message_from_response(resp.json())


def run_health_check(api_key: str, base_url: str, model: str) -> int:
    ping_messages = [
        {"role": "system", "content": "You are a concise assistant."},
        {"role": "user", "content": "Reply with exactly: OK"},
    ]
    try:
        result = post_chat_completion(api_key, base_url, model, ping_messages)
    except requests.HTTPError as exc:
        print(f"Health check failed: HTTP error {exc}")
        if exc.response is not None:
            print(exc.response.text)
        return 1
    except requests.RequestException as exc:
        print(f"Health check failed: network error {exc}")
        return 1
    except Exception as exc:
        print(f"Health check failed: {exc}")
        return 1

    print("Health check successful.")
    print(f"Model: {model}")
    print(f"Base URL: {base_url}")
    print(f"Assistant response: {result}")
    return 0


def save_history(history: List[Dict[str, str]], path: str = "chat_history.json") -> None:
    with open(path, "w", encoding="utf-8") as file_handle:
        json.dump(history, file_handle, indent=2, ensure_ascii=False)
    print(f"Saved chat history to {path}")


def print_local_help() -> None:
    print("Local commands:")
    print("  /help  - show local commands")
    print("  /save  - save current chat to chat_history.json")
    print("  /exit  - quit")


def main() -> None:
    args = parse_args()
    scalix_api_key = os.getenv("SCALIX_API_KEY")
    ensure_config(scalix_api_key)

    assert scalix_api_key is not None

    if args.check:
        raise SystemExit(run_health_check(scalix_api_key, args.base_url, args.model))

    print("Scalix Coding Agent")
    print(f"Model: {args.model}")
    print("Type '/help' for local commands.\n")

    messages: List[Dict[str, str]] = [
        {
            "role": "system",
            "content": (
                "You are a senior coding agent. Provide concise, practical coding help. "
                "Prefer step-by-step fixes, mention edge cases, and provide runnable code."
            ),
        }
    ]

    while True:
        try:
            user_input = input("You> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye.")
            break

        if user_input.lower() in {"exit", "quit", "/exit"}:
            print("Bye.")
            break

        if not user_input:
            continue

        if user_input == "/help":
            print_local_help()
            continue

        if user_input == "/save":
            save_history(messages)
            continue

        messages.append({"role": "user", "content": user_input})
        try:
            answer = post_chat_completion(
                scalix_api_key, args.base_url, args.model, messages
            )
        except requests.HTTPError as exc:
            print(f"HTTP error: {exc}")
            if exc.response is not None:
                print(exc.response.text)
            continue
        except requests.RequestException as exc:
            print(f"Network error: {exc}")
            continue
        except Exception as exc:
            print(f"Error: {exc}")
            continue

        print(f"\nAgent> {answer}\n")
        messages.append({"role": "assistant", "content": answer})


if __name__ == "__main__":
    main()
