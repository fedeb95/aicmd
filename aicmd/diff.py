"""Word-level differences between a text and its corrected version, computed in code."""
import difflib
import re

TOKEN = re.compile(r"\s+|\w+|[^\w\s]")


def changes(old: str, new: str) -> list:
    """[(kind, old_piece, new_piece)] with kind 'same', 'del', 'ins' or 'sub'."""
    a, b = TOKEN.findall(old), TOKEN.findall(new)
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        kind = {"equal": "same", "delete": "del", "insert": "ins", "replace": "sub"}[op]
        out.append((kind, "".join(a[i1:i2]), "".join(b[j1:j2])))
    return out


def count(diff: list) -> int:
    return sum(kind != "same" and (o.strip() or n.strip()) != "" for kind, o, n in diff)


def changed_share(diff: list) -> float:
    """Share of the original words that were removed or replaced."""
    words = lambda s: len(re.findall(r"\w+", s))
    total = sum(words(o) for _, o, _ in diff) or 1
    return sum(words(o) for kind, o, _ in diff if kind in ("del", "sub")) / total


def render(diff: list, color: bool) -> str:
    """Show deletions and insertions inline: in color, or as [-old-]{+new+} like git --word-diff."""
    out = []
    for kind, old, new in diff:
        if kind == "same":
            out.append(old)
            continue
        if old.strip() or (old and not new):
            out.append(f"\x1b[9;31m{old}\x1b[0m" if color else f"[-{old}-]")
        if new.strip() or (new and not old):
            out.append(f"\x1b[32m{new}\x1b[0m" if color else f"{{+{new}+}}")
        elif kind == "sub":  # only whitespace changed in the new text
            out.append(new)
    return "".join(out)
