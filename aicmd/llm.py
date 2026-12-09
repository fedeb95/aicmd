"""Minimal streaming client for any OpenAI-compatible chat endpoint
(llama-server, Ollama, OpenRouter, ...)."""
import base64
import json
import mimetypes
from pathlib import Path
from typing import Iterator, Optional

import httpx


class LLMError(RuntimeError):
    pass


class ContextTooLong(LLMError):
    """The prompt does not fit in the model's context window."""

    def __init__(self, message: str, n_prompt: int, n_ctx: int):
        super().__init__(message)
        self.n_prompt, self.n_ctx = n_prompt, n_ctx


def image_part(path: Path) -> dict:
    """Message content part carrying an image as a data URL."""
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    data = base64.b64encode(path.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def parse_sse(lines: Iterator[str], on_timings=None) -> Iterator[str]:
    """Yield the text deltas of an SSE chat-completion stream, one line per event.
    llama-server's last event carries its timings, passed to *on_timings*."""
    for line in lines:
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        event = json.loads(data)
        if "error" in event:
            raise LLMError(str(event["error"]))
        if on_timings and event.get("timings"):
            on_timings(event["timings"])
        for choice in event.get("choices", []):
            text = (choice.get("delta") or {}).get("content")
            if text:
                yield text


def stream(
    messages: list,
    *,
    url: str,
    model: str,
    api_key: Optional[str] = None,
    max_tokens: int = 256,
    temperature: float = 0.2,
    timeout: float = 600,
    extra: Optional[dict] = None,
    on_timings=None,
) -> Iterator[str]:
    """Send a chat request and yield the reply as it is generated.
    *extra* is merged into the request body (backend-specific options)."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    payload = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
        **(extra or {}),
    }
    endpoint = url.rstrip("/") + "/chat/completions"
    try:
        with httpx.stream("POST", endpoint, json=payload, headers=headers, timeout=timeout) as resp:
            if resp.status_code >= 400:
                resp.read()
                try:
                    error = resp.json().get("error") or {}
                except ValueError:
                    error = {}
                if error.get("type") == "exceed_context_size_error":  # llama-server
                    raise ContextTooLong(error.get("message", "prompt too long"),
                                         error["n_prompt_tokens"], error["n_ctx"])
                raise LLMError(f"HTTP {resp.status_code} from {endpoint}: {resp.text[:300]}")
            yield from parse_sse(resp.iter_lines(), on_timings)
    except httpx.ConnectError:
        raise LLMError(
            f"cannot reach {endpoint}. Is the server running? "
            "(systemctl --user start llama-server)"
        ) from None
    except httpx.TimeoutException:
        raise LLMError(f"no answer within {timeout}s; try --timeout or a smaller model") from None
