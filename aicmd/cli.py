"""aicmd: small Unix-style AI commands. Each command is a prompt; text comes from a file or stdin."""
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import Callable, Iterator, Optional

import httpx
import typer
from typing_extensions import Annotated

from . import config, llm, pager

app = typer.Typer(help="AI-powered Unix-style commands.", no_args_is_help=True, add_completion=False)

# Options shared by every command
Model = Annotated[Optional[str], typer.Option("--model", "-m", help="Model name (local: fast, smart, vision).")]
Remote = Annotated[bool, typer.Option("--remote", "-r", help="Use the remote backend (OpenRouter) instead of the local server.")]
MaxTokens = Annotated[int, typer.Option(help="Maximum length of the answer, in tokens.")]
Timeout = Annotated[Optional[int], typer.Option(help="Seconds to wait for the answer.")]
Cut = Annotated[bool, typer.Option("--cut", help="If the input is too long for the model, read only the part "
                                                    "that fits instead of reading it all in parts (much faster).")]
InputFile = Annotated[Optional[Path], typer.Argument(help="File to read; stdin if omitted.", exists=True, dir_okay=False)]


def fail(message: str, code: int = 1):
    typer.echo(f"aicmd: {message}", err=True)
    raise typer.Exit(code)


def stdin_is_pipe() -> bool:
    try:
        return stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode)
    except (OSError, ValueError, AttributeError):  # no real file descriptor (e.g. in tests)
        return False


def read_input(file: Optional[Path]) -> str:
    if file is not None:
        text = file.read_text(encoding="utf-8", errors="replace")
    elif sys.stdin.isatty():
        raise typer.BadParameter("give a file or pipe text on stdin")
    else:
        text = sys.stdin.read()
    if not text.strip():
        fail("the input is empty" + (" (did the previous command in the pipe fail?)" if file is None else ""))
    return text


def task(instruction: str) -> Callable[[str], list]:
    # Instruction alone in the system prompt, text alone in the user message: the layout
    # the 0.5B model followed on every task. Putting the instruction next to the text,
    # or adding an "output only the result" rule, made it echo the input instead.
    return lambda text: [{"role": "system", "content": instruction}, {"role": "user", "content": text}]


def line_key(line: str) -> str:
    """A line without list markers, to spot the same line said again."""
    return re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip().lower()


def without_loops(chunks: Iterator[str], give_up: int = 3) -> Iterator[str]:
    """Pass the reply through line by line, dropping lines already said, and stop after
    *give_up* repeats with nothing new in between: asked for a list, the 0.5B model can
    repeat one item until max_tokens. Closing the stream early also stops the server.
    Blank lines are kept (one at a time) but neither count as new nor as repeats."""
    seen, repeats, blank, line = set(), 0, False, ""
    for chunk in chunks:
        line += chunk
        while "\n" in line:
            done, line = line.split("\n", 1)
            key = line_key(done)
            if not key:
                blank = True
                continue
            if key in seen:
                repeats += 1
                if repeats >= give_up:
                    return
                continue
            seen.add(key)
            repeats = 0
            yield ("\n" if blank else "") + done + "\n"
            blank = False
    if line_key(line) and line_key(line) not in seen:
        yield ("\n" if blank else "") + line


# ── sending requests ──────────────────────────────────────────────────────────
class Job:
    """Where and how one command's requests go."""

    printed = False  # some answer text already reached stdout

    def __init__(self, *, model: Optional[str], remote: bool, max_tokens: int,
                 timeout: Optional[int], temperature: float, vision: bool = False, lists: bool = False):
        cfg = config.load()
        if remote:
            if not cfg["openrouter_key"]:
                fail("--remote needs openrouter_key in ~/.aicmd.yaml", 2)
            url, key, default_model = cfg["remote_url"], cfg["openrouter_key"], cfg["remote_model"]
            # openrouter/free may route to a reasoning model, whose hidden reasoning would use up
            # max_tokens before any answer appears; these short tasks don't need it.
            extra = {"reasoning": {"enabled": False}}
        else:
            url, key, extra = cfg["url"], None, None
            default_model = cfg["vision_model"] if vision else cfg["model"]
        self.max_tokens = max_tokens
        self.lists = lists  # the replies are list-like: filter repeated lines (see without_loops)
        self.opts = dict(url=url, model=model or default_model, api_key=key, max_tokens=max_tokens,
                         temperature=temperature, timeout=timeout or cfg["timeout"], extra=extra)

    def reply(self, messages: list, max_tokens: Optional[int] = None) -> str:
        """The whole reply, for intermediate steps."""
        opts = {**self.opts, "max_tokens": min(max_tokens or self.max_tokens, self.max_tokens)}
        return "".join(self.stream(messages, opts)).strip()

    def stream(self, messages: list, opts: Optional[dict] = None) -> Iterator[str]:
        chunks = llm.stream(messages, **(opts or self.opts))
        return without_loops(chunks) if self.lists else chunks

    def show(self, messages: list, before: str = "") -> bool:
        """Stream the reply to stdout, preceded by *before* once text arrives. True if any did."""
        started = False
        for chunk in self.stream(messages):
            if not started:  # some models open with a stray space or newline
                chunk = chunk.lstrip()
                if not chunk:
                    continue
                started = Job.printed = True
                sys.stdout.write(before)
            sys.stdout.write(chunk)
            sys.stdout.flush()
        return started


# ── input longer than the model's context ─────────────────────────────────────
# The server rejects an oversized request after tokenizing it, before doing any work, and
# says how many tokens it had: that tells how to split the text, and a retry is cheap.
def note(message: str) -> None:
    typer.echo(f"aicmd: {message}", err=True)


def in_parts(job: Job, text: str, err: llm.ContextTooLong, use: Callable[[str], object],
             announce: str = "", progress: bool = False) -> list:
    """Split *text* into parts that fit, as measured by *err*, and return [use(part), ...]."""
    size = pager.part_size(len(text), err.n_prompt, err.n_ctx, job.max_tokens)
    if size < 100:
        raise llm.LLMError(f"{err} (lower --max-tokens)")
    parts = pager.split(text, size)
    if announce:
        note(f"the input is too long for the model ({err.n_prompt:,} tokens, context {err.n_ctx:,}): "
             f"{announce} in {len(parts)} parts. --remote is much faster; --cut reads only the part that fits.")
    results, start = [], time.monotonic()
    for i, part in enumerate(parts, 1):
        results += fitting(job, part, use)
        if progress and i < len(parts):
            left = (time.monotonic() - start) / i * (len(parts) - i)
            note(f"part {i}/{len(parts)} read, about {left / 60:.0f} min left" if left >= 90
                 else f"part {i}/{len(parts)} read, about {left:.0f} s left")
    return results


def fitting(job: Job, text: str, use: Callable[[str], object]) -> list:
    """[use(text)], or, if text is too long, use() on each of its parts in order."""
    try:
        return [use(text)]
    except llm.ContextTooLong as e:
        if len(text) < 200:
            raise
        return in_parts(job, text, e, use)


def each_part(job: Job, build: Callable[[str], list], text: str, doing: str, headers: bool = False) -> None:
    """Process the parts one by one and print each result as soon as it is ready, in order
    (translate, rewrite; ask, where *headers* says which lines of the input each answer is about)."""
    joint, line = "", 1  # what separated the previous part from this one; its first line

    def use(part: str) -> None:
        nonlocal joint, line
        before = joint if Job.printed else ""
        if headers:
            before += f"── lines {line}-{line + part.rstrip(chr(10)).count(chr(10))} ──\n"
        job.show(build(part), before=before)
        joint = "\n\n" if headers or part.endswith("\n\n") else "\n" if part.endswith("\n") else " "
        line += part.count("\n")

    try:
        job.show(build(text))  # the whole text fits: one answer, no header
    except llm.ContextTooLong as e:
        in_parts(job, text, e, use, announce=doing)


def condensed(job: Job, build: Callable[[str], list], text: str, digest_tokens: int = 300) -> None:
    """Answer build(text). If text is too long, apply build() to each part, then to the
    joined results, repeating while they are still too long (summarize: a summary of summaries)."""
    for _ in range(4):
        try:
            job.show(build(text))
            return
        except llm.ContextTooLong as e:
            notes = in_parts(job, text, e, lambda part: job.reply(build(part), digest_tokens),
                             announce="reading it", progress=True)
            shorter = "\n\n".join(n for n in notes if n)
            if len(shorter) > 0.8 * len(text):
                raise llm.LLMError("the input does not get shorter when read in parts; try --cut or --remote")
            text = shorter
    raise llm.LLMError("the input is still too long after several passes; try --cut or --remote")


def cut(job: Job, build: Callable[[str], list], text: str, keep: str) -> None:
    """Answer from only the part of *text* that fits: its head, or its tail for keep="tail"."""
    full = len(text)
    for _ in range(4):
        try:
            if len(text) < full:
                part = "last" if keep == "tail" else "first"
                note(f"the input is too long for the model: reading only its {part} "
                     f"{len(text) * 100 // full or 1}%")
            job.show(build(text))
            return
        except llm.ContextTooLong as e:
            chars = pager.part_size(len(text), e.n_prompt, e.n_ctx, job.max_tokens)
            if chars < 100:
                raise llm.LLMError(f"{e} (lower --max-tokens)")
            text = text[-chars:] if keep == "tail" else text[:chars]
    raise llm.LLMError("could not make the input fit; try --remote")


def respond(job: Job, go: Callable[[], None]) -> None:
    """Run *go*, which prints the answer, and report errors the Unix way."""
    Job.printed = False
    try:
        go()
        if not Job.printed:
            raise llm.LLMError("the model returned no text (if it reasons before answering, raise --max-tokens)")
        sys.stdout.write("\n")
    except llm.LLMError as e:
        typer.echo(("\n" if Job.printed else "") + f"aicmd: {e}", err=True)
        raise typer.Exit(1)
    except KeyboardInterrupt:
        raise typer.Exit(130)


@app.command()
def summarize(file: InputFile = None, model: Model = None, remote: Remote = False, cut_input: Cut = False,
              max_tokens: MaxTokens = 200, timeout: Timeout = None):
    """Summarize text. Long text is summarized part by part, then the summaries are summarized."""
    text = read_input(file)
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.1, lists=True)
    build = task("Summarize the following text in at most three sentences, in the same language as the text. "
                 "Keep key facts and names.")
    respond(job, lambda: cut(job, build, text, "head") if cut_input
            else condensed(job, build, text))


@app.command()
def rewrite(style: Annotated[str, typer.Argument(help="How to rewrite, e.g. 'formal', 'shorter', 'as a bullet list'.")],
            file: InputFile = None, model: Model = None, remote: Remote = False, cut_input: Cut = False,
            max_tokens: MaxTokens = 512, timeout: Timeout = None):
    """Rewrite text following a style or instruction. Long text is rewritten part by part."""
    text = read_input(file)
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.3)
    build = task(f"Rewrite the following text as: {style}.")
    respond(job, lambda: cut(job, build, text, "head") if cut_input
            else each_part(job, build, text, doing="rewriting it"))


@app.command()
def translate(to: Annotated[str, typer.Option("--to", "-t", help="Target language, e.g. English, it, es.")],
              file: InputFile = None, model: Model = None, remote: Remote = False, cut_input: Cut = False,
              max_tokens: MaxTokens = 1024, timeout: Timeout = None):
    """Translate text. Long text is translated part by part."""
    text = read_input(file)
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.1)
    build = task(f"Translate the following text into {to}, keeping its formatting.")
    respond(job, lambda: cut(job, build, text, "head") if cut_input
            else each_part(job, build, text, doing="translating it"))


@app.command()
def describe(image: Annotated[Path, typer.Argument(help="Image file (jpg, png, webp...).", exists=True, dir_okay=False)],
             prompt: Annotated[str, typer.Option("--prompt", "-p", help="What to ask about the image.")] = "Describe this image in one or two sentences.",
             model: Model = None, remote: Remote = False, max_tokens: MaxTokens = 120, timeout: Timeout = None):
    """Describe an image (or ask something about it)."""
    messages = [{"role": "user", "content": [{"type": "text", "text": prompt}, llm.image_part(image)]}]
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.1, vision=True)
    respond(job, lambda: job.show(messages))


@app.command()
def ask(question: Annotated[str, typer.Argument(help="Your question. Piped stdin is added as context.")],
        model: Model = None, remote: Remote = False, cut_input: Cut = False,
        max_tokens: MaxTokens = 512, timeout: Timeout = None):
    """Ask a question, optionally about piped text:  cat error.log | aicmd ask "what went wrong?"
    Long piped text is read part by part, with one answer per part;
    with --cut, only its end is read (the latest lines of a log)."""
    context = "" if sys.stdin.isatty() else sys.stdin.read().strip()
    if not context and stdin_is_pipe():
        fail("nothing came through the pipe (did the previous command fail?)")

    def build(context: str) -> list:
        return [{"role": "user", "content": f"{context}\n\n---\n\n{question}" if context else question}]

    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.2, lists=True)
    if cut_input:
        respond(job, lambda: cut(job, build, context, "tail"))
        return
    # Long context: the question is asked of each part and every answer is printed, headed by
    # the lines it covers. The 0.5B model could not do better: asked to copy the relevant
    # passages it answered NONE or looped, and asked to merge the answers it kept only the last.
    respond(job, lambda: each_part(job, build, context, doing="answering for each", headers=True))


@app.command()
def explain(what: Annotated[Optional[str], typer.Argument(
                help="Text to explain (a command, an error, a term...), or a file to read; stdin if omitted.")] = None,
            lang: Annotated[Optional[str], typer.Option("--lang", help="Answer language, e.g. Italian.")] = None,
            model: Model = None, remote: Remote = False, cut_input: Cut = False,
            max_tokens: MaxTokens = 400, timeout: Timeout = None):
    """Explain in simple terms what something is or means:  aicmd explain "tar -xzvf a.tgz" """
    if what is not None and not Path(what).is_file():
        text = what
    else:
        text = read_input(Path(what) if what else None)
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.2, lists=True)
    build = task("Explain the following in simple terms, briefly: what it is and what it does or means."
                 + (f" Answer in {lang}." if lang else ""))
    respond(job, lambda: cut(job, build, text, "head") if cut_input
            else each_part(job, build, text, doing="explaining each", headers=True))


@app.command()
def recipe(ingredients: Annotated[str, typer.Argument(help="Available ingredients, e.g. 'eggs, tomato, pasta'.")],
           people: Annotated[Optional[int], typer.Option("--people", "-p", help="Number of servings.")] = None,
           time: Annotated[Optional[str], typer.Option("--time", help="Time constraint, e.g. 'under 20 minutes'.")] = None,
           lang: Annotated[Optional[str], typer.Option("--lang", help="Answer language (default: same as the ingredients).")] = None,
           model: Model = None, remote: Remote = False, max_tokens: MaxTokens = 600, timeout: Timeout = None):
    """Propose one recipe using only the given ingredients."""
    request = ingredients
    if people:
        request += f"\nServings: {people}"
    if time:
        request += f"\nTime: {time}"
    language = f"in {lang}" if lang else "in the same language as the ingredients"
    build = task("You are a chef. Propose exactly one recipe that uses only these ingredients "
                 f"(plus water, salt, pepper and oil). Answer {language}, concisely: title, quantities, steps.")
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.5)
    respond(job, lambda: job.show(build(request)))


@app.command()
def models():
    """List the models offered by the local server."""
    url = config.load()["url"].rstrip("/") + "/models"
    try:
        for m in httpx.get(url, timeout=10).raise_for_status().json().get("data", []):
            typer.echo(m["id"])
    except httpx.HTTPError as e:
        typer.echo(f"aicmd: cannot list models at {url}: {e}", err=True)
        raise typer.Exit(1)
