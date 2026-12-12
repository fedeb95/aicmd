"""Text to speech with Piper (https://github.com/OHF-Voice/piper1-gpl), one paragraph at a time.

Piper runs on the CPU, also without AVX: on the J4125 a medium voice speaks about 3.5 times
faster than real time, so playback can start at once while the next paragraphs are made.
Voices are an .onnx file plus its .onnx.json, in ~/models/voices by default.
"""
import json
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional

VOICES_DIR = None  # from the configuration (voices_dir), unless set (tests)
PARAGRAPH_PAUSE = 0.7  # seconds of silence between paragraphs
SENTENCE_PAUSE = 0.25  # between sentences, on top of the voice's own pauses
WORDS_PER_MINUTE = 145  # it_IT-ugo-medium at normal speed with the pauses, measured


class SpeakError(Exception):
    pass


# ── text ─────────────────────────────────────────────────────────────────────
def paragraphs(text: str) -> list:
    """Paragraphs to speak, as single lines. Text from PDFs breaks lines inside paragraphs:
    those lines are joined. Short lines on their own (a title over two lines, "Chapter one /
    Preliminaries") become sentences, so the voice pauses between them."""
    out = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        lines = [line.strip() for line in block.split("\n") if line.strip()]
        if not lines or not any(ch.isalnum() for ch in block):
            continue
        if 1 < len(lines) <= 4 and len(block.split()) <= 12 and not any(l.endswith("-") for l in lines):
            para = " ".join(line if line[-1] in ".!?:;…" else line + "." for line in lines)
        else:
            para = re.sub(r"(\w)-\s+(\w)", r"\1\2", " ".join(lines))  # words split at line end
        if len(lines) == 1 and len(para.split()) <= 8 and para[-1].isalnum():
            para += "."  # a heading: say it as a sentence, with its pause
        out.append(para)
    return out


def minutes(words: int) -> float:
    return words / WORDS_PER_MINUTE


# ── voice ────────────────────────────────────────────────────────────────────
def voices_dir() -> Path:
    if VOICES_DIR is not None:
        return VOICES_DIR
    from . import config
    return Path(config.load()["voices_dir"]).expanduser()


def find_voice(name: str) -> Path:
    """A voice by path, by file name in the voices folder, or by part of its name ('ugo')."""
    folder = voices_dir()
    path = Path(name).expanduser()
    if path.suffix == ".onnx" and path.is_file():
        return path
    exact = folder / f"{name}.onnx"
    if exact.is_file():
        return exact
    matches = sorted(folder.glob(f"*{name}*.onnx")) if folder.is_dir() else []
    if len(matches) == 1:
        return matches[0]
    have = ", ".join(p.stem for p in sorted(folder.glob("*.onnx"))) if folder.is_dir() else ""
    if matches:
        raise SpeakError(f"{name!r} matches several voices: {', '.join(p.stem for p in matches)}")
    raise SpeakError(f"no voice {name!r} in {folder}" + (f" (there are: {have})" if have else
                     ": run setup.sh again, or give the path of a Piper .onnx voice"))


def voice_language(path: Path) -> Optional[str]:
    """'it' for an Italian voice, from its .onnx.json."""
    try:
        cfg = json.loads(Path(f"{path}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    lang = (cfg.get("language") or {}).get("code") or (cfg.get("espeak") or {}).get("voice") or ""
    return lang.replace("-", "_").split("_")[0].lower() or None


@dataclass
class Audio:
    paragraph: int  # index in the paragraph list
    pcm: bytes      # 16-bit mono


class Voice:
    def __init__(self, path: Path, speed: float = 1.0):
        try:
            from piper_tts import PiperVoice, SynthesisConfig
        except ImportError:
            try:
                from piper import PiperVoice, SynthesisConfig  # piper-tts before 1.9
            except ImportError:
                raise SpeakError("speaking needs Piper: run setup.sh again, or "
                                 "pip install piper-tts in aicmd's environment")
        self.piper = PiperVoice.load(str(path))
        self.rate = self.piper.config.sample_rate
        self.config = SynthesisConfig(length_scale=self.piper.config.length_scale / speed)

    def silence(self, seconds: float) -> bytes:
        return bytes(2 * int(self.rate * seconds))

    def speak(self, paras: list, picked: list) -> Iterator[Audio]:
        for i in picked:
            for n, chunk in enumerate(self.piper.synthesize(paras[i], self.config)):
                if n:
                    yield Audio(i, self.silence(SENTENCE_PAUSE))
                yield Audio(i, chunk.audio_int16_bytes)
            yield Audio(i, self.silence(PARAGRAPH_PAUSE))


# ── where the sound goes ─────────────────────────────────────────────────────
def player(rate: int) -> list:
    """A command that plays raw 16-bit mono sound from stdin."""
    for cmd in (["pw-play", "--rate", str(rate), "--channels", "1", "--format", "s16", "-"],
                ["paplay", "--raw", f"--rate={rate}", "--channels=1", "--format=s16le"],
                ["aplay", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(rate), "-c", "1"]):
        if shutil.which(cmd[0]):
            return cmd
    raise SpeakError("no audio player found (pw-play, paplay or aplay): save to a file with -o instead")


CODECS = {".mp3": ["-c:a", "libmp3lame", "-q:a", "5"],
          ".opus": ["-c:a", "libopus", "-b:a", "32k"], ".ogg": ["-c:a", "libopus", "-b:a", "32k"],
          ".m4a": ["-c:a", "aac", "-b:a", "64k"], ".flac": ["-c:a", "flac"]}


def encoder(rate: int, out: Path, title: Optional[str]) -> list:
    if not shutil.which("ffmpeg"):
        raise SpeakError(f"saving {out.suffix} files needs ffmpeg: install it, or save as .wav")
    meta = ["-metadata", f"title={title}"] if title else []
    return (["ffmpeg", "-loglevel", "error", "-y", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "-"]
            + CODECS.get(out.suffix.lower(), []) + meta + [str(out)])


class Sink:
    """Takes sound from a queue in its own thread, so making the next paragraphs goes on
    while this one plays (or is encoded)."""
    def __init__(self, voice: Voice, out: Optional[Path], title: Optional[str], status: Callable):
        self.rate, self.status, self.out = voice.rate, status, out
        self.queue = queue.Queue(maxsize=400)
        self.heard = -1  # paragraph being played or written
        self.seconds = 0.0
        self.wav = self.proc = None
        if out and out.suffix.lower() == ".wav":
            self.wav = wave.open(str(out), "wb")
            self.wav.setnchannels(1), self.wav.setsampwidth(2), self.wav.setframerate(self.rate)
        else:
            cmd = encoder(self.rate, out, title) if out else player(self.rate)
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=None if out else subprocess.DEVNULL)
        self.error = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        try:
            while (item := self.queue.get()) is not None:
                if item.paragraph != self.heard:
                    self.heard = item.paragraph
                    self.status()
                if self.wav:
                    self.wav.writeframes(item.pcm)
                else:
                    self.proc.stdin.write(item.pcm)
                self.seconds += len(item.pcm) / 2 / self.rate
        except (BrokenPipeError, OSError) as e:
            self.error = e

    def put(self, audio: Audio):
        if self.error:
            raise SpeakError(f"the audio {'encoder' if self.out else 'player'} stopped: {self.error}")
        self.queue.put(audio)

    def close(self, wait: bool = True):
        if wait:
            self.queue.put(None)
            self.thread.join()
        if self.wav:
            self.wav.close()
        elif self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            if wait:
                self.proc.wait()
            else:
                self.proc.terminate()
        if self.error:
            raise SpeakError(f"the audio {'encoder' if self.out else 'player'} stopped: {self.error}")
        if self.proc and wait and self.proc.returncode:
            raise SpeakError(f"{'ffmpeg' if self.out else 'the audio player'} failed (exit {self.proc.returncode})")


def clock(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}" if seconds >= 3600 \
        else f"{seconds // 60}:{seconds % 60:02d}"


def run(paras: list, voice: Voice, out: Optional[Path], title: Optional[str] = None,
        picked: Optional[list] = None) -> float:
    """Speak the paragraphs (those at the indices picked, by default all) to the speakers, or
    into the file out. Returns seconds of audio. Progress shows paragraph numbers from 1, the
    same that `aicmd text --numbered` prints."""
    picked = list(range(len(paras))) if picked is None else picked
    total = len(paras)
    began = time.time()
    made = [0]  # how many of the picked paragraphs are being made or done
    tty = sys.stderr.isatty()

    def status():
        heard = (sink.heard if sink.heard >= 0 else picked[0]) + 1
        doing = (f"writing {heard}/{total}" if out else f"▶ paragraph {heard}/{total}")
        line = f"{doing} · made {made[0]}/{len(picked)} · {clock(sink.seconds)} of audio · {clock(time.time() - began)}"
        if tty:  # in a pipe or a log, no progress line
            sys.stderr.write("\r\033[K" + line)
            sys.stderr.flush()

    sink = Sink(voice, out, title, status)
    try:
        current = None
        for audio in voice.speak(paras, picked):
            if audio.paragraph != current:
                current = audio.paragraph
                made[0] += 1
                status()
            sink.put(audio)
        sink.close()
    except BaseException:
        sink.close(wait=False)
        if tty:
            sys.stderr.write("\n")
        raise
    if tty:
        sys.stderr.write("\r\033[K")
    return sink.seconds
