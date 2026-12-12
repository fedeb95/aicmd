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
    "timeout": 600,
    # Piper voice for `aicmd speak`: a name in ~/models/voices, or the path of an .onnx file
    "voice": "it_IT-ugo-medium",
    "voices_dir": "~/models/voices",             # seconds; CPU inference plus a model swap can be slow
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    if PATH.is_file():
        cfg.update(yaml.safe_load(PATH.read_text(encoding="utf-8")) or {})
    for key in DEFAULTS:
        value = os.getenv(f"AICMD_{key.upper()}")
        if value:
            cfg[key] = value
    return cfg
