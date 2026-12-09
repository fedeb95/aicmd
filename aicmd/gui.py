"""A small window that runs one aicmd command on a file and shows the answer as it arrives.

Opened from the file manager's right-click menu (see desktop.py). It uses tkinter, which comes
with Python on Linux, Windows and macOS, and runs the command as a separate process, so the
window shows exactly what the terminal would.
"""
import codecs
import locale
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import documents, language

ACTIONS = {  # action: (window title, question to ask first, its default answer)
    "summarize": ("Summary", None, None),
    "translate": ("Translation", "Translate into which language?", "user-language"),
    "proofread": ("Proofreading", None, None),
    "rewrite": ("Rewrite", "Rewrite as… (e.g. formal, shorter, a bullet list)", "formal"),
    "explain": ("Explanation", None, None),
    "ask": ("Answer", "What do you want to know about this file?", ""),
    "describe": ("Description", None, None),
}
MARK = re.compile(r"\[-(.*?)-\]|\{\+(.*?)\+\}", re.S)  # proofread --diff markers


def user_language() -> str:
    code = (locale.getlocale()[0] or os.environ.get("LANG", "en"))[:2].lower()
    return language.NAMES.get(code, "English")


CUTTABLE = {"summarize", "translate", "rewrite", "explain", "ask"}  # commands with --cut


def command(action: str, file: Path, answer: str | None, cut: bool = False) -> tuple[list, str | None]:
    """The aicmd command line to run, and the text to send on its stdin (ask only)."""
    base = [sys.executable, "-I", "-m", "aicmd", action]  # -I: never import from the current folder
    if cut:
        base.append("--cut")
    if action == "translate":
        return base + ["--to", answer, str(file)], None
    if action == "rewrite":
        return base + [answer, str(file)], None
    if action == "ask":
        return base + [answer], documents.read(file)
    if action == "proofread":
        return base + ["--diff", str(file)], None
    if action == "summarize":
        return base + ["--parts", str(file)], None
    return base + [str(file)], None


def corrected(text: str) -> str:
    """Proofread output without the markers: deletions dropped, insertions kept."""
    return MARK.sub(lambda m: m.group(2) or "", text)


def seconds(about: str) -> float | None:
    """'about 3 min' -> 180, 'about 55 s' -> 55."""
    m = re.search(r"about (\d+) (min|s)\b", about)
    return int(m.group(1)) * (60 if m.group(2) == "min" else 1) if m else None


def friendly(note: str) -> tuple[str, tuple[int, int] | None, float | None]:
    """A note from aicmd as plain words for the status line, plus (part, parts) and the
    seconds left when the note says so."""
    m = re.match(r"the input is too long for the model .*?: (.+?) in (\d+) parts(, about [^.]+)?\.", note)
    if m:
        doing = {"answering for each": "one answer for each of", "explaining each": "explaining each of"}
        what = doing.get(m.group(1), m.group(1) + " in")
        return f"Long file: {what} {m.group(2)} parts", (0, int(m.group(2))), seconds(m.group(3) or "")
    m = re.match(r"part (\d+)/(\d+)(?:, (about .+) left)?", note)
    if m:
        return f"Part {m.group(1)} of {m.group(2)}", (int(m.group(1)) - 1, int(m.group(2))), seconds(m.group(3) or "")
    return note[:1].upper() + note[1:], None, seconds(note)


def remaining(deadline: float | None) -> str:
    if deadline is None:
        return ""
    left = deadline - time.monotonic()
    if left <= 5:
        return "almost done"
    return f"about {left / 60:.0f} min left" if left >= 90 else f"about {left:.0f} s left"


def run(action: str, file: Path) -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk

    title, question, default = ACTIONS[action]
    root = tk.Tk()
    root.withdraw()
    answer = None
    if question:
        default = user_language() if default == "user-language" else default
        answer = simpledialog.askstring(title, question, initialvalue=default, parent=root)
        if not answer:
            return 1

    root.title(f"{title}: {file.name}")
    root.geometry("720x480")
    text = tk.Text(root, wrap="word", padx=12, pady=10, relief="flat", undo=False)
    bar = tk.Scrollbar(root, command=text.yview)
    text.configure(yscrollcommand=bar.set, state="disabled")
    text.tag_configure("del", foreground="#b3261e", overstrike=True)
    text.tag_configure("ins", foreground="#1b6e2a", underline=True)
    text.tag_configure("head", foreground="#666666")
    bottom = tk.Frame(root, padx=8, pady=6)
    status = tk.Label(bottom, anchor="w", justify="left", wraplength=420)
    normal = status.cget("fg")
    progress = ttk.Progressbar(bottom, length=120, mode="determinate")
    shorter = tk.Button(bottom, text="Read only part of it (faster)")
    buttons = [tk.Button(bottom, text=label) for label in ("Close", "Save…", "Copy")]
    bottom.pack(side="bottom", fill="x")
    for b in buttons:
        b.pack(side="right", padx=3)
    status.pack(side="left", fill="x", expand=True)
    bar.pack(side="right", fill="y")
    text.pack(side="left", fill="both", expand=True)

    state = {}  # the running command and what it has said so far

    def start(cut: bool = False):
        try:
            argv, stdin_text = command(action, file, answer, cut)
        except documents.DocumentError as e:
            messagebox.showerror("aicmd", str(e), parent=root)
            root.destroy()
            return
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.configure(state="disabled")
        progress.pack_forget()
        shorter.pack_forget()
        events = queue.Queue()
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE if stdin_text else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        state.update(proc=proc, events=events, output=[], notes=[], line="", parts=None,
                     deadline=None, started=time.monotonic(), open=2)

        def pump(stream, kind):
            decoder = codecs.getincrementaldecoder("utf-8")("replace")
            while chunk := os.read(stream.fileno(), 4096):
                events.put((proc, kind, decoder.decode(chunk)))
            events.put((proc, kind, None))

        if stdin_text:
            threading.Thread(target=lambda: (proc.stdin.write(stdin_text.encode()), proc.stdin.close()),
                             daemon=True).start()
        for stream, kind in ((proc.stdout, "out"), (proc.stderr, "err")):
            threading.Thread(target=pump, args=(stream, kind), daemon=True).start()

    def write(piece):
        text.configure(state="normal")
        for i, line in enumerate(piece.split("\n")):  # part headers in grey
            if i:
                text.insert("end", "\n")
            text.insert("end", line, "head" if line.startswith("── ") else ())
        text.configure(state="disabled")
        text.see("end")

    def show_marked(result):  # proofread: color what the model changed
        text.configure(state="normal")
        text.delete("1.0", "end")
        pos = 0
        for m in MARK.finditer(result):
            text.insert("end", result[pos:m.start()])
            text.insert("end", m.group(1) or m.group(2), "del" if m.group(1) is not None else "ins")
            pos = m.end()
        text.insert("end", result[pos:])
        text.configure(state="disabled")

    def hear(note):
        words, parts, left = friendly(note)
        state["line"] = words
        if parts:
            state["parts"] = parts
            progress.configure(maximum=parts[1], value=parts[0])
            if not progress.winfo_ismapped():
                progress.pack(side="left", padx=(0, 8), before=status)
            if parts[0] == 0 and action in CUTTABLE and not shorter.winfo_ismapped():
                shorter.pack(side="right", padx=3)
        if left is not None:
            state["deadline"] = time.monotonic() + left

    def poll():
        proc, events = state["proc"], state["events"]
        while not events.empty():
            owner, kind, piece = events.get()
            if owner is not proc:
                continue  # from a run that was replaced
            if piece is None:
                state["open"] -= 1
            elif kind == "out":
                state["output"].append(piece)
                if action != "proofread":
                    write(piece)
            else:
                for line in piece.splitlines():
                    line = line.removeprefix("aicmd: ").strip()
                    if line:
                        state["notes"].append(line)
                        hear(line)
        elapsed = int(time.monotonic() - state["started"])
        if state["open"] or proc.poll() is None:
            waiting = "the first answer can take a minute on a slow computer" if not state["output"] else ""
            pieces = [f"Working… {elapsed} s", state["line"] or waiting, remaining(state["deadline"])]
            status.configure(text="  ·  ".join(p for p in pieces if p), fg=normal)
            root.after(250, poll)
            return
        progress.pack_forget()
        shorter.pack_forget()
        result = "".join(state["output"])
        if action == "proofread" and result:
            show_marked(result)
        notes = state["notes"]
        if proc.returncode:
            status.configure(text=friendly(notes[-1])[0] if notes else f"failed (exit {proc.returncode})",
                             fg="#b3261e")
        else:
            # what is still worth knowing at the end, e.g. "reading only its first 60%", "3 corrections"
            lasting = [n for n in notes if not n.startswith(("part ", "reading about ", "the input is too long for the model ("))]
            last = friendly(lasting[-1])[0] if lasting else ""
            status.configure(text=f"Done in {elapsed} s" + (f"  ·  {last}" if last else ""), fg=normal)

    def final_text():
        result = "".join(state["output"]).strip()
        if action == "proofread":
            return corrected(result)
        if "── summary ──" in result:  # summarize --parts: the summary is what you want to keep
            return result.rsplit("── summary ──", 1)[1].strip()
        return result

    def copy():
        root.clipboard_clear()
        root.clipboard_append(final_text())
        status.configure(text="Copied to the clipboard.", fg=normal)

    def save():
        target = filedialog.asksaveasfilename(parent=root, initialdir=str(file.parent),
                                              initialfile=f"{file.stem} - {title.lower()}.txt")
        if target:
            Path(target).write_text(final_text() + "\n", encoding="utf-8")
            status.configure(text=f"Saved {Path(target).name}", fg=normal)

    def stop():
        if state.get("proc") and state["proc"].poll() is None:
            state["proc"].terminate()

    def read_less():
        stop()
        start(cut=True)

    def on_close():
        stop()
        root.destroy()

    for b, fn in zip(buttons, (on_close, save, copy)):
        b.configure(command=fn)
    shorter.configure(command=read_less)
    root.protocol("WM_DELETE_WINDOW", on_close)
    start()
    if not state:
        return 1
    root.deiconify()
    root.after(250, poll)
    root.mainloop()
    return state["proc"].returncode or 0
