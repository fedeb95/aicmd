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


@pytest.fixture(autouse=True)
def english_system(monkeypatch):
    """The window and menu follow the system's language: tests start from English."""
    for var in ("LC_ALL", "LC_MESSAGES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANG", "en_US.UTF-8")


@pytest.fixture(autouse=True)
def private_speed_file(tmp_path, monkeypatch):
    """Tests must not write their fake speeds and contexts into the user's cache."""
    from aicmd import speed
    monkeypatch.setattr(speed, "PATH", tmp_path / "speed.json")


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
    assert server[0]["messages"][-1]["content"] == "log line\n\n---\n\nwhy?"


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
    out = result.stdout  # stderr has the notices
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
    final = small_model[-1]["messages"][-1]["content"]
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


def test_language_is_detected_and_named_in_the_prompt(server):
    from aicmd import language
    assert language.detect("Domani mattina andiamo al mercato a comprare pane e frutta.") == "it"
    assert language.detect("uova, pomodori, basilico, pasta") == "it"
    assert language.detect("The library opens at nine and closes at six.") == "en"
    assert language.detect("tar -xzvf backup.tgz -C /srv") is None  # unsure: prompt stays generic
    runner.invoke(cli.app, ["summarize"], input="Il gatto dorme sul divano e non vuole mangiare.")
    runner.invoke(cli.app, ["ask", "cosa non va nel log?"], input="error 42")
    assert "in Italian" in server[0]["messages"][0]["content"]
    assert server[1]["messages"][0] == {"role": "system", "content": "Answer in Italian."}


def test_proofread_shows_word_changes(server, monkeypatch):
    models = []
    monkeypatch.setattr(cli.llm, "stream", lambda messages, **kw: models.append(kw["model"])
                        or iter(["Ieri sono andato al mercato."]))
    shown = runner.invoke(cli.app, ["proofread", "--diff"], input="Ieri sono andato al mercatto.\n")
    assert models == ["smart"]  # the fast model also changes words that were right
    assert shown.exit_code == 0, shown.output
    assert "[-mercatto-]{+mercato+}" in shown.output and "1 correction" in shown.output
    text = runner.invoke(cli.app, ["proofread"], input="Ieri sono andato al mercatto.\n")
    assert text.output.startswith("Ieri sono andato al mercato.") and "mercatto" not in text.output


def test_documents_are_read_as_text(tmp_path):
    import zipfile
    from aicmd import documents
    docx = tmp_path / "a.docx"
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr("word/document.xml",
                   '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                   '<w:p><w:r><w:t>Hello </w:t></w:r><w:r><w:t>world</w:t></w:r></w:p>'
                   '<w:p><w:r><w:t>Second</w:t><w:tab/><w:t>line</w:t></w:r></w:p></w:body></w:document>')
    assert documents.read(docx) == "Hello world\n\nSecond\tline"
    odt = tmp_path / "a.odt"
    with zipfile.ZipFile(odt, "w") as z:
        z.writestr("content.xml",
                   '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
                   'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body><office:text>'
                   '<text:h>Title</text:h><text:p>Some <text:span>styled</text:span> text</text:p>'
                   '</office:text></office:body></office:document-content>')
    assert documents.read(odt) == "Title\n\nSome styled text"
    page = tmp_path / "a.html"
    page.write_text("<html><head><style>p{}</style><script>x()</script></head>"
                    "<body><h1>Title</h1><p>One   two</p><p>Three</p></body></html>")
    assert documents.read(page) == "Title\n\nOne two\n\nThree"
    binary = tmp_path / "a.bin"
    binary.write_bytes(b"\0\1\2")
    with pytest.raises(documents.DocumentError):
        documents.read(binary)


def test_window_command_lines(tmp_path):
    from aicmd import gui
    doc = tmp_path / "a.txt"
    doc.write_text("some text")
    argv, stdin = gui.command("translate", doc, "Italian")
    assert argv[-4:] == ["translate", "--to", "Italian", str(doc)] and stdin is None
    argv, stdin = gui.command("ask", doc, "who?")
    assert argv[-2:] == ["ask", "who?"] and stdin == "some text"
    assert gui.command("proofread", doc, None)[0][-2:] == ["--diff", str(doc)]
    assert gui.corrected("I [-has-]{+have+} a{+n+} apple") == "I have an apple"


def test_desktop_install_and_remove_only_touch_our_files(tmp_path, monkeypatch):
    from aicmd import desktop
    nautilus = tmp_path / "nautilus/scripts/AI"
    monkeypatch.setattr(desktop, "SCRIPT_DIRS", {"nautilus": nautilus})
    monkeypatch.setattr(desktop, "DOLPHIN", tmp_path / "kio/aicmd.desktop")
    monkeypatch.setattr(desktop, "CHAT", tmp_path / "apps/aicmd-chat.desktop")
    monkeypatch.setattr(desktop.shutil, "which", lambda program: program == "nautilus")
    written = desktop.install("http://localhost:8080")
    assert (nautilus / "Summarize").stat().st_mode & 0o111
    assert "window summarize" in (nautilus / "Summarize").read_text()
    assert (tmp_path / "apps/aicmd-chat.desktop") in written and not (tmp_path / "kio").exists()
    mine = nautilus / "My own script"
    mine.write_text("#!/bin/sh\necho hi\n")
    removed = desktop.remove()
    assert len(removed) == len(written) and mine.exists() and not (nautilus / "Summarize").exists()


def test_summarize_parts_are_shown_then_the_summary(small_model):
    result = runner.invoke(cli.app, ["summarize", "--parts"], input=LONG)
    assert result.exit_code == 0, result.output
    out = result.stdout
    assert out.startswith("── part 1/") and "── summary ──\nsum(" in out
    assert out.count("── part ") >= 2
    assert "part 2/" in result.stderr  # progress notes
    quiet = runner.invoke(cli.app, ["summarize", "--no-parts"], input=LONG)
    assert "── part" not in quiet.stdout and quiet.stdout.startswith("sum(")


def test_speed_is_learned_and_used_for_estimates(tmp_path, monkeypatch):
    from aicmd import speed
    monkeypatch.setattr(speed, "PATH", tmp_path / "speed.json")
    assert speed.estimate("fast", 1000, 100) is None
    speed.record("fast", {"prompt_per_second": 40, "prompt_n": 500, "predicted_per_second": 10, "predicted_n": 50})
    speed.record("fast", {"prompt_per_second": 99, "prompt_n": 10})  # too short to trust
    assert speed.estimate("fast", 1000, 100) == 1000 / 40 + 100 / 10
    assert speed.duration(35) == "about 35 s" and speed.duration(600) == "about 10 min"


def test_window_status_in_plain_words():
    from aicmd import gui
    words, parts, left = gui.friendly("the input is too long for the model (9,525 tokens, context 4,096): "
                                      "reading it in 7 parts, about 6 min. --remote is much faster")
    assert (words, parts, left) == ("Long file: reading it in 7 parts", (0, 7), 360)
    assert gui.friendly("part 3/7, about 55 s left") == ("Part 3 of 7", (2, 7), 55)


def test_answer_in_the_wrong_language_is_asked_again(monkeypatch):
    calls = []
    portuguese = "O texto discute os métodos tradicionais de lidar com o clima no Egito, com a ventilação " \
                 "natural e o resfriamento evaporativo, que são usados nas casas para o conforto térmico."
    english = "The text discusses the traditional ways of dealing with the climate in Egypt."

    def fake(messages, **kw):
        calls.append((messages, kw["temperature"]))
        return iter([portuguese if len(calls) == 1 else english])

    monkeypatch.setattr(cli.llm, "stream", fake)
    result = runner.invoke(cli.app, ["summarize"], input="The houses of Cairo were cooled by the wind. " * 20)
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == english
    assert "Portuguese instead of English" in result.stderr
    assert calls[1][1] == 0.0 and calls[1][0][0]["content"].endswith("Write only in English.")
    assert cli.language.code("italiano") == "it" and cli.language.code("Italian") == "it"


# ── EPUB books and speech ─────────────────────────────────────────────────────
import zipfile

from aicmd import epub, speak as speech

PAGE = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>x</title><style>p {{}}</style></head>
<body>{}</body></html>"""


def make_epub(path, pages, ncx=None, nav=None):
    """pages: {name: body}; reading order = dict order."""
    items = "".join(f'<item id="{n}" href="Text/{n}" media-type="application/xhtml+xml"/>' for n in pages)
    spine = "".join(f'<itemref idref="{n}"/>' for n in pages)
    if ncx:
        items += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    if nav:
        items += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                   '<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>')
        z.writestr("OEBPS/content.opf", f'<package xmlns="http://www.idpf.org/2007/opf"><manifest>{items}</manifest>'
                   f'<spine{" toc=\"ncx\"" if ncx else ""}>{spine}</spine></package>')
        for name, body in pages.items():
            z.writestr(f"OEBPS/Text/{name}", PAGE.format(body))
        if ncx:
            points = "".join(f'<navPoint><navLabel><text>{t}</text></navLabel><content src="Text/{src}"/>{sub}</navPoint>'
                             for t, src, sub in ncx)
            z.writestr("OEBPS/toc.ncx", f'<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>{points}</navMap></ncx>')
        if nav:
            z.writestr("OEBPS/nav.xhtml", PAGE.format(nav))
    return path


def test_epub_chapters_follow_the_ncx_and_leave_out_footnotes(tmp_path):
    book = make_epub(tmp_path / "b.epub", {
        "cover.xhtml": "<p>Il Libro</p>",
        "c1.xhtml": '<h2><small>Capitolo primo</small><br/> Preliminari</h2>'
                    '<p>Testo con una <nobr>nota<a href="#n1" id="r1"><sup> 1 </sup></a></nobr> e un '
                    '<a href="c2.xhtml#x">collegamento</a>.</p><h4>Note</h4>'
                    '<p class="x"> <a href="#r1" id="n1"><sup>1</sup></a><span>Il testo della nota.</span></p>',
        "c1b.xhtml": "<p>Seguito del primo capitolo.</p>",
        "c2.xhtml": '<h2>Due</h2><p>Secondo<a epub:type="noteref" href="#f">[2]</a>.</p>'
                    '<aside epub:type="footnote" id="f">Nota due.</aside>',
    }, ncx=[("Copertina", "cover.xhtml", ""), ("Parte", "c1.xhtml",
            '<navPoint><navLabel><text>Uno</text></navLabel><content src="Text/c1.xhtml#top"/></navPoint>'),
            ("Due", "c2.xhtml", "")])
    found = epub.chapters(book)
    assert [(c.title, c.depth) for c in found] == [("Copertina", 0), ("Parte", 0), ("Due", 0)]
    one = found[1].text
    assert one.startswith("Capitolo primo\nPreliminari\n\nTesto con una nota e un collegamento.")
    assert "Il testo della nota" not in one and "Note" not in one and "1" not in one
    assert one.endswith("Seguito del primo capitolo.")  # a page with no entry belongs to the chapter before
    assert found[2].text == "Due\n\nSecondo."


def test_epub_nav_page_and_no_toc(tmp_path):
    nav = ('<nav epub:type="toc"><ol><li><a href="Text/a.xhtml">Alfa</a><ol>'
           '<li><a href="Text/b.xhtml">Beta</a></li></ol></li></ol></nav>')
    found = epub.chapters(make_epub(tmp_path / "n.epub", {"a.xhtml": "<p>A</p>", "b.xhtml": "<p>B</p>"}, nav=nav))
    assert [(c.title, c.depth, c.text) for c in found] == [("Alfa", 0, "A"), ("Beta", 1, "B")]
    bare = epub.chapters(make_epub(tmp_path / "x.epub", {"a.xhtml": "<h1>Primo</h1><p>A</p>", "b.xhtml": "<p>B</p>"}))
    assert [c.title for c in bare] == ["Primo", "B"]


def test_epub_pick():
    assert epub.pick("3", 5) == [3]
    assert epub.pick("4-5, 1,4", 5) == [4, 5, 1]
    assert epub.pick("3-", 5) == [3, 4, 5]
    for bad in ("0", "6", "2-1", "a"):
        with pytest.raises(ValueError):
            epub.pick(bad, 5)


def test_documents_read_epub_and_cli(tmp_path):
    book = make_epub(tmp_path / "b.epub", {"a.xhtml": "<p>Primo.</p>", "b.xhtml": "<p>Secondo.</p>"},
                     ncx=[("Uno", "a.xhtml", ""), ("Due", "b.xhtml", "")])
    from aicmd import documents
    assert documents.read(book) == "Primo.\n\nSecondo."
    runner = CliRunner()
    listed = runner.invoke(cli.app, ["chapters", str(book)])
    assert listed.exit_code == 0 and "1  Uno" in listed.output and "2  Due" in listed.output
    assert runner.invoke(cli.app, ["text", str(book), "-c", "2"]).output == "Secondo.\n"
    assert runner.invoke(cli.app, ["text", str(book), "-c", "3"]).exit_code == 1


def test_paragraphs_for_speech():
    text = ("Capitolo primo\nPreliminari\n\nUna frase spezzata da un a capo\ncome nei PDF, con una paro-\n"
            "la divisa.\n\n  \n\n— 12 —\n\nTitolo")
    assert speech.paragraphs(text) == [
        "Capitolo primo. Preliminari.",
        "Una frase spezzata da un a capo come nei PDF, con una parola divisa.",
        "— 12 —", "Titolo."]


class FakeVoice:
    rate = 1000

    def speak(self, paras, picked):
        for i in picked:
            yield speech.Audio(i, bytes(2 * 500))  # half a second each


def test_speak_plays_through_a_player_and_saves_wav(tmp_path, monkeypatch):
    played = tmp_path / "played.raw"
    monkeypatch.setattr(speech, "player", lambda rate: ["sh", "-c", f"cat > {played}"])
    assert speech.run(["a", "b", "c"], FakeVoice(), None, picked=[1, 2]) == 1.0
    assert played.stat().st_size == 2000
    out = tmp_path / "out.wav"
    assert speech.run(["a", "b"], FakeVoice(), out) == 1.0
    import wave
    with wave.open(str(out)) as w:
        assert (w.getframerate(), w.getnframes()) == (1000, 1000)


def test_find_voice(tmp_path, monkeypatch):
    monkeypatch.setattr(speech, "VOICES_DIR", tmp_path)
    (tmp_path / "it_IT-ugo-medium.onnx").write_bytes(b"")
    (tmp_path / "it_IT-ugo-medium.onnx.json").write_text('{"language": {"code": "it_IT"}}')
    assert speech.find_voice("ugo") == tmp_path / "it_IT-ugo-medium.onnx"
    assert speech.voice_language(speech.find_voice("it_IT-ugo-medium")) == "it"
    with pytest.raises(speech.SpeakError):
        speech.find_voice("serena")


def test_text_numbered_and_paragraphs(tmp_path):
    f = tmp_path / "t.txt"
    f.write_text("Primo.\n\nSecondo.\n\nTerzo.\n\nQuarto.\n\nQuinto.\n\nSesto.\n\nSettimo.\n\nOttavo.\n\nNono.\n\nDecimo.")
    runner = CliRunner()
    out = runner.invoke(cli.app, ["text", str(f), "-n"]).output
    assert out.startswith("[ 1] Primo.\n\n[ 2] Secondo.") and out.endswith("[10] Decimo.\n")
    assert runner.invoke(cli.app, ["text", str(f), "-p", "9-"]).output == "Nono.\n\nDecimo.\n"
    assert runner.invoke(cli.app, ["text", str(f), "-n", "-p", "2"]).output == "[ 2] Secondo.\n"
    bad = runner.invoke(cli.app, ["text", str(f), "-p", "11"])
    assert bad.exit_code == 1 and "paragraphs 1 to 10" in bad.output


def test_speak_picks_paragraphs(tmp_path, monkeypatch):
    f = tmp_path / "t.txt"
    f.write_text("Uno.\n\nDue.\n\nTre.")
    seen = {}
    monkeypatch.setattr(speech, "find_voice", lambda name: tmp_path / "v.onnx")
    monkeypatch.setattr(speech, "Voice", lambda path, speed: "voice")
    monkeypatch.setattr(speech, "run", lambda paras, voice, out, title, picked: seen.update(paras=paras, picked=picked) or 0.0)
    assert CliRunner().invoke(cli.app, ["speak", str(f), "-p", "2-"]).exit_code == 0
    assert seen == {"paras": ["Uno.", "Due.", "Tre."], "picked": [1, 2]}


# ── custom commands ──────────────────────────────────────────────────────────
import typer  # noqa: E402

RECIPE = {"help": "Propose one recipe from the given ingredients",
          "prompt": "You are a chef. Propose exactly one recipe that uses only these ingredients.",
          "input": "argument", "temperature": 0.5, "max_tokens": 600}


def custom_app(commands, taken=("summarize",)):
    app = typer.Typer()
    app.callback()(lambda: None)  # a group even with one command: commands are called by name
    cli.add_custom_commands(app, commands, set(taken))
    return app


def test_custom_command_from_an_argument(server):
    result = runner.invoke(custom_app({"recipe": RECIPE}), ["recipe", "uova, pomodori, pasta"])
    assert result.exit_code == 0, result.output
    assert result.output == "Hello world\n"
    system, user = server[0]["messages"]
    assert system["content"] == RECIPE["prompt"] + " Answer in Italian."
    assert user["content"] == "uova, pomodori, pasta"
    assert server[0]["temperature"] == 0.5 and server[0]["max_tokens"] == 600


def test_custom_command_reads_text_with_its_model_and_language(server, tmp_path):
    app = custom_app({"to-en": {"prompt": "Translate into English.", "lang": "English", "model": "smart"},
                      "plain": {"prompt": "Fix it.", "lang": "none"}})
    runner.invoke(app, ["to-en"], input="Il gatto dorme sul divano e non vuole mangiare.")
    note = tmp_path / "note.txt"
    note.write_text("Il gatto dorme sul divano e non vuole mangiare.")
    runner.invoke(app, ["to-en", "-m", "fast", str(note)])
    runner.invoke(app, ["plain"], input="Il gatto dorme sul divano e non vuole mangiare.")
    assert server[0]["messages"][0]["content"] == "Translate into English. Answer in English."
    assert [r["model"] for r in server] == ["smart", "fast", "fast"]
    assert server[1]["messages"][-1]["content"].startswith("Il gatto")
    assert server[2]["messages"][0]["content"] == "Fix it."


def test_custom_command_without_input(server):
    runner.invoke(custom_app({"quote": {"prompt": "Tell me a short quote.", "input": "none"}}), ["quote"])
    assert server[0]["messages"] == [{"role": "user", "content": "Tell me a short quote."}]


def test_custom_command_reads_long_input_as_set(small_model):
    app = custom_app({"errors": {"prompt": "List the errors.", "long_input": "answers"},
                      "gist": {"prompt": "Summarize.", "long_input": "condense"}})
    log = "".join(f"line {i} " + ("ERROR disk full" if i == 150 else "ok " * 20) + "\n" for i in range(300))
    result = runner.invoke(app, ["errors"], input=log)
    assert result.exit_code == 0, result.output
    assert "── lines" in result.output and result.output.count("ERROR disk full") == 1
    result = runner.invoke(app, ["gist"], input=LONG)
    assert result.exit_code == 0, result.output
    assert result.output.strip().splitlines()[-1] == "sum(sum(Paragraph))"  # a summary of the summaries
    small_model.clear()
    result = runner.invoke(app, ["gist", "--cut"], input=LONG)
    assert result.exit_code == 0, result.output
    read = small_model[-1]["messages"][-1]["content"]
    assert len(read) < len(LONG) and LONG.startswith(read)  # only the start that fits


def test_wrong_custom_commands_are_skipped_with_a_warning(capsys):
    app = custom_app({"summarize": {"prompt": "x"}, "nope": {"prompt": "x", "colour": "red"},
                      "empty": {"input": "none"}, "Bad Name": {"prompt": "x"},
                      "hot": {"prompt": "x", "temperature": 9}, "ok": {"prompt": "Fine."}})
    err = capsys.readouterr().err
    for words in ("'summarize': aicmd already has", "'nope': unknown setting colour", "'empty': needs a prompt",
                  "'Bad Name': use lowercase", "'hot': temperature must be"):
        assert words in err
    shown = runner.invoke(app, ["--help"]).output
    assert "ok" in shown and "nope" not in shown and "Custom commands" in shown


def test_builtin_names_include_every_command():
    assert {"summarize", "proofread", "explain", "speak", "window"} <= cli.BUILTIN_COMMANDS
    assert "recipe" not in cli.BUILTIN_COMMANDS  # even when the user's config defines it


def test_player_prefers_paplay_when_a_pulse_server_answers(monkeypatch):
    from aicmd import speak as speech
    have = {"paplay", "pw-play", "aplay", "pactl"}
    monkeypatch.setattr(speech.shutil, "which", lambda cmd: cmd if cmd in have else None)
    answers = [0]
    monkeypatch.setattr(speech.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": answers[0]})())
    assert speech.player(22050)[0] == "paplay"
    answers[0] = 1  # no pulse server: PipeWire's own player, told that the sound is raw
    assert speech.player(22050)[:2] == ["pw-play", "--raw"]
    have -= {"pw-play"}
    assert speech.player(22050)[0] == "aplay"
    have.clear()
    with pytest.raises(speech.SpeakError):
        speech.player(22050)



# ── languages: English by default, Italian too ───────────────────────────────
def test_window_and_menu_speak_italian_on_an_italian_system(tmp_path, monkeypatch):
    from aicmd import desktop, gui, ui
    assert ui.lang() == "en" and gui.user_language() == "English"
    assert gui.friendly("part 3/7, about 55 s left")[0] == "Part 3 of 7"
    monkeypatch.setenv("LANG", "it_IT.UTF-8")
    assert ui.lang() == "it" and gui.user_language() == "italiano"
    assert gui.default_answer("rewrite") == "formale"
    assert gui.friendly("part 3/7, about 55 s left") == ("Parte 3 di 7", (2, 7), 55)
    assert gui.friendly("the input is too long for the model (9,525 tokens, context 4,096): "
                        "translating it in 7 parts, about 6 min.")[0] == "File lungo: traduzione in 7 parti"
    assert gui.friendly("3 corrections")[0] == "3 correzioni"
    assert gui.friendly("the input is too long for the model: reading only its first 40%")[0] == \
        "Leggo solo il primo 40%"
    monkeypatch.setenv("LC_ALL", "C")  # C is no language: LANG decides
    assert ui.lang() == "it"
    monkeypatch.setenv("LC_MESSAGES", "de_DE.UTF-8")  # anything else is English
    monkeypatch.delenv("LC_ALL")
    assert ui.lang() == "en"
    for key in ui.WORDS["en"]:  # every text exists in Italian
        assert key in ui.WORDS["it"], key

    monkeypatch.setenv("LC_MESSAGES", "it_IT.UTF-8")
    nautilus = tmp_path / "nautilus/scripts/AI"
    monkeypatch.setattr(desktop, "SCRIPT_DIRS", {"nautilus": nautilus})
    monkeypatch.setattr(desktop, "DOLPHIN", tmp_path / "kio/aicmd.desktop")
    monkeypatch.setattr(desktop, "CHAT", tmp_path / "apps/aicmd-chat.desktop")
    monkeypatch.setattr(desktop.shutil, "which", lambda program: program in ("nautilus", "dolphin"))
    desktop.install("http://localhost:8080")
    assert "window summarize" in (nautilus / "Riassumi").read_text()
    dolphin = (tmp_path / "kio/aicmd.desktop").read_text()
    assert "Name=Summarize\nName[it]=Riassumi\n" in dolphin
    assert "Name[it]=Chat IA" in (tmp_path / "apps/aicmd-chat.desktop").read_text()


def test_translate_names_the_language_in_english(server):
    runner.invoke(cli.app, ["translate", "--to", "inglese"], input="Buongiorno a tutti")
    runner.invoke(cli.app, ["translate", "--to", "Klingon"], input="Good morning")
    assert "into English," in server[0]["messages"][0]["content"]
    assert "into Klingon," in server[1]["messages"][0]["content"]


def test_speak_picks_the_voice_for_the_texts_language(tmp_path, monkeypatch):
    from aicmd import speak as speech
    monkeypatch.setattr(speech, "VOICES_DIR", tmp_path)
    for name, code in (("en_US-lessac-medium", "en_US"), ("it_IT-ugo-medium", "it_IT"), ("es_ES-davefx-medium", "es_ES")):
        (tmp_path / f"{name}.onnx").write_bytes(b"")
        (tmp_path / f"{name}.onnx.json").write_text(json.dumps({"language": {"code": code}}))
    voices = {"en": "en_US-lessac-medium", "it": "it_IT-ugo-medium"}
    assert speech.voice_for("it", voices) == "it_IT-ugo-medium"
    assert speech.voice_for("es", voices) == "es_ES-davefx-medium"  # installed, though not configured
    assert speech.voice_for("fr", voices) == speech.voice_for(None, voices) == "en_US-lessac-medium"
    with pytest.raises(speech.SpeakError, match="aicmd voices add en_GB-alan-medium"):
        speech.find_voice("en_GB-alan-medium")


def test_voice_names_and_where_they_download_from():
    from aicmd import speak as speech
    assert speech.voice_url("en_US-lessac-medium") == \
        "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/lessac/medium/en_US-lessac-medium"
    assert speech.voice_url("en_GB-northern_english_male-medium").endswith(
        "/en/en_GB/northern_english_male/medium/en_GB-northern_english_male-medium")
    assert speech.voice_url("it_IT-riccardo-x_low").endswith("/it/it_IT/riccardo/x_low/it_IT-riccardo-x_low")
    assert "Einrich99" in speech.voice_url("it_IT-ugo-medium")
    assert speech.voice_url("lessac") is None and speech.voice_url("../../etc-passwd-medium") is None


def test_voices_add_downloads_once_and_reports_missing_voices(tmp_path, monkeypatch):
    from aicmd import speak as speech
    monkeypatch.setattr(speech, "VOICES_DIR", tmp_path / "voices")
    monkeypatch.setattr(config, "PATH", tmp_path / "missing.yaml")
    fetched = []

    def handler(request):
        fetched.append(request.url.path)
        if "nobody" in request.url.path:
            return httpx.Response(404)
        if request.url.path.endswith(".json"):
            return httpx.Response(200, json={"language": {"code": "en_US"}})
        return httpx.Response(200, content=b"model")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, "stream", lambda method, url, **kw: client.stream(method, url))

    listed = runner.invoke(cli.app, ["voices"]).output
    assert "en_US-lessac-medium" in listed and "not installed: aicmd voices add en_US-lessac-medium" in listed
    result = runner.invoke(cli.app, ["voices", "add", "en_US-lessac-medium"])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "voices/en_US-lessac-medium.onnx").read_bytes() == b"model"
    assert not list((tmp_path / "voices").glob("*.part"))
    assert "added en_US-lessac-medium (English)" in result.output
    runner.invoke(cli.app, ["voices", "add", "en_US-lessac-medium"])
    assert len(fetched) == 2  # already there: not downloaded again
    assert "en_US-lessac-medium          English    reads English text" in runner.invoke(cli.app, ["voices"]).output
    result = runner.invoke(cli.app, ["voices", "add", "en_US-nobody-medium"])
    assert result.exit_code == 1 and "there is no voice" in result.output
    assert not list((tmp_path / "voices").glob("*nobody*"))


def test_config_voices_keep_the_defaults(tmp_path, monkeypatch):
    path = tmp_path / "aicmd.yaml"
    path.write_text("voices:\n  it: it_IT-paola-medium\n")
    monkeypatch.setattr(config, "PATH", path)
    monkeypatch.setenv("AICMD_VOICES", "ignored")
    assert config.load()["voices"] == {"en": "en_US-lessac-medium", "it": "it_IT-paola-medium"}
