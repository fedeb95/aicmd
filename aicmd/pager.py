"""Split text that is too long for a model's context into parts that fit."""
from typing import List

# Preferred places to cut, best first: paragraph, line, sentence, word.
BREAKS = ("\n\n", "\n", ". ", " ")


def split(text: str, max_chars: int) -> List[str]:
    """Cut *text* into parts of at most *max_chars*, at the best break found in the
    second half of each window (so parts stay reasonably even), else mid-word."""
    max_chars = max(1, max_chars)
    parts, rest = [], text
    while len(rest) > max_chars:
        window = rest[:max_chars]
        cut = max_chars
        for sep in BREAKS:
            i = window.rfind(sep)
            if i >= max_chars // 2:
                cut = i + len(sep)
                break
        parts.append(rest[:cut])
        rest = rest[cut:]
    parts.append(rest)
    return [p for p in parts if p.strip()]


def part_size(text_chars: int, prompt_tokens: int, ctx_tokens: int, reply_tokens: int) -> int:
    """Characters per part so that a part plus the reply fits the context, estimated from
    one rejected request (its whole prompt was *prompt_tokens* for *text_chars* of text)."""
    room = ctx_tokens - reply_tokens - 64  # 64: instruction and chat template
    return int(text_chars * room / prompt_tokens * 0.85)  # tokens per char vary along a text
