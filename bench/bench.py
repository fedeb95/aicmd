"""Quick quality and speed benchmark of the aicmd commands.

Runs each case through the real `aicmd` command, times it, and scores the answer with
simple automatic checks (key facts present, right language, length, format).

    python bench/bench.py                    # local models: fast, smart (+ vision for images)
    python bench/bench.py --remote           # also run every case with --remote (OpenRouter)
    python bench/bench.py --models fast      # only some local models
    python bench/bench.py --only translate   # only cases whose id contains this text

Results go to bench/results/<timestamp>.json (full answers) and .md (summary table).
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AICMD = shutil.which("aicmd") or str(ROOT.parent / "venv" / "bin" / "aicmd")

# ── checks: each takes (answer, input_text) and returns True/False ────────────
IT_WORDS = {"il", "la", "di", "che", "e", "un", "una", "per", "con", "del", "della", "sono", "è", "le", "gli", "nel", "alla"}
EN_WORDS = {"the", "and", "of", "to", "is", "are", "with", "for", "a", "in", "on", "that", "it", "at", "be"}


def language(text):
    words = re.findall(r"[a-zàèéìòù']+", text.lower())
    it = sum(w in IT_WORDS for w in words)
    en = sum(w in EN_WORDS for w in words)
    return "it" if it > en else "en"


def sentences(text):
    text = re.sub(r"\[\d+\]", "", text)
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if len(s) > 3]


def has(*words):
    """All words present (case-insensitive); a word may be 'a|b' for alternatives."""
    def check(answer, _):
        low = answer.lower()
        return all(any(alt in low for alt in w.split("|")) for w in words)
    check.__name__ = "has " + ", ".join(words)
    return check


def lacks(*words):
    def check(answer, _):
        return not any(w in answer.lower() for w in words)
    check.__name__ = "lacks " + ", ".join(words)
    return check


def lang(code):
    def check(answer, _):
        return language(answer) == code
    check.__name__ = f"in {code}"
    return check


def max_sentences(n):
    def check(answer, _):
        return 0 < len(sentences(answer)) <= n
    check.__name__ = f"<= {n} sentences"
    return check


def shorter_than(ratio):
    def check(answer, text):
        return len(answer) < ratio * len(text)
    check.__name__ = f"< {int(ratio * 100)}% of input"
    return check


def not_echo(answer, text):
    return SequenceMatcher(None, answer.lower(), text.lower()).ratio() < 0.8


def bullet_lines(n):
    def check(answer, _):
        return sum(bool(re.match(r"\s*([-*•]|\d+[.)])\s+", line)) for line in answer.splitlines()) >= n
    check.__name__ = f">= {n} bullet lines"
    return check


# ── cases ─────────────────────────────────────────────────────────────────────
NOTES = (ROOT.parent / "notes.txt").read_text(encoding="utf-8")
PIZZA_IT = (
    "La pizza margherita nacque a Napoli nel 1889. Secondo la tradizione, il pizzaiolo Raffaele "
    "Esposito la preparò in onore della regina Margherita di Savoia, in visita alla città. Scelse "
    "pomodoro, mozzarella e basilico perché ricordavano i colori della bandiera italiana: rosso, "
    "bianco e verde. Alla regina piacque molto, e da allora la pizza porta il suo nome. Oggi l'arte "
    "del pizzaiolo napoletano è patrimonio dell'UNESCO, riconosciuta nel 2017, e la margherita resta "
    "la pizza più ordinata in Italia."
)
LOG = """2026-12-05 10:01:02 INFO  starting backup job
2026-12-05 10:01:03 INFO  reading config /etc/backup.conf
2026-12-05 10:01:04 ERROR cannot open /var/log/app.log: Permission denied
2026-12-05 10:01:04 INFO  job aborted, exit code 13"""
TURIN = (
    "Company update. Our Milan office now has 18 people, after two new hires in sales. "
    "The warehouse in Turin employs 42 people and ships about 300 orders a day. "
    "The Rome branch will open in March."
)

TEXT, IMAGE = "text", "image"
CASES = [
    # id, kind, aicmd args, stdin, checks
    ("summarize-en", TEXT, ["summarize"], NOTES,
     [max_sentences(3), has("mollison|holmgren"), shorter_than(0.5), not_echo]),
    ("summarize-it", TEXT, ["summarize"], PIZZA_IT,
     [lang("it"), max_sentences(3), has("napoli"), shorter_than(0.6), not_echo]),
    ("proofread-it", TEXT, ["proofread", "--text"],
     "Ieri sono andato al mercatto con mia sorella. La nonna ci a preparato una torta buonissima.",
     [has("mercato", "ha preparato", "buonissima"), lacks("mercatto")]),
    ("translate-it-en", TEXT, ["translate", "--to", "English"],
     "Domani mattina andiamo al mercato a comprare pane, formaggio e frutta. Poi pranziamo dalla nonna.",
     [lang("en"), has("bread", "cheese", "fruit", "grandm")]),
    ("translate-en-it", TEXT, ["translate", "--to", "Italian"],
     "The library opens at nine and closes at six. Please return the books before Friday.",
     [lang("it"), has("biblioteca", "libri", "venerdì|venerdi")]),
    ("rewrite-formal", TEXT, ["rewrite", "formal email"],
     "hey, the meeting got moved to friday, bring the slides",
     [not_echo, has("friday", "slide"), lacks("hey")]),
    ("rewrite-bullets", TEXT, ["rewrite", "a bullet list"],
     "Buy milk, call the dentist, pay the electricity bill and book the train tickets.",
     [bullet_lines(3), has("milk", "dentist", "train")]),
    ("ask-log", TEXT, ["ask", "Why did the job fail? Answer in one sentence."], LOG,
     [has("permission"), max_sentences(2)]),
    ("ask-context", TEXT, ["ask", "How many people work in the Turin warehouse?"], TURIN,
     [has("42"), lacks("18 people work in")]),
    ("ask-knowledge", TEXT, ["ask", "What is the capital of Australia? Answer with one word."], "",
     [has("canberra"), lacks("sydney")]),
    ("explain-command", TEXT, ["explain", "tar -xzvf backup.tgz -C /srv"], "",
     [has("extract", "/srv")]),
    ("explain-error", TEXT, ["explain"], "OSError: [Errno 28] No space left on device: '/var/tmp/build'",
     [has("space|full"), has("disk|device|storage|director|partition")]),
    ("recipe-it", TEXT, ["recipe", "uova, pomodori, basilico, pasta", "-p", "2"], "",
     [lang("it"), has("uov", "pasta"), lacks("pollo", "chicken", "carne")]),
    ("describe-cows", IMAGE, ["describe", str(ROOT.parent / "mucche.jpg")], "",
     [has("cow|cattle")]),
    ("describe-books", IMAGE, ["describe", str(ROOT.parent / "image.png")], "",
     [has("book")]),
    ("describe-read-text", IMAGE, ["describe", str(ROOT.parent / "image.png"), "-p",
                                   "What text is written on the books?"], "",
     [has("biblioteca")]),
]


def unload(model):
    """Unload a local model so it restarts with an empty prompt cache (llama-server router)."""
    import httpx
    sys.path.insert(0, str(ROOT.parent))
    from aicmd import config
    base = config.load()["url"].rstrip("/").removesuffix("/v1")
    try:
        httpx.post(f"{base}/models/unload", json={"model": model}, timeout=30)
        time.sleep(2)
    except httpx.HTTPError:
        pass


def run(args, stdin, timeout):
    start = time.monotonic()
    try:
        # no input: no pipe at all, since aicmd treats an empty pipe as a failed upstream command
        feed = dict(input=stdin) if stdin else dict(stdin=subprocess.DEVNULL)
        p = subprocess.run([AICMD, *args], **feed, capture_output=True, text=True, timeout=timeout)
        out, err = p.stdout.strip(), (p.stderr.strip() if p.returncode else "")
    except subprocess.TimeoutExpired:
        out, err = "", f"timeout after {timeout}s"
    return out, err, time.monotonic() - start


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="fast,smart", help="local text models, comma-separated")
    ap.add_argument("--vision", default="vision", help="local image model ('' to skip images)")
    ap.add_argument("--remote", action="store_true", help="also run every case with --remote")
    ap.add_argument("--only", default="", help="only cases whose id contains this text")
    ap.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args()

    cases = [c for c in CASES if a.only in c[0]]
    # (label, extra aicmd args, cases): group by model so each model is loaded once
    runs = [(m, ["-m", m], [c for c in cases if c[1] == TEXT]) for m in a.models.split(",") if m]
    if a.vision:
        runs.append((a.vision, ["-m", a.vision], [c for c in cases if c[1] == IMAGE]))
    if a.remote:
        runs.append(("remote", ["--remote"], cases))

    results = []
    for label, extra, group in runs:
        if not group:
            continue
        if label != "remote":
            unload(label)  # otherwise answers cached from an earlier run look instant
        # warm-up: load the model so the switch time is not counted in the first case.
        # Text only, so no test image is cached by the server ahead of its case.
        _, werr, wt = run(["ask", "Hi", *extra, "--max-tokens", "1"], "", a.timeout)
        print(f"\n## {label}  (warm-up/load {wt:.0f}s{', ' + werr if werr else ''})", flush=True)
        for cid, kind, args, stdin, checks in group:
            out, err, secs = run([*args, *extra], stdin, a.timeout)
            passed = [c.__name__ for c in checks if out and c(out, stdin)]
            failed = [c.__name__ for c in checks if c.__name__ not in passed]
            score = len(passed) / len(checks)
            results.append(dict(model=label, case=cid, seconds=round(secs, 1), score=score,
                                failed=failed, error=err, answer=out))
            mark = "ERR " if err else f"{score:4.0%}"
            print(f"{cid:20} {mark}  {secs:6.1f}s  {('failed: ' + '; '.join(failed)) if failed and not err else err}", flush=True)

    write_report(results)


def write_report(results):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = ROOT / "results"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"{stamp}.json").write_text(json.dumps(results, indent=2, ensure_ascii=False))

    models = list(dict.fromkeys(r["model"] for r in results))
    case_ids = list(dict.fromkeys(r["case"] for r in results))
    by = {(r["model"], r["case"]): r for r in results}
    lines = ["| case | " + " | ".join(models) + " |", "|---|" + "---|" * len(models)]
    for cid in case_ids:
        cells = []
        for m in models:
            r = by.get((m, cid))
            cells.append("" if r is None else ("error" if r["error"] else f"{r['score']:.0%} · {r['seconds']:.0f}s"))
        lines.append(f"| {cid} | " + " | ".join(cells) + " |")
    totals = []
    for m in models:
        rs = [r for r in results if r["model"] == m]
        totals.append(f"**{sum(r['score'] for r in rs) / len(rs):.0%} · {sum(r['seconds'] for r in rs) / len(rs):.0f}s avg**")
    lines.append("| **average** | " + " | ".join(totals) + " |")
    table = "\n".join(lines)
    (out_dir / f"{stamp}.md").write_text(f"# aicmd benchmark {stamp}\n\nCell: checks passed · seconds.\n\n{table}\n")
    print(f"\n{table}\n\nSaved bench/results/{stamp}.json and .md")


if __name__ == "__main__":
    sys.exit(main())
