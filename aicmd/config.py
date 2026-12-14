"""Settings from ~/.aicmd.yaml, overridable with AICMD_* environment variables."""
import os
from pathlib import Path

import yaml

PATH = Path.home() / ".aicmd.yaml"

DEFAULTS = {
    # Local OpenAI-compatible server (llama-server router; Ollama also works: http://localhost:11434/v1)
    "url": "http://localhost:8080/v1",
    "model": "fast",            # model name as the server knows it
    "vision_model": "vision",
    # Remote fallback, used with --remote
    "remote_url": "https://openrouter.ai/api/v1",
    "remote_model": "openrouter/free",
    "openrouter_key": None,
    "timeout": 600,  # seconds; CPU inference plus a model swap can be slow
    # Piper voices for `aicmd speak`, by language of the text; English for any other language
    "voices": {"en": "en_US-lessac-medium", "it": "it_IT-ugo-medium"},
    "voice": None,  # one voice for every text: a name in voices_dir, or the path of an .onnx file
    "voices_dir": "~/models/voices",
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    if PATH.is_file():
        for key, value in (yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}).items():
            if isinstance(DEFAULTS.get(key), dict) and isinstance(value, dict):
                value = {**DEFAULTS[key], **value}  # voices: {it: ...} keeps the English default
            cfg[key] = value
    for key in DEFAULTS:
        value = os.getenv(f"AICMD_{key.upper()}")
        if value and not isinstance(DEFAULTS[key], dict):
            cfg[key] = value
    return cfg
