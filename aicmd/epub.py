"""Chapters of an EPUB book as plain text. Standard library only.

The chapters are the entries of the book's table of contents (EPUB 3 nav page, or the
EPUB 2 NCX file), in reading order; a chapter runs from its page up to the next entry's
page. Pages that no entry points to belong to the chapter before them. Without a usable
table of contents, every page of the reading order is a chapter.

Footnotes are left out: the numbers that point to them, and the notes themselves, which
would interrupt the text when it is read aloud.
"""
import html.parser
import posixpath
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree


class EpubError(Exception):
    pass


@dataclass
class Chapter:
    title: str
    depth: int   # 0 for top-level entries of the table of contents
    text: str

    @property
    def words(self) -> int:
        return len(self.text.split())


def chapters(path: Path) -> list:
    try:
        with zipfile.ZipFile(path) as z:
            return _Book(z).chapters()
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError, UnicodeDecodeError) as e:
        raise EpubError(f"cannot read {path.name} as an EPUB book: {e}")


def text(path: Path) -> str:
    return "\n\n".join(c.text for c in chapters(path) if c.text)


def pick(spec: str, count: int, what: str = "chapter") -> list:
    """Numbers (from 1) for '3', '3-5', '3-' (to the end), '1,4,7-9', in the order given."""
    picked = []
    for item in spec.replace(" ", "").split(","):
        m = re.fullmatch(r"(\d+)(?:(-)(\d*))?", item)
        if not m:
            raise ValueError(f"not a {what} number or range: {item!r} (use e.g. 3, 3-5, 3- or 1,4)")
        first = int(m[1])
        last = int(m[3]) if m[3] else count if m[2] else first
        if not 1 <= first <= last <= count:
            raise ValueError(f"{what} {item} does not exist: there are {what}s 1 to {count}")
        picked += [n for n in range(first, last + 1) if n not in picked]
    return picked


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _Book:
    def __init__(self, z: zipfile.ZipFile):
        self.z = z
        container = ElementTree.fromstring(z.read("META-INF/container.xml"))
        rootfile = next((el.get("full-path") for el in container.iter() if local(el.tag) == "rootfile"), None)
        if not rootfile:
            raise EpubError("no package file in META-INF/container.xml")
        self.base = posixpath.dirname(rootfile)
        opf = ElementTree.fromstring(z.read(rootfile))
        self.manifest, self.spine, self.ncx, self.nav = {}, [], None, None
        for el in opf.iter():
            tag = local(el.tag)
            if tag == "item":
                href = self.resolve(self.base, el.get("href", ""))
                self.manifest[el.get("id")] = href
                if "nav" in (el.get("properties") or "").split():
                    self.nav = href
            elif tag == "spine":
                self.ncx = el.get("toc")
            elif tag == "itemref" and el.get("idref") in self.manifest:
                self.spine.append(self.manifest[el.get("idref")])
        if self.ncx:
            self.ncx = self.manifest.get(self.ncx)
        if not self.spine:
            raise EpubError("the book has no pages in its reading order")

    @staticmethod
    def resolve(base: str, href: str) -> str:
        return posixpath.normpath(posixpath.join(base, unquote(href.split("#", 1)[0])))

    def toc(self) -> list:
        """(title, depth, page) of every table-of-contents entry, in order."""
        entries = []
        if self.nav and self.nav in self.z.namelist():
            root = ElementTree.fromstring(self.z.read(self.nav))
            navs = [el for el in root.iter() if local(el.tag) == "nav"]
            toc = next((n for n in navs if any(local(k).endswith("type") and "toc" in v.split()
                                               for k, v in n.attrib.items())), navs[0] if navs else None)
            if toc is not None:
                self.nav_entries(toc, 0, posixpath.dirname(self.nav), entries)
        if not entries and self.ncx and self.ncx in self.z.namelist():
            root = ElementTree.fromstring(self.z.read(self.ncx))
            nav_map = next((el for el in root.iter() if local(el.tag) == "navMap"), None)
            if nav_map is not None:
                self.ncx_entries(nav_map, 0, posixpath.dirname(self.ncx), entries)
        return entries

    def nav_entries(self, el, depth, base, out):
        for child in el:
            tag = local(child.tag)
            if tag == "li":
                link = next((a for a in child if local(a.tag) in ("a", "span")), None)
                if link is not None and link.get("href"):
                    out.append((squeeze("".join(link.itertext())), depth, self.resolve(base, link.get("href"))))
                for sub in child:
                    if local(sub.tag) == "ol":
                        self.nav_entries(sub, depth + 1, base, out)
            elif tag in ("ol", "nav"):
                self.nav_entries(child, depth, base, out)

    def ncx_entries(self, el, depth, base, out):
        for point in el:
            if local(point.tag) != "navPoint":
                continue
            label = next((squeeze("".join(t.itertext())) for t in point if local(t.tag) == "navLabel"), "")
            src = next((c.get("src") for c in point if local(c.tag) == "content"), None)
            if src:
                out.append((label, depth, self.resolve(base, src)))
            self.ncx_entries(point, depth + 1, base, out)

    def page_text(self, page: str) -> str:
        if page not in self.z.namelist():
            return ""
        return xhtml_text(self.z.read(page).decode("utf-8", errors="replace"))

    def chapters(self) -> list:
        position = {page: i for i, page in enumerate(self.spine)}
        starts = {}  # spine index -> (title, depth); a page with several entries keeps the first
        for title, depth, page in self.toc():
            if page in position and position[page] not in starts:
                starts[position[page]] = (title, depth)
        if not starts:
            out = []
            for page in self.spine:
                body = self.page_text(page)
                if body:
                    out.append(Chapter(first_line(body) or Path(page).stem, 0, body))
            return out
        order = sorted(starts)
        out = []
        if order[0] > 0:  # pages before the first entry, e.g. a title page
            body = "\n\n".join(filter(None, map(self.page_text, self.spine[:order[0]])))
            if body:
                out.append(Chapter(first_line(body), 0, body))
        for n, start in enumerate(order):
            end = order[n + 1] if n + 1 < len(order) else len(self.spine)
            body = "\n\n".join(filter(None, map(self.page_text, self.spine[start:end])))
            title, depth = starts[start]
            out.append(Chapter(title or first_line(body), depth, body))
        return out


def squeeze(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def first_line(body: str) -> str:
    line = body.strip().split("\n", 1)[0].strip() if body.strip() else ""
    return line[:80]


NOTE_TYPES = {"footnote", "footnotes", "endnote", "endnotes", "rearnote", "rearnotes", "note"}
NOTE_NUMBER = re.compile(r"[\s\[\]()*†‡§]*(\d+|[*†‡§]+)[\s\[\]()*.]*")
NOTE_HEADING = re.compile(r"(notes?|notas?|notes de bas de page|anmerkungen|fußnoten)\W*", re.I)


class _Page(html.parser.HTMLParser):
    """Text of one XHTML page: a blank line between blocks, footnotes left out."""
    BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
             "pre", "blockquote", "dd", "dt", "figcaption", "header", "footer", "table"}
    SKIP = {"script", "style", "noscript", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.stack = []    # open elements: [tag, start, kind]; kind: skip / note / link / block
        self.skipping = 0  # open elements whose content is left out

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "hr", "img", "meta", "link"):
            if tag == "br" and not self.skipping:
                self.parts.append("\n")
            return
        attrs = dict(attrs)
        types = set((attrs.get("epub:type") or "").split()) | set((attrs.get("role") or "").replace("doc-", "").split())
        kind = None
        if tag in self.SKIP or tag == "aside" or types & NOTE_TYPES:
            kind = "skip"
        elif "noteref" in types or (tag == "a" and "#" in (attrs.get("href") or "")):
            kind = "link"
        elif tag in self.BLOCK:
            kind = "block"
            if not self.skipping:
                self.parts.append("\n\n")
        if kind == "skip":
            self.skipping += 1
        entry = [tag, len(self.parts), kind]
        if kind == "link":  # the block it opens, if it is the first thing in it
            block = next((e for e in reversed(self.stack) if e[2] in ("block", "note")), None)
            if block and not "".join(self.parts[block[1]:]).strip():
                entry.append(block)
        self.stack.append(entry)

    def handle_startendtag(self, tag, attrs):
        if tag == "br" and not self.skipping:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                break
        else:
            return  # stray end tag
        for name, start, kind, *lead in reversed(self.stack[i:]):
            if kind == "skip":
                self.skipping -= 1
            elif kind == "note":
                del self.parts[start:]
            elif kind == "link" and NOTE_NUMBER.fullmatch("".join(self.parts[start:])):
                del self.parts[start:]  # a note number: "1", "[12]", "*"
                if lead:  # a block that opens with a note number is the note itself
                    lead[0][2] = "note"
            elif kind == "block" and not self.skipping:
                self.parts.append("\n\n")
        del self.stack[i:]

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(re.sub(r"\s+", " ", data))


def xhtml_text(page: str) -> str:
    parser = _Page()
    parser.feed(page)
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
    paragraphs = [p.strip(" \n") for p in re.split(r"\n{2,}", text)]
    paragraphs = [p for p in paragraphs if p.strip()]
    while paragraphs and NOTE_HEADING.fullmatch(paragraphs[-1]):
        paragraphs.pop()  # the "Notes" heading over notes that were left out
    return "\n\n".join(paragraphs)
