import json
import re

import httpx
import pytest
from typer.testing import CliRunner

from aicmd import cli, config, llm, pager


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


CTX = 3000  # fake model context, in tokens; the fake tokenizer counts 2 characters per token


@pytest.fixture
def small_model(server, monkeypatch):
    """Fake llama-server with a small context. Replies: upper-cased text for translate,
    'sum(<first word>)' for summarize; for ask, its ERROR lines (twice, like a looping model)."""
    def handler(request):
        body = json.loads(request.content)
        server.append(body)
        msgs = body["messages"]
        tokens = sum(len(m["content"]) for m in msgs) // 2
        if tokens > CTX:
            return httpx.Response(400, json={"error": {
                "code": 400, "message": f"request ({tokens} tokens) exceeds the available context size",
                "type": "exceed_context_size_error", "n_prompt_tokens": tokens, "n_ctx": CTX}})
        system, user = msgs[0]["content"], msgs[-1]["content"]
        if "Translate" in system:
            reply = user.upper()
        elif "Summarize" in system:
            reply = f"sum({user.split()[0]})"
        else:
            errors = [l for l in user.splitlines() if "ERROR" in l]
            reply = "\n".join(errors * 2) or "no errors"
        return httpx.Response(200, text=sse(reply))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, "stream", client.stream)
    return server


LONG = "".join(f"Paragraph {i} " + "word " * 60 + "\n\n" for i in range(100))  # ~32 KB, ~16k tokens


def test_translate_long_text_part_by_part_in_order(small_model):
    result = runner.invoke(cli.app, ["translate", "--to", "x"], input=LONG)
    assert result.exit_code == 0, result.output
    assert "parts" in result.output  # the notice on stderr (CliRunner mixes it in)
    out = result.output[result.output.index("PARAGRAPH 0"):]
    assert out.split() == LONG.upper().split()  # everything, once, in order
    assert len(small_model) > 3


def test_summarize_long_text_summarizes_the_summaries(small_model):
    result = runner.invoke(cli.app, ["summarize"], input=LONG)
    assert result.exit_code == 0, result.output
    final = small_model[-1]["messages"][-1]["content"]
    assert final.startswith("sum(Paragraph)") and final.count("sum(") == len(small_model) - 2
    assert result.output.endswith("sum(sum(Paragraph))\n")


def test_ask_long_log_answers_each_part_with_its_lines(small_model):
    log = "".join(f"10:{i:04d} INFO all good here, nothing to see\n" for i in range(2000))
    log = log.replace("10:0777 INFO all good", "10:0777 ERROR disk full")
    result = runner.invoke(cli.app, ["ask", "errors?"], input=log)
    assert result.exit_code == 0, result.output
    ranges = [tuple(map(int, m)) for m in re.findall(r"── lines (\d+)-(\d+) ──", result.output)]
    assert len(ranges) == len(small_model) - 1 > 2  # one answer per part
    assert ranges[0][0] == 1 and ranges[-1][1] == 2000
    assert all(b[0] == a[1] + 1 for a, b in zip(ranges, ranges[1:]))  # consecutive, no gaps
    assert result.output.count("10:0777 ERROR disk full") == 1  # the model's repeat is dropped
    assert 777 < [r for r in ranges if r[0] <= 778 <= r[1]][0][1]  # under the right header


def test_ask_cut_reads_only_the_end(small_model):
    log = "".join(f"line {i}\n" for i in range(3000))
    result = runner.invoke(cli.app, ["ask", "errors?", "--cut"], input=log)
    assert result.exit_code == 0, result.output
    final = small_model[-1]["messages"][0]["content"]
    assert final.endswith("line 2999\n\n---\n\nerrors?") and "line 0\n" not in final
    assert "only its last" in result.output


def test_split_prefers_paragraphs_and_keeps_everything():
    text = "aaa bbb.\n\nccc ddd eee.\nfff\n\nggg"
    parts = pager.split(text, 14)
    assert "".join(parts) == text
    assert all(len(p) <= 14 for p in parts) and parts[0] == "aaa bbb.\n\n"


def test_empty_input_is_an_error(server):
    result = runner.invoke(cli.app, ["summarize"], input="  \n")
    assert result.exit_code == 1
    assert not server


def test_without_loops_drops_repeats_and_stops():
    reply = ["1. disk full\n2. disk", " full\n- net down\n", "3. disk full\n4. disk full\n5. disk full\nlast\n"]
    assert "".join(cli.without_loops(iter(reply))) == "1. disk full\n- net down\n"
    assert "".join(cli.without_loops(iter(["a\n\nb\n\nc"]))) == "a\n\nb\n\nc"  # blank lines kept
    looping = ["1. x\n\n2. y\n\n", "3. x\n\n4. x\n\n\n\n5. y\n\n6. z\n"]
    assert "".join(cli.without_loops(iter(looping))) == "1. x\n\n2. y\n"  # blank lines don't reset


def test_explain_takes_text_file_or_stdin(server, tmp_path):
    runner.invoke(cli.app, ["explain", "tar -xzvf a.tgz"])
    script = tmp_path / "s.sh"
    script.write_text("rm -rf /tmp/x")
    runner.invoke(cli.app, ["explain", str(script), "--lang", "Italian"])
    runner.invoke(cli.app, ["explain"], input="Errno 28")
    assert [r["messages"][-1]["content"] for r in server] == ["tar -xzvf a.tgz", "rm -rf /tmp/x", "Errno 28"]
    assert "Italian" in server[1]["messages"][0]["content"]
