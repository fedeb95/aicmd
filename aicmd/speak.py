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
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Optional

VOICES_DIR = None  # from the configuration (voices_dir), unless set (tests)
PARAGRAPH_PAUSE = 0.7  # seconds of silence between paragraphs
SENTENCE_PAUSE = 0.25  # between sentences, on top of the voice's own pauses
WORDS_PER_MINUTE = 145  # with the pauses, measured: it_IT-ugo-medium 145, en_US-lessac-medium 140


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
    if matches:
        raise SpeakError(f"{name!r} matches several voices: {', '.join(p.stem for p in matches)}")
    have = ", ".join(installed()) or "none"
    hint = f"download it with: aicmd voices add {name}" if voice_url(name) else \
        "see aicmd voices, or give the path of a Piper .onnx voice"
    raise SpeakError(f"no voice {name!r} in {folder} (installed: {have}); {hint}")


def installed() -> list:
    """The names of the voices in the voices folder."""
    folder = voices_dir()
    return [p.stem for p in sorted(folder.glob("*.onnx"))] if folder.is_dir() else []


def voice_for(text_lang: Optional[str], by_language: dict) -> str:
    """The voice for a text in *text_lang*: the one set for that language; else an installed
    voice that speaks it; else the English one."""
    if text_lang in by_language:
        return by_language[text_lang]
    for name in installed():
        if voice_language(voices_dir() / f"{name}.onnx") == text_lang:
            return name
    return by_language.get("en") or next(iter(by_language.values()))


# ── downloading voices ───────────────────────────────────────────────────────
HF = "https://huggingface.co"
OFFICIAL = re.compile(r"(([a-z]{2,3})_[A-Z]{2})-(\w+?)-(x_low|low|medium|high)")
EXTRA = {  # good voices that are not in Piper's own collection
    "it_IT-ugo-medium": f"{HF}/Einrich99/PiperTTS-UGO-Italian/resolve/main/medium/it_IT-ugo-medium",
}
SAMPLES = "https://rhasspy.github.io/piper-samples"  # listens to every official voice


def voice_url(name: str) -> Optional[str]:
    """Where a voice's files are, without the .onnx / .onnx.json ending; None for a name that
    is not a Piper voice name (en_US-lessac-medium: language_REGION-name-quality)."""
    if name in EXTRA:
        return EXTRA[name]
    m = OFFICIAL.fullmatch(name)
    if not m:
        return None
    region, lang, speaker, quality = m.groups()
    return f"{HF}/rhasspy/piper-voices/resolve/main/{lang}/{region}/{speaker}/{quality}/{name}"


def download_voice(name: str, progress: Callable[[str], None] = lambda message: None) -> Path:
    """Download a voice into the voices folder (kept if already there) and return its .onnx."""
    import httpx
    url = voice_url(name)
    if not url:
        raise SpeakError(f"{name!r} is not a Piper voice name such as en_US-lessac-medium or "
                         f"it_IT-paola-medium (listen to them at {SAMPLES})")
    folder = voices_dir()
    folder.mkdir(parents=True, exist_ok=True)
    onnx = folder / f"{name}.onnx"
    for ending in (".onnx.json", ".onnx"):  # the small file first: it tells if the voice exists
        target = folder / f"{name}{ending}"
        if target.is_file() and target.stat().st_size:
            continue
        part = target.with_name(target.name + ".part")
        try:
            with httpx.stream("GET", url + ending, follow_redirects=True, timeout=60) as r:
                if r.status_code == 404:
                    raise SpeakError(f"there is no voice {name!r} (listen to the voices at {SAMPLES})")
                r.raise_for_status()
                total, done, shown = int(r.headers.get("content-length") or 0), 0, -1
                with part.open("wb") as f:
                    for chunk in r.iter_bytes(1 << 16):
                        f.write(chunk)
                        done += len(chunk)
                        if total > 1 << 20 and done * 20 // total != shown:  # every 5%
                            shown = done * 20 // total
                            progress(f"{name}: {done >> 20} of {total >> 20} MB")
        except httpx.HTTPError as e:
            part.unlink(missing_ok=True)
            raise SpeakError(f"cannot download {name}: {e}")
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        part.replace(target)
    return onnx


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
def pulse_answers() -> bool:
    """A PulseAudio server (or PipeWire's pulse layer) is running for this user."""
    if not shutil.which("pactl"):
        return True  # cannot tell: paplay will say if it fails
    try:
        return subprocess.run(["pactl", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def player(rate: int) -> list:
    """A command that plays raw 16-bit mono sound from stdin. paplay comes first when a pulse
    server answers: it works with PulseAudio and with most PipeWire setups, while pw-play
    fails where PipeWire runs without audio devices (e.g. next to PulseAudio)."""
    if shutil.which("paplay") and pulse_answers():
        return ["paplay", "--raw", f"--rate={rate}", "--channels=1", "--format=s16le"]
    if shutil.which("pw-play"):
        return ["pw-play", "--raw", "--rate", str(rate), "--channels", "1", "--format", "s16", "-"]
    if shutil.which("aplay"):
        return ["aplay", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(rate), "-c", "1"]
    raise SpeakError("no audio player found (paplay, pw-play or aplay): save to a file with -o instead")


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
        self.wav = self.proc = self.log = None
        if out and out.suffix.lower() == ".wav":
            self.wav = wave.open(str(out), "wb")
            self.wav.setnchannels(1), self.wav.setsampwidth(2), self.wav.setframerate(self.rate)
        else:
            cmd = encoder(self.rate, out, title) if out else player(self.rate)
            # the player's messages are kept, to say why it failed; ffmpeg's go to the terminal
            self.log = None if out else tempfile.TemporaryFile()
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=self.log)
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
            raise SpeakError(f"the audio {'encoder' if self.out else 'player'} stopped: {self.error}"
                             + (self.player_said() if self.proc and self.proc.poll() is not None else ""))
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
            raise SpeakError(f"the audio {'encoder' if self.out else 'player'} stopped: {self.error}"
                             + (self.player_said() if self.proc and self.proc.poll() is not None else ""))
        if self.proc and wait and self.proc.returncode:
            raise SpeakError(f"{'ffmpeg' if self.out else 'the audio player'} failed "
                             f"(exit {self.proc.returncode}){self.player_said()}")

    def player_said(self) -> str:
        """': <the player's last message>', or ''."""
        if not self.log:
            return ""
        self.log.seek(0)
        lines = [l for l in self.log.read().decode(errors="replace").splitlines() if l.strip()]
        return f" ({self.proc.args[0]}): {lines[-1].strip()}" if lines else f" ({self.proc.args[0]})"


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
