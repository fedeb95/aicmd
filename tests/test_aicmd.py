import json

import httpx
import pytest
from typer.testing import CliRunner

from aicmd import cli, config, llm


def sse(*texts):
    events = [{"choices": [{"delta": {"role": "assistant", "content": None}}]}]
    events += [{"choices": [{"delta": {"content": t}}]} for t in texts]
    return "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"


def test_parse_sse_keeps_every_chunk():
    # Several events arriving in one network read must not be lost (the old cut-off bug).
    assert "".join(llm.parse_sse(sse("Analy", "tic", " philosophy").splitlines())) == "Analytic philosophy"


def test_parse_sse_raises_server_errors():
    with pytest.raises(llm.LLMError):
        list(llm.parse_sse(['data: {"error": {"message": "boom"}}']))


@pytest.fixture
def server(monkeypatch, tmp_path):
    """Fake OpenAI-compatible server recording the requests it receives."""
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, text=sse("Hello", " world"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, "stream", client.stream)
    monkeypatch.setattr(config, "PATH", tmp_path / "missing.yaml")
    return requests


runner = CliRunner()


def test_summarize_streams_reply_and_uses_default_model(server):
    result = runner.invoke(cli.app, ["summarize"], input="Some long text.")
    assert result.exit_code == 0, result.output
    assert result.output == "Hello world\n"
    assert server[0]["model"] == "fast"
    assert server[0]["messages"][-1]["content"] == "Some long text."


def test_translate_puts_language_in_instruction(server):
    runner.invoke(cli.app, ["translate", "--to", "Italian", "-m", "smart"], input="Good morning")
    assert "Italian" in server[0]["messages"][0]["content"]
    assert server[0]["model"] == "smart"


def test_describe_sends_image_to_vision_model(server, tmp_path):
    img = tmp_path / "x.png"
    img.write_bytes(b"\x89PNG fake")
    runner.invoke(cli.app, ["describe", str(img)])
    part = server[0]["messages"][0]["content"][1]
    assert server[0]["model"] == "vision"
    assert part["image_url"]["url"].startswith("data:image/png;base64,")


def test_ask_adds_piped_context(server):
    runner.invoke(cli.app, ["ask", "why?"], input="log line")
    assert server[0]["messages"][0]["content"] == "log line\n\n---\n\nwhy?"


def test_remote_without_key_fails_cleanly(server):
    result = runner.invoke(cli.app, ["summarize", "--remote"], input="x")
    assert result.exit_code == 2
    assert not server


def test_empty_reply_is_an_error(server, monkeypatch):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=sse())))
    monkeypatch.setattr(httpx, "stream", client.stream)
    result = runner.invoke(cli.app, ["summarize"], input="x")
    assert result.exit_code == 1
    assert "no text" in result.output


def test_remote_disables_reasoning(server, monkeypatch):
    monkeypatch.setenv("AICMD_OPENROUTER_KEY", "k")
    runner.invoke(cli.app, ["summarize", "--remote"], input="x")
    assert server[0]["reasoning"] == {"enabled": False}
    assert server[0]["model"] == "openrouter/free"
