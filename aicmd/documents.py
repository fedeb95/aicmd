"""Plain text out of the files people actually have: PDF, Word, LibreOffice, web pages, EPUB books.

Standard library only, except PDF, which needs the pdftotext program (poppler-utils).
"""
import html.parser
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree


class DocumentError(Exception):
    pass


def read(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return pdf(path)
    if suffix in (".docx", ".docm"):
        return office(path, "word/document.xml", "p", "t")
    if suffix in (".odt", ".ott", ".odp", ".ods"):
        return office(path, "content.xml", ("p", "h"), None)
    if suffix == ".epub":
        from . import epub
        try:
            return epub.text(path)
        except epub.EpubError as e:
            raise DocumentError(str(e))
    if suffix in (".html", ".htm", ".xhtml"):
        return web(path.read_text(encoding="utf-8", errors="replace"))
    data = path.read_bytes()
    if b"\0" in data[:4096]:
        raise DocumentError(f"{path.name} is not a text file (supported: text, PDF, DOCX, ODT, HTML, EPUB)")
    return data.decode("utf-8", errors="replace")


def pdf(path: Path) -> str:
    if not shutil.which("pdftotext"):
        raise DocumentError("reading PDF files needs pdftotext: install poppler-utils (or poppler)")
    done = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True, text=True)
    if done.returncode:
        raise DocumentError(f"pdftotext could not read {path.name}: {done.stderr.strip()}")
    if not done.stdout.strip():
        raise DocumentError(f"{path.name} has no text layer (a scanned PDF?)")
    return re.sub(r"\n{3,}", "\n\n", done.stdout.replace("\f", "\n\n"))


def office(path: Path, member: str, paragraph, text_tag) -> str:
    """Paragraphs of a zipped XML document (DOCX: w:p/w:t; ODF: text:p, text:h)."""
    try:
        with zipfile.ZipFile(path) as z:
            root = ElementTree.fromstring(z.read(member))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as e:
        raise DocumentError(f"cannot read {path.name}: {e}")
    tags = (paragraph,) if isinstance(paragraph, str) else paragraph
    local = lambda el: el.tag.rsplit("}", 1)[-1]
    out = []
    for el in root.iter():
        if local(el) not in tags:
            continue
        if text_tag:  # DOCX: text lives in w:t; w:tab and w:br are separators
            line = "".join(t.text or "" if local(t) == text_tag else "\t" if local(t) == "tab"
                           else "\n" if local(t) == "br" else "" for t in el.iter())
        else:
            line = "".join(el.itertext())
        out.append(line)
    return "\n\n".join(line for line in out if line.strip())


class _Text(html.parser.HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "pre"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def web(page: str) -> str:
    parser = _Text()
    parser.feed(page)
    text = re.sub(r"[ \t]+", " ", "".join(parser.parts))
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()
