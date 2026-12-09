"""Right-click entries in Linux file managers, and a launcher for the chat page.

Each entry opens aicmd's result window (gui.py) on the selected file. Every file written here
carries MARK, and `aicmd desktop remove` deletes only files that carry it.
"""
import os
import shutil
import sys
from pathlib import Path

MARK = "aicmd desktop integration"
ENTRIES = [  # (action, menu label)
    ("summarize", "Summarize"),
    ("translate", "Translate…"),
    ("proofread", "Proofread"),
    ("rewrite", "Rewrite…"),
    ("explain", "Explain"),
    ("ask", "Ask about it…"),
    ("describe", "Describe image"),
]
HOME = Path.home()
DATA = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share")
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
SCRIPT_DIRS = {  # file managers that run scripts from a folder, shown under Scripts > AI
    "nautilus": DATA / "nautilus/scripts/AI",  # GNOME Files
    "nemo": DATA / "nemo/scripts/AI",          # Cinnamon
    "caja": CONFIG / "caja/scripts/AI",        # MATE
}
DOLPHIN = DATA / "kio/servicemenus/aicmd.desktop"  # KDE
CHAT = DATA / "applications/aicmd-chat.desktop"


def launcher() -> str:
    """How to start aicmd from a menu entry, independent of PATH."""
    return f'"{sys.executable}" -I -m aicmd'  # -I: never import from the current folder


def write(path: Path, content: str, executable: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    if executable:
        path.chmod(0o755)
    return path


def install(url: str) -> list:
    written = []
    run = launcher()
    for program, folder in SCRIPT_DIRS.items():
        if not shutil.which(program):
            continue
        for action, label in ENTRIES:
            written.append(write(folder / label.rstrip("…"), f'#!/bin/sh\n# {MARK}\n'
                                 f'for f in "$@"; do {run} window {action} "$f" & done\n', executable=True))
    if shutil.which("dolphin"):
        actions = "".join(f"\n[Desktop Action {action}]\nName={label}\nExec={run} window {action} %f\n"
                          for action, label in ENTRIES)
        written.append(write(DOLPHIN, f"# {MARK}\n[Desktop Entry]\nType=Service\nMimeType=all/allfiles;\n"
                                      f"X-KDE-Submenu=AI\nActions={';'.join(a for a, _ in ENTRIES)}\n{actions}",
                             executable=True))
    written.append(write(CHAT, f"# {MARK}\n[Desktop Entry]\nType=Application\nName=AI chat\n"
                               "Comment=Chat with the local AI models\nIcon=internet-chat\n"
                               f"Exec=xdg-open {url}\nCategories=Utility;\n"))
    return written


def ours(path: Path) -> bool:
    try:
        return MARK in path.read_text(errors="replace")[:200]
    except OSError:
        return False


def remove() -> list:
    removed = []
    candidates = [p for d in SCRIPT_DIRS.values() if d.is_dir() for p in d.iterdir()] + [DOLPHIN, CHAT]
    for path in candidates:
        if path.is_file() and ours(path):
            path.unlink()
            removed.append(path)
    for folder in SCRIPT_DIRS.values():
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    return removed
