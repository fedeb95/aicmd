"""aicmd: small Unix-style AI commands. Each command is a prompt; text comes from a file or stdin."""
import sys
from pathlib import Path
from typing import Optional

import httpx
import typer
from typing_extensions import Annotated

from . import config, llm

app = typer.Typer(help="AI-powered Unix-style commands.", no_args_is_help=True, add_completion=False)

# Options shared by every command
Model = Annotated[Optional[str], typer.Option("--model", "-m", help="Model name (local: fast, smart, vision).")]
Remote = Annotated[bool, typer.Option("--remote", "-r", help="Use the remote backend (OpenRouter) instead of the local server.")]
MaxTokens = Annotated[int, typer.Option(help="Maximum length of the answer, in tokens.")]
Timeout = Annotated[Optional[int], typer.Option(help="Seconds to wait for the answer.")]
InputFile = Annotated[Optional[Path], typer.Argument(help="File to read; stdin if omitted.", exists=True, dir_okay=False)]


def read_input(file: Optional[Path]) -> str:
    if file is not None:
        return file.read_text(encoding="utf-8", errors="replace")
    if sys.stdin.isatty():
        raise typer.BadParameter("give a file or pipe text on stdin")
    return sys.stdin.read()


def run(messages: list, *, model: Optional[str], remote: bool, max_tokens: int,
        timeout: Optional[int], temperature: float = 0.2, vision: bool = False) -> None:
    """Send *messages* to the chosen backend and stream the reply to stdout."""
    cfg = config.load()
    if remote:
        if not cfg["openrouter_key"]:
            typer.echo("aicmd: --remote needs openrouter_key in ~/.aicmd.yaml", err=True)
            raise typer.Exit(2)
        url, key, default_model = cfg["remote_url"], cfg["openrouter_key"], cfg["remote_model"]
        # openrouter/free may route to a reasoning model, whose hidden reasoning would use up
        # max_tokens before any answer appears; these short tasks don't need it.
        extra = {"reasoning": {"enabled": False}}
    else:
        url, key, extra = cfg["url"], None, None
        default_model = cfg["vision_model"] if vision else cfg["model"]
    started = False
    try:
        for chunk in llm.stream(messages, url=url, model=model or default_model, api_key=key,
                                max_tokens=max_tokens, temperature=temperature,
                                timeout=timeout or cfg["timeout"], extra=extra):
            if not started:  # some models open with a stray space or newline
                chunk = chunk.lstrip()
                started = bool(chunk)
            sys.stdout.write(chunk)
            sys.stdout.flush()
        if not started:
            raise llm.LLMError("the model returned no text (if it reasons before answering, "
                               "raise --max-tokens)")
        sys.stdout.write("\n")
    except llm.LLMError as e:
        typer.echo(("\n" if started else "") + f"aicmd: {e}", err=True)
        raise typer.Exit(1)
    except KeyboardInterrupt:
        raise typer.Exit(130)


def task(instruction: str, text: str) -> list:
    # Instruction alone in the system prompt, text alone in the user message: the layout
    # the 0.5B model followed on every task. Putting the instruction next to the text,
    # or adding an "output only the result" rule, made it echo the input instead.
    return [{"role": "system", "content": instruction}, {"role": "user", "content": text}]


@app.command()
def summarize(file: InputFile = None, model: Model = None, remote: Remote = False,
              max_tokens: MaxTokens = 200, timeout: Timeout = None):
    """Summarize text."""
    run(task("Summarize the following text in at most three sentences, in the same language as the text. "
             "Keep key facts and names.", read_input(file)),
        model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.1)


@app.command()
def rewrite(style: Annotated[str, typer.Argument(help="How to rewrite, e.g. 'formal', 'shorter', 'as a bullet list'.")],
            file: InputFile = None, model: Model = None, remote: Remote = False,
            max_tokens: MaxTokens = 512, timeout: Timeout = None):
    """Rewrite text following a style or instruction."""
    run(task(f"Rewrite the following text as: {style}.", read_input(file)),
        model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.3)


@app.command()
def translate(to: Annotated[str, typer.Option("--to", "-t", help="Target language, e.g. English, it, es.")],
              file: InputFile = None, model: Model = None, remote: Remote = False,
              max_tokens: MaxTokens = 1024, timeout: Timeout = None):
    """Translate text."""
    run(task(f"Translate the following text into {to}, keeping its formatting.", read_input(file)),
        model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.1)


@app.command()
def describe(image: Annotated[Path, typer.Argument(help="Image file (jpg, png, webp...).", exists=True, dir_okay=False)],
             prompt: Annotated[str, typer.Option("--prompt", "-p", help="What to ask about the image.")] = "Describe this image in one or two sentences.",
             model: Model = None, remote: Remote = False, max_tokens: MaxTokens = 120, timeout: Timeout = None):
    """Describe an image (or ask something about it)."""
    messages = [{"role": "user", "content": [{"type": "text", "text": prompt}, llm.image_part(image)]}]
    run(messages, model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.1, vision=True)


@app.command()
def ask(question: Annotated[str, typer.Argument(help="Your question. Piped stdin is added as context.")],
        model: Model = None, remote: Remote = False, max_tokens: MaxTokens = 512, timeout: Timeout = None):
    """Ask a question, optionally about piped text:  cat error.log | aicmd ask "what went wrong?" """
    content = question
    if not sys.stdin.isatty():
        context = sys.stdin.read().strip()
        if context:
            content = f"{context}\n\n---\n\n{question}"
    run([{"role": "user", "content": content}],
        model=model, remote=remote, max_tokens=max_tokens, timeout=timeout)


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
    run(task("You are a chef. Propose exactly one recipe that uses only these ingredients "
             f"(plus water, salt, pepper and oil). Answer {language}, concisely: title, quantities, steps.", request),
        model=model, remote=remote, max_tokens=max_tokens, timeout=timeout, temperature=0.5)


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
