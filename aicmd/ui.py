"""The words of the window and of the right-click menu, in English and Italian.

They follow the system's language (LC_ALL, LC_MESSAGES, LANG): Italian on an Italian system,
English everywhere else. Terminal messages and --help stay in English, as in most command-line
tools; the notes aicmd prints there and the window shows are translated here when they are
the common ones (see gui.friendly).
"""
import os

WORDS = {
    "en": {
        # right-click menu
        "menu.summarize": "Summarize", "menu.translate": "Translate…", "menu.proofread": "Proofread",
        "menu.rewrite": "Rewrite…", "menu.explain": "Explain", "menu.ask": "Ask about it…",
        "menu.describe": "Describe image",
        "chat.name": "AI chat", "chat.comment": "Chat with the local AI models",
        # window titles
        "title.summarize": "Summary", "title.translate": "Translation", "title.proofread": "Proofreading",
        "title.rewrite": "Rewrite", "title.explain": "Explanation", "title.ask": "Answer",
        "title.describe": "Description",
        # questions asked before starting, and their default answers
        "ask.translate": "Translate into which language?",
        "ask.rewrite": "Rewrite as… (e.g. formal, shorter, a bullet list)", "default.rewrite": "formal",
        "ask.ask": "What do you want to know about this file?",
        # buttons and status
        "button.cut": "Read only part of it (faster)", "button.close": "Close", "button.save": "Save…",
        "button.copy": "Copy",
        "working": "Working… {seconds} s", "first.wait": "the first answer can take a minute on a slow computer",
        "almost.done": "almost done", "min.left": "about {n} min left", "s.left": "about {n} s left",
        "done": "Done in {seconds} s", "failed": "failed (exit {code})", "copied": "Copied to the clipboard.",
        "saved": "Saved {name}",
        # aicmd's notes, in plain words
        "long.file": "Long file: {what} {parts} parts", "part": "Part {part} of {parts}",
        "doing.in": "{doing} in",
        "doing.answering for each": "one answer for each of", "doing.explaining each": "explaining each of",
        "cut": "reading only its {where} {percent}%", "cut.first": "first", "cut.last": "last",
        "corrections.0": "no corrections", "corrections.1": "1 correction", "corrections.n": "{n} corrections",
    },
    "it": {
        "menu.summarize": "Riassumi", "menu.translate": "Traduci…", "menu.proofread": "Correggi",
        "menu.rewrite": "Riscrivi…", "menu.explain": "Spiega", "menu.ask": "Fai una domanda…",
        "menu.describe": "Descrivi immagine",
        "chat.name": "Chat IA", "chat.comment": "Chatta con i modelli di IA locali",
        "title.summarize": "Riassunto", "title.translate": "Traduzione", "title.proofread": "Correzione",
        "title.rewrite": "Riscrittura", "title.explain": "Spiegazione", "title.ask": "Risposta",
        "title.describe": "Descrizione",
        "ask.translate": "In quale lingua tradurre?",
        "ask.rewrite": "Riscrivi come… (es. formale, più breve, un elenco puntato)", "default.rewrite": "formale",
        "ask.ask": "Che cosa vuoi sapere di questo file?",
        "button.cut": "Leggine solo una parte (più veloce)", "button.close": "Chiudi", "button.save": "Salva…",
        "button.copy": "Copia",
        "working": "Al lavoro… {seconds} s", "first.wait": "su un computer lento la prima risposta può richiedere un minuto",
        "almost.done": "quasi finito", "min.left": "mancano circa {n} min", "s.left": "mancano circa {n} s",
        "done": "Fatto in {seconds} s", "failed": "non riuscito (uscita {code})", "copied": "Copiato negli appunti.",
        "saved": "Salvato {name}",
        "long.file": "File lungo: {what} {parts} parti", "part": "Parte {part} di {parts}",
        "doing.in": "elaborazione in",
        "doing.answering for each": "una risposta per ciascuna di", "doing.explaining each": "spiegazione di ciascuna di",
        "doing.reading it": "lettura in", "doing.translating it": "traduzione in",
        "doing.rewriting it": "riscrittura in", "doing.proofreading it": "correzione in",
        "doing.working on it": "elaborazione in",
        "cut": "leggo solo il {where} {percent}%", "cut.first": "primo", "cut.last": "ultimo",
        "corrections.0": "nessuna correzione", "corrections.1": "1 correzione", "corrections.n": "{n} correzioni",
    },
}
# Language names as an Italian user types them, for the translate question's default
LANGUAGE_NAMES = {"it": {"en": "inglese", "it": "italiano", "es": "spagnolo", "fr": "francese",
                         "de": "tedesco", "pt": "portoghese"}}


def system_language() -> str:
    """The two-letter code of the system's language, e.g. 'it' for it_IT.UTF-8; '' if unset."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(var, "")
        if value and value not in ("C", "POSIX") and not value.startswith("C."):
            return value[:2].lower()
    return ""


def lang() -> str:
    """'it' or 'en': the language of the window and menu."""
    return "it" if system_language() == "it" else "en"


def t(key: str, ui: str | None = None, **values) -> str:
    """The text for *key* in the interface language, with *values* filled in."""
    words = WORDS[ui or lang()]
    return (words[key] if key in words else WORDS["en"][key]).format(**values)
