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

from . import config, diff, documents, language, llm, pager, speed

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
        try:
            text = documents.read(file)
        except documents.DocumentError as e:
            fail(str(e))
    elif sys.stdin.isatty():
        raise typer.BadParameter("give a file or pipe text on stdin")
    else:
        text = sys.stdin.read()
    if not text.strip():
        fail("the input is empty" + (" (did the previous command in the pipe fail?)" if file is None else ""))
    return text


def answer_in(lang: Optional[str], text: str) -> str:
    """' Answer in Italian.' for the given or detected language; '' when unknown.
    Small models drift to English unless the language is named."""
    lang = lang or language.name(text)
    return f" Answer in {lang}." if lang else ""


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
    midline = False  # the last text written to stdout did not end a line
    told = False  # the user was already told how long this command will take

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
        self.local = not remote
        self.max_tokens = max_tokens
        self.expect = None  # language code the answer must be in, when known (see chunks)
        self.lists = lists  # the replies are list-like: filter repeated lines (see without_loops)
        self.model = model or default_model
        self.opts = dict(url=url, model=self.model, api_key=key, max_tokens=max_tokens,
                         temperature=temperature, timeout=timeout or cfg["timeout"], extra=extra,
                         on_timings=(lambda t: speed.record(self.model, t)) if self.local else None)

    def reply(self, messages: list, max_tokens: Optional[int] = None) -> str:
        """The whole reply, for intermediate steps."""
        opts = {**self.opts, "max_tokens": min(max_tokens or self.max_tokens, self.max_tokens)}
        return "".join(self.stream(messages, opts)).strip()

    def stream(self, messages: list, opts: Optional[dict] = None) -> Iterator[str]:
        chunks = llm.stream(messages, **(opts or self.opts))
        return without_loops(chunks) if self.lists else chunks

    def tell_wait(self, messages: list, max_tokens: int) -> None:
        """Before a long single request, say about how long it will take (once per command)."""
        if Job.told or not self.local:
            return
        chars = sum(len(m["content"]) for m in messages if isinstance(m["content"], str))
        tokens = int(chars / 3.5)  # a rough average for European languages
        if tokens > speed.context(self.model):
            return  # it will be read in parts, and in_parts says how long that takes
        eta = speed.estimate(self.model, tokens, max_tokens // 2)
        if eta and eta > 30:
            note(f"reading about {tokens:,} tokens: {speed.duration(eta)}")
            Job.told = True

    def chunks(self, messages: list, opts: Optional[dict]) -> Iterator[str]:
        """The reply's chunks. If *expect* names a language, the first words are held back and
        checked: small models sometimes drift into another language even when told which one
        to use, and then the request is made once more, more strictly, before anything is shown."""
        if not self.expect:
            yield from self.stream(messages, opts)
            return
        held, stream = [], self.stream(messages, opts)
        for chunk in stream:
            held.append(chunk)
            if len("".join(held).split()) >= 25:
                break
        got = language.detect("".join(held))
        if got and got != self.expect:
            stream.close()
            want = language.NAMES[self.expect]
            note(f"the model answered in {language.NAMES[got]} instead of {want}; asking again")
            strict = [dict(m) for m in messages]
            if strict[0]["role"] != "system":
                strict.insert(0, {"role": "system", "content": ""})
            strict[0]["content"] = (strict[0]["content"] + f" Write only in {want}.").strip()
            yield from self.stream(strict, {**(opts or self.opts), "temperature": 0.0})
            return
        yield from held
        yield from stream

    def show(self, messages: list, before: str = "", max_tokens: Optional[int] = None) -> str:
        """Stream the reply to stdout, preceded by *before* once text arrives; return the reply."""
        started, text = False, []
        opts = {**self.opts, "max_tokens": min(max_tokens, self.max_tokens)} if max_tokens else None
        self.tell_wait(messages, max_tokens or self.max_tokens)
        for chunk in self.chunks(messages, opts):
            if not started:  # some models open with a stray space or newline
                chunk = chunk.lstrip()
                if not chunk:
                    continue
                started = Job.printed = True
                sys.stdout.write(before)
            sys.stdout.write(chunk)
            sys.stdout.flush()
            Job.midline = not chunk.endswith("\n")
            text.append(chunk)
        return "".join(text).strip()


# ── input longer than the model's context ─────────────────────────────────────
# The server rejects an oversized request after tokenizing it, before doing any work, and
# says how many tokens it had: that tells how to split the text, and a retry is cheap.
def note(message: str) -> None:
    if Job.midline and sys.stderr.isatty() and sys.stdout.isatty():
        sys.stderr.write("\n")  # on a terminal, don't start the note in the middle of the answer
        Job.midline = False
    typer.echo(f"aicmd: {message}", err=True)


# Smaller parts show the first result sooner, and the model writes faster after reading less
# (on the J4125: about 15 tokens/s after a short prompt, 2-5 after 3,500 tokens); but every
# part adds a reply to write. Summarizing a 37 KB PDF (9,500 tokens): parts of 3,500 tokens,
# 8.5 min, the first text at the end; of 1,500, 9.5 min, first text after 40 s; of 2,500,
# 7.5 min, first text after 50 s.
PART_TOKENS = 2500


def in_parts(job: Job, text: str, err: llm.ContextTooLong, use: Callable[[str], object],
             announce: str = "", part_tokens: Optional[int] = None,
             writes_per_part: Optional[int] = None, on_parts: Optional[Callable[[int], None]] = None) -> list:
    """Split *text* into parts that fit, as measured by *err*, and return [use(part), ...].
    *part_tokens* caps the part size; *writes_per_part* is the expected reply length
    (None: as long as the part, as in a translation), for the time estimate."""
    room = min(err.n_ctx, (part_tokens or err.n_ctx) + job.max_tokens + 64)
    size = pager.part_size(len(text), err.n_prompt, room, job.max_tokens)
    if size < 100:
        raise llm.LLMError(f"{err} (lower --max-tokens)")
    parts = pager.split(text, size)
    if on_parts:
        on_parts(len(parts))
    speed.record_context(job.model, err.n_ctx)
    Job.told = True
    if announce:
        writes = (writes_per_part * len(parts)) if writes_per_part else err.n_prompt
        eta = speed.estimate(job.model, err.n_prompt, writes) if job.local else None
        note(f"the input is too long for the model ({err.n_prompt:,} tokens, context {err.n_ctx:,}): "
             f"{announce} in {len(parts)} parts" + (f", {speed.duration(eta)}" if eta else "") +
             ". --remote is much faster; --cut reads only the part that fits.")
    results, start = [], time.monotonic()
    for i, part in enumerate(parts, 1):
        if announce and len(parts) > 1:
            left = (time.monotonic() - start) / (i - 1) * (len(parts) - i + 1) if i > 1 else None
            note(f"part {i}/{len(parts)}" + (f", {speed.duration(left)} left" if left else ""))
        results += fitting(job, part, use)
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
        # translate, rewrite: small parts, so text starts to flow sooner; ask, explain: big
        # parts, since every part gets its own answer
        in_parts(job, text, e, use, announce=doing,
                 part_tokens=None if headers else PART_TOKENS, writes_per_part=job.max_tokens // 2 if headers else None)


def condensed(job: Job, build: Callable[[str], list], text: str, show_parts: bool = False,
              digest_tokens: int = 160) -> None:
    """Answer build(text). If text is too long, apply build() to each part, then to the
    joined results, repeating while they are still too long (summarize: a summary of summaries).
    With *show_parts*, each part's result is printed as soon as it is ready."""
    shown = 0  # parts printed so far, across passes

    def digest(part: str, total: int) -> str:
        nonlocal shown
        if not show_parts:
            return job.reply(build(part), digest_tokens)
        shown += 1
        return job.show(build(part), before=("\n\n" if Job.printed else "") + f"── part {shown}/{total} ──\n",
                        max_tokens=digest_tokens)

    for _ in range(4):
        try:
            job.show(build(text), before="\n\n── summary ──\n" if Job.printed else "")
            return
        except llm.ContextTooLong as e:
            total = [0]

            def use(part: str) -> str:
                return digest(part, total[0])

            notes = in_parts(job, text, e, use, announce="reading it", part_tokens=PART_TOKENS,
                             writes_per_part=digest_tokens // 2, on_parts=lambda n: total.__setitem__(0, n))
            shorter = "\n\n".join(n for n in notes if n)
            if len(shorter) > 0.8 * len(text):
                raise llm.LLMError("the input does not get shorter when read in parts; try --cut or --remote")
            text = shorter
            show_parts = False  # later passes summarize the summaries: show only the result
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
    Job.printed = Job.told = False
    try:
        go()
        if not Job.printed:
            raise llm.LLMError("the model returned no text (if it reasons before answering, raise --max-tokens)")
        sys.stdout.write("\n")
        sys.stdout.flush()  # before any note on stderr
    except llm.LLMError as e:
        typer.echo(("\n" if Job.printed else "") + f"aicmd: {e}", err=True)
        raise typer.Exit(1)
    except KeyboardInterrupt:
        raise typer.Exit(130)


@app.command()
def summarize(file: InputFile = None, model: Model = None, remote: Remote = False, cut_input: Cut = False,
              show_parts: Annotated[Optional[bool], typer.Option(
                  "--parts/--no-parts", help="For long text, also print each part's summary as soon as it is "
                                             "ready. Default: on a terminal, not in a pipe or file.")] = None,
              max_tokens: MaxTokens = 200, timeout: Timeout = None):
    """Summarize text. Long text is summarized part by part, then the summaries are summarized."""
    text = read_input(file)
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.1, lists=True)
    lang = language.name(text)
    job.expect = language.code(lang)
    build = task("Summarize the following text in at most three sentences, "
                 + (f"in {lang}. " if lang else "in the same language as the text. ")
                 + "Keep key facts and names.")
    respond(job, lambda: cut(job, build, text, "head") if cut_input
            else condensed(job, build, text, sys.stdout.isatty() if show_parts is None else show_parts))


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
def proofread(file: InputFile = None, model: Model = None, remote: Remote = False,
              show_diff: Annotated[Optional[bool], typer.Option(
                  "--diff/--text", help="Show the corrections inline, or print only the corrected text. "
                                        "Default: corrections on a terminal, text in a pipe or file.")] = None,
              max_tokens: MaxTokens = 1024, timeout: Timeout = None):
    """Correct spelling, grammar and punctuation, and show what changed. Uses the smart model
    by default: the fast one also changes words that were right."""
    text = read_input(file)
    model = model or (None if remote else "smart")
    lang = language.name(text)
    build = task("Correct the spelling, grammar and punctuation of the following text"
                 + (f", which is in {lang}" if lang else "")
                 + ". Change only what is wrong and keep everything else as it is.")
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.0)

    def correct(part: str) -> str:
        fixed = job.reply(build(part))
        if not fixed:
            raise llm.LLMError("the model returned no text")
        return fixed + part[len(part.rstrip()):]  # keep the whitespace between parts

    notes = []  # printed after the text and its final newline

    def go() -> None:
        try:
            fixed = correct(text)
        except llm.ContextTooLong as e:
            fixed = "".join(in_parts(job, text, e, correct, announce="proofreading it", part_tokens=PART_TOKENS))
        changes = diff.changes(text, fixed)
        as_diff = sys.stdout.isatty() if show_diff is None else show_diff
        color = as_diff and sys.stdout.isatty() and not os.environ.get("NO_COLOR")
        sys.stdout.write(diff.render(changes, color).rstrip() if as_diff else fixed.rstrip())
        Job.printed = True
        sys.stdout.flush()
        n, share = diff.count(changes), diff.changed_share(changes)
        notes.append("no corrections" if n == 0 else f"{n} correction{'s' * (n > 1)}")
        if share > 0.3:
            notes.append(f"the model changed {share:.0%} of the words: check the result, or try -m smart")

    respond(job, go)
    for message in notes:
        note(message)


@app.command()
def translate(to: Annotated[str, typer.Option("--to", "-t", help="Target language, e.g. English, it, es.")],
              file: InputFile = None, model: Model = None, remote: Remote = False, cut_input: Cut = False,
              max_tokens: MaxTokens = 1024, timeout: Timeout = None):
    """Translate text. Long text is translated part by part."""
    text = read_input(file)
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.1)
    job.expect = language.code(to)
    to = language.NAMES.get(job.expect, to)  # 'inglese', 'en' -> 'English': what models follow best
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

    lang = answer_in(None, question).strip()

    def build(context: str) -> list:
        asked = [{"role": "user", "content": f"{context}\n\n---\n\n{question}" if context else question}]
        return ([{"role": "system", "content": lang}] if lang else []) + asked

    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.2, lists=True)
    job.expect = language.detect(question)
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
            lang: Annotated[Optional[str], typer.Option("--lang", help="Answer language, e.g. Italian (default: the language of the text, when recognised).")] = None,
            model: Model = None, remote: Remote = False, cut_input: Cut = False,
            max_tokens: MaxTokens = 400, timeout: Timeout = None):
    """Explain in simple terms what something is or means:  aicmd explain "tar -xzvf a.tgz" """
    if what is not None and not Path(what).is_file():
        text = what
    else:
        text = read_input(Path(what) if what else None)
    job = Job(model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.2, lists=True)
    job.expect = language.code(lang) or language.detect(text)
    build = task("Explain the following in simple terms, briefly: what it is and what it does or means."
                 + answer_in(lang, text))
    respond(job, lambda: cut(job, build, text, "head") if cut_input
            else each_part(job, build, text, doing="explaining each", headers=True))


# ── books and speech ─────────────────────────────────────────────────────────
ChapterOpt = Annotated[Optional[str], typer.Option(
    "--chapter", "-c", help="EPUB books: which chapters, e.g. 3, 3-5 or 1,4 (see aicmd chapters).")]


def book_chapters(file: Path) -> list:
    from . import epub
    if file.suffix.lower() != ".epub":
        fail(f"{file.name} is not an EPUB book (--chapter and chapters work on .epub files)")
    try:
        return epub.chapters(file)
    except epub.EpubError as e:
        fail(str(e))


def chosen_text(file: Optional[Path], chapter: Optional[str]) -> tuple:
    """(text, title) of the input, or of the chosen chapters of a book."""
    if chapter is None:
        return read_input(file), None
    if file is None:
        raise typer.BadParameter("--chapter needs an EPUB file")
    from . import epub
    found = book_chapters(file)
    try:
        numbers = epub.pick(chapter, len(found))
    except ValueError as e:
        fail(str(e))
    text = "\n\n".join(found[n - 1].text for n in numbers)
    if not text.strip():
        fail(f"chapter {chapter} has no text")
    return text, " · ".join(found[n - 1].title for n in numbers)


@app.command()
def chapters(book: Annotated[Path, typer.Argument(help="EPUB book.", exists=True, dir_okay=False)]):
    """List the chapters of an EPUB book, with their length and about how long they take to read aloud."""
    from . import speak as speech
    for n, c in enumerate(book_chapters(book), 1):
        title = "  " * c.depth + c.title
        typer.echo(f"{n:3}  {title[:64]:64} {c.words:7,} words  ~{speech.minutes(c.words):4.0f} min".replace(",", "."))


ParagraphOpt = Annotated[Optional[str], typer.Option(
    "--paragraph", "-p", help="Which paragraphs, e.g. 12, 12-14, 12- (to the end) or 1,4; "
                              "numbers as shown by aicmd text --numbered.")]


@app.command()
def text(file: Annotated[Path, typer.Argument(help="File to read: text, PDF, DOCX, ODT, HTML, EPUB.",
                                              exists=True, dir_okay=False)],
         chapter: ChapterOpt = None, paragraph: ParagraphOpt = None,
         number: Annotated[bool, typer.Option("--numbered", "-n", help="Number the paragraphs, as speak counts them.")] = False):
    """Print the plain text of a file, or of some chapters of a book, to pipe into other commands:
    aicmd text book.epub -c 3 | aicmd summarize"""
    body = chosen_text(file, chapter)[0]
    if not (number or paragraph):
        typer.echo(body)
        return
    from . import epub, speak as speech
    paras = speech.paragraphs(body)
    try:
        picked = epub.pick(paragraph, len(paras), "paragraph") if paragraph else range(1, len(paras) + 1)
    except ValueError as e:
        fail(str(e))
    width = len(str(len(paras)))
    typer.echo("\n\n".join(f"[{n:>{width}}] {paras[n - 1]}" if number else paras[n - 1] for n in picked))


@app.command()
def speak(file: InputFile = None, chapter: ChapterOpt = None,
          output: Annotated[Optional[Path], typer.Option(
              "--output", "-o", help="Save to this file instead of playing: .mp3, .opus, .ogg, .m4a, .flac or .wav.")] = None,
          voice: Annotated[Optional[str], typer.Option(
              "--voice", "-v", help="Piper voice: a name in ~/models/voices (or part of it), or an .onnx file.")] = None,
          speed: Annotated[float, typer.Option(help="Speaking speed, e.g. 0.9 or 1.2.", min=0.5, max=2.0)] = 1.0,
          paragraph: ParagraphOpt = None,
          title: Annotated[Optional[str], typer.Option(help="Title to store in the audio file "
                                                            "(default: the chapter's title).")] = None):
    """Read text aloud, one paragraph at a time, or save it as an audio file.

    aicmd speak book.epub -c 3            plays chapter 3 while making the rest
    aicmd speak book.epub -c 3 -o c3.mp3  saves it
    aicmd speak book.epub -c 3 -p 12-     plays it from paragraph 12
    aicmd summarize notes.txt | aicmd speak"""
    from . import speak as speech
    body, chapter_title = chosen_text(file, chapter)
    paras = speech.paragraphs(body)
    if not paras:
        fail("nothing to read aloud")
    from . import epub
    try:
        picked = [n - 1 for n in epub.pick(paragraph, len(paras), "paragraph")] if paragraph else list(range(len(paras)))
    except ValueError as e:
        fail(str(e))
    try:
        cfg = config.load()
        text_lang = language.detect(body)
        path = speech.find_voice(voice or cfg["voice"] or speech.voice_for(text_lang, cfg["voices"]))
        voice_lang = speech.voice_language(path)
        if voice_lang and text_lang and voice_lang != text_lang:
            note(f"the text looks {language.name(body)}, but the voice {path.stem} speaks "
                 f"{language.NAMES.get(voice_lang, voice_lang)}: pick another with --voice, or add one "
                 f"with aicmd voices add (listen to them at {speech.SAMPLES})")
        if output and output.suffix.lower() not in speech.CODECS and output.suffix.lower() != ".wav":
            fail(f"cannot save {output.suffix or 'files without an extension'}: use .mp3, .opus, .ogg, .m4a, .flac or .wav")
        words = sum(len(paras[i].split()) for i in picked)
        count = f"{len(picked)} of {len(paras)} paragraphs" if paragraph else f"{len(paras)} paragraphs"
        note(f"{count}, about {speech.clock(speech.minutes(words) * 60 / speed)} "
             f"of audio, voice {path.stem}" + (f" → {output}" if output else ""))
        seconds = speech.run(paras, speech.Voice(path, speed), output, title or chapter_title, picked)
    except speech.SpeakError as e:
        fail(str(e))
    except KeyboardInterrupt:
        raise typer.Exit(130)
    if output:
        note(f"saved {speech.clock(seconds)} of audio to {output}")


voices_app = typer.Typer(help="List the voices for speak, or download more.", no_args_is_help=False)
app.add_typer(voices_app, name="voices")


@voices_app.callback(invoke_without_command=True)
def voices(ctx: typer.Context):
    """List the voices for speak, and which one reads each language.
    aicmd voices add en_GB-alan-medium   downloads another voice"""
    if ctx.invoked_subcommand:
        return
    from . import speak as speech
    cfg = config.load()
    try:  # voice: in the config reads every text
        forced = speech.find_voice(cfg["voice"]).stem if cfg["voice"] else None
    except speech.SpeakError as e:
        fail(f"voice: in {config.PATH}: {e}")
    by_language = {} if forced else cfg["voices"]
    have = speech.installed()
    for name in have:
        lang = speech.voice_language(speech.voices_dir() / f"{name}.onnx")
        reads = [language.NAMES.get(code, code) for code, voice in by_language.items() if voice == name]
        use = ("reads every text (voice: in ~/.aicmd.yaml)" if name == forced else
               f"reads {' and '.join(reads)} text" if reads else "")
        typer.echo(f"{name:<28} {language.NAMES.get(lang, lang or '?'):<10} {use}".rstrip())
    for code, name in by_language.items():
        if name not in have:
            typer.echo(f"{name:<28} {language.NAMES.get(code, code):<10} not installed: aicmd voices add {name}")
    if not have and not by_language:
        typer.echo(f"no voices in {speech.voices_dir()}: aicmd voices add en_US-lessac-medium")


@voices_app.command("add")
def voices_add(names: Annotated[list[str], typer.Argument(
        help="Piper voice names, e.g. en_US-lessac-medium it_IT-paola-medium.")]):
    """Download voices into the voices folder (about 20-120 MB each). Listen to them first at
    https://rhasspy.github.io/piper-samples"""
    from . import speak as speech
    tty = sys.stderr.isatty()

    def progress(message: str) -> None:
        if tty:
            sys.stderr.write(f"\r\033[Kaicmd: downloading {message}")
            sys.stderr.flush()

    for name in names:
        if name in speech.installed():
            note(f"{name} is already installed")
            continue
        try:
            path = speech.download_voice(name, progress)
        except speech.SpeakError as e:
            if tty:
                sys.stderr.write("\r\033[K")
            fail(str(e))
        except KeyboardInterrupt:
            raise typer.Exit(130)
        if tty:
            sys.stderr.write("\r\033[K")
        lang = speech.voice_language(path)
        note(f"added {name} ({language.NAMES.get(lang, lang or 'unknown language')}) to {path.parent}")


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


@app.command()
def window(action: Annotated[str, typer.Argument(help="summarize, translate, proofread, rewrite, explain, ask or describe.")],
           file: Annotated[Path, typer.Argument(help="The file to work on.", exists=True, dir_okay=False)]):
    """Run a command on a file and show the answer in a window (used by the right-click menu)."""
    from . import gui
    if action not in gui.ACTIONS:
        fail(f"unknown action {action!r}; choose one of: {', '.join(gui.ACTIONS)}")
    raise typer.Exit(gui.run(action, file.resolve()))


@app.command()
def desktop(what: Annotated[str, typer.Argument(help="install or remove")]):
    """Add (or remove) aicmd to the file manager's right-click menu, and an "AI chat" launcher."""
    from . import desktop as integration
    if what == "install":
        chat = config.load()["url"].rstrip("/").removesuffix("/v1")
        for path in integration.install(chat):
            typer.echo(f"wrote {path}")
        typer.echo("Right-click a file, then Scripts > AI (GNOME Files, Nemo, Caja) or AI (Dolphin).")
    elif what == "remove":
        removed = integration.remove()
        for path in removed:
            typer.echo(f"removed {path}")
        if not removed:
            typer.echo("nothing to remove")
    else:
        fail("say install or remove")


# ── custom commands, from ~/.aicmd.yaml ───────────────────────────────────────
# A custom command is a prompt plus a few settings; it gets the same input reading,
# language hints, long-input handling and options as the built-in commands.
CUSTOM_DEFAULTS = {"prompt": None, "help": "", "input": "text", "lang": "auto", "long_input": "parts",
                   "model": None, "temperature": 0.2, "max_tokens": 512}
CUSTOM_INPUTS = ("text", "argument", "none")
CUSTOM_LONG_INPUT = ("parts", "answers", "condense", "cut")


class CustomError(ValueError):
    pass


def custom_spec(spec) -> dict:
    """One custom command's settings, checked, with the defaults filled in."""
    if not isinstance(spec, dict):
        raise CustomError("expected its settings below it (prompt: ...)")
    unknown = sorted(set(spec) - set(CUSTOM_DEFAULTS))
    if unknown:
        raise CustomError(f"unknown setting {', '.join(unknown)} (known: {', '.join(CUSTOM_DEFAULTS)})")
    s = {**CUSTOM_DEFAULTS, **spec}
    if not isinstance(s["prompt"], str) or not s["prompt"].strip():
        raise CustomError("needs a prompt")
    for key, allowed in (("input", CUSTOM_INPUTS), ("long_input", CUSTOM_LONG_INPUT)):
        if s[key] not in allowed:
            raise CustomError(f"{key} must be one of {', '.join(allowed)}, not {s[key]!r}")
    if s["lang"] in (None, False):
        s["lang"] = "none"
    if not isinstance(s["lang"], str):
        raise CustomError("lang must be auto, none or a language name such as Italian")
    t = s["temperature"]
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 <= t <= 2:
        raise CustomError("temperature must be a number from 0 to 2")
    if isinstance(s["max_tokens"], bool) or not isinstance(s["max_tokens"], int) or s["max_tokens"] < 1:
        raise CustomError("max_tokens must be a whole number above 0")
    return s


def custom_command(s: dict) -> Callable:
    """The Typer callback for a custom command with settings *s* (from custom_spec)."""

    def run(text: str, model: Optional[str], remote: bool, max_tokens: int,
            timeout: Optional[int], cut_input: bool = False) -> None:
        instruction = s["prompt"].strip()
        if s["lang"] == "auto":
            instruction += answer_in(None, text) if text else ""
            expect = language.detect(text) if text else None
        elif s["lang"] == "none":
            expect = None
        else:
            instruction += f" Answer in {s['lang']}."
            expect = language.code(s["lang"])
        mode = "cut" if cut_input else s["long_input"]
        job = Job(model=model or (None if remote else s["model"]), remote=remote, max_tokens=max_tokens,
                  timeout=timeout, temperature=s["temperature"], lists=mode in ("answers", "condense"))
        job.expect = expect
        if s["input"] == "none":
            respond(job, lambda: job.show([{"role": "user", "content": instruction}]))
            return
        build = task(instruction)
        respond(job, {
            "cut": lambda: cut(job, build, text, "head"),
            "parts": lambda: each_part(job, build, text, doing="working on it"),
            "answers": lambda: each_part(job, build, text, doing="answering for each", headers=True),
            "condense": lambda: condensed(job, build, text, sys.stdout.isatty()),
        }[mode])

    if s["input"] == "text":
        def command(file: InputFile = None, model: Model = None, remote: Remote = False, cut_input: Cut = False,
                    max_tokens: MaxTokens = s["max_tokens"], timeout: Timeout = None):
            run(read_input(file), model, remote, max_tokens, timeout, cut_input)
    elif s["input"] == "argument":
        def command(what: Annotated[str, typer.Argument(help="What to work on.")],
                    model: Model = None, remote: Remote = False,
                    max_tokens: MaxTokens = s["max_tokens"], timeout: Timeout = None):
            if not what.strip():
                fail("the input is empty")
            run(what, model, remote, max_tokens, timeout)
    else:
        def command(model: Model = None, remote: Remote = False,
                    max_tokens: MaxTokens = s["max_tokens"], timeout: Timeout = None):
            run("", model, remote, max_tokens, timeout)
    return command


def add_custom_commands(target: typer.Typer, commands, taken: set) -> None:
    """Register the custom commands; warn about, and skip, any that are not right."""
    if not commands:
        return
    if not isinstance(commands, dict):
        note(f"{config.PATH}: commands: expected one entry per command; custom commands skipped")
        return
    for name, spec in commands.items():
        name = str(name)
        where = f"{config.PATH}: custom command {name!r}"
        if name in taken:
            note(f"{where}: aicmd already has a command with that name; skipped")
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name):
            note(f"{where}: use lowercase letters, digits, - and _ in the name; skipped")
            continue
        try:
            s = custom_spec(spec)
        except CustomError as e:
            note(f"{where}: {e}; skipped")
            continue
        first_line = s["prompt"].strip().splitlines()[0]
        target.command(name=name, help=s["help"] or first_line, rich_help_panel="Custom commands")(custom_command(s))
        taken.add(name)


# taken before the custom commands are added to the app
BUILTIN_COMMANDS = frozenset([c.name or c.callback.__name__.replace("_", "-") for c in app.registered_commands]
                             + [g.name for g in app.registered_groups])

try:
    _custom = config.load().get("commands")
except Exception:  # an unreadable config: the commands that use it will report it
    _custom = None
add_custom_commands(app, _custom, set(BUILTIN_COMMANDS))
