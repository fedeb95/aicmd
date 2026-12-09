"""How fast each model reads and writes on this machine, learned from the server's own
timings, so long jobs can say up front about how long they will take."""
import json
import os
from pathlib import Path

PATH = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "aicmd" / "speed.json"


def _load() -> dict:
    try:
        return json.loads(PATH.read_text())
    except (OSError, ValueError):
        return {}


def record(model: str, timings: dict) -> None:
    """Keep a running average of reading and writing speed (tokens per second)."""
    data = _load()
    entry = data.setdefault(model, {})
    for key, count in (("prompt_per_second", "prompt_n"), ("predicted_per_second", "predicted_n")):
        value, n = timings.get(key), timings.get(count) or 0
        if value and n >= (200 if key == "prompt_per_second" else 20):  # short runs mislead
            entry[key] = round(0.7 * entry[key] + 0.3 * value, 2) if key in entry else round(value, 2)
    try:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        PATH.write_text(json.dumps(data, indent=1))
    except OSError:
        pass


def estimate(model: str, read_tokens: int, write_tokens: int) -> float | None:
    """Seconds to read and write that many tokens, or None if the model was never timed."""
    entry = _load().get(model, {})
    read, write = entry.get("prompt_per_second"), entry.get("predicted_per_second")
    if not read or not write:
        return None
    return read_tokens / read + write_tokens / write


def duration(seconds: float) -> str:
    return f"about {seconds / 60:.0f} min" if seconds >= 90 else f"about {max(seconds, 1):.0f} s"


def record_context(model: str, n_ctx: int) -> None:
    data = _load()
    if data.get(model, {}).get("context") != n_ctx:
        data.setdefault(model, {})["context"] = n_ctx
        try:
            PATH.parent.mkdir(parents=True, exist_ok=True)
            PATH.write_text(json.dumps(data, indent=1))
        except OSError:
            pass


def context(model: str) -> int:
    """The model's context in tokens, as last reported by the server (4096 until then)."""
    return _load().get(model, {}).get("context", 4096)
