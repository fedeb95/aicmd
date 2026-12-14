"""Guess the language of a text in code, so prompts can name it.

Small models answer in English unless the language is spelled out, and they do not
reliably notice the language of the text themselves. This guesser needs no model and
no extra package: it counts common words, then letter patterns for short inputs such
as a list of ingredients. It returns None when unsure, and the prompt stays generic.
"""
import re

NAMES = {"en": "English", "it": "Italian", "es": "Spanish", "fr": "French",
         "de": "German", "pt": "Portuguese"}

COMMON = {
    "en": "the and of to in is are was it that this with for on you not be have from at by "
          "what how why which can do does my your we they there please",
    "it": "il lo la gli le di del della dei che e è non un una per con su sono come cosa "
          "perché questo questa mi ti ci si nel nella anche ma più ho hai ha al alla dove quando",
    "es": "el la los las de del que y es en un una por con para no se su al lo como más "
          "pero sus le ya o porque muy sin sobre también qué cómo dónde está son",
    "fr": "le la les de des du et est en un une que qui dans pour pas sur au aux avec ce "
          "il elle ne se plus sont mais ou nous vous je très comment pourquoi",
    "de": "der die das und ist nicht ein eine zu den von mit sich des auf für im dem "
          "auch es an werden aus er sie wie ich bitte was warum wo",
    "pt": "o a os as de do da dos das que e é em um uma para com não por se na no mais "
          "como mas ao ou seu sua isso está são você",
}
COMMON = {code: set(words.split()) for code, words in COMMON.items()}

PATTERNS = {  # letter groups typical of one language, weighed when common words are few
    "en": r"th|wh|sh|ing\b|ck|\by\b|ee|oo|w",
    "it": r"zz|gli|cch|ggi|cci|sc[ie]|zion|[aeiou]\b",
    "es": r"ñ|ll|ción|¿|¡|[áéíóú]|rr",
    "fr": r"eau|ç|[êèàù]|qu'|oux|eux|\bl'|\bd'",
    "de": r"[äöüß]|sch|ung\b|ei|ie|tz|\bge",
    "pt": r"[ãõ]|ção|lh|nh|ç",
}


def detect(text: str, sample: int = 4000) -> str | None:
    """Return a language code from NAMES, or None when unsure."""
    text = text[:sample].lower()
    words = re.findall(r"[^\W\d_]+'?", text)
    if not words:
        return None
    hits = {code: sum(w.strip("'") in common for w in words) for code, common in COMMON.items()}
    best = max(hits, key=hits.get)
    ranked = sorted(hits.values(), reverse=True)
    if ranked[0] >= 3 and ranked[0] >= 1.5 * ranked[1]:
        return best
    # Few common words (a short list, a title): fall back to letter patterns,
    # but not on one or two words, where they mislead ("errors?" looks Spanish).
    if len(words) < 3:
        return None
    letters = " ".join(words)
    score = {code: len(re.findall(p, letters)) / len(words) + hits[code] for code, p in PATTERNS.items()}
    ranked = sorted(score.items(), key=lambda kv: kv[1], reverse=True)
    (code, top), (_, second) = ranked[0], ranked[1]
    return code if top >= 0.6 and top >= 1.3 * second else None


def name(text: str) -> str | None:
    """The English name of the text's language ('Italian'), or None."""
    code = detect(text)
    return NAMES.get(code) if code else None


NATIVE = {"english": "en", "italiano": "it", "español": "es", "espanol": "es", "français": "fr",
          "francais": "fr", "deutsch": "de", "português": "pt", "portugues": "pt",
          # as Italians name them (the window asks in Italian on an Italian system)
          "inglese": "en", "spagnolo": "es", "francese": "fr", "tedesco": "de", "portoghese": "pt"}


def code(lang: str | None) -> str | None:
    """'Italian', 'italiano', 'it' -> 'it'; None for languages this module does not know."""
    if not lang:
        return None
    lang = lang.strip().lower()
    by_name = {n.lower(): c for c, n in NAMES.items()}
    return lang if lang in NAMES else by_name.get(lang) or NATIVE.get(lang)
