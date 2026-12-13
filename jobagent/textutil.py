from __future__ import annotations

import html
import re
import unicodedata

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_COMPANY_SUFFIX = re.compile(
    r"\b(gmbh|ag|se|kg|ug|mbh|co|inc|ltd|llc|e\.?v\.?|gmbh & co\.? kg|haftungsbeschränkt)\b\.?"
)
_GENDER_TAG = re.compile(r"\((?:[mwfdx]\s*[/|,]\s*){1,3}[mwfdx]\)|\(all genders?\)|\(gn\)|\*in\b")


def strip_html(text: str) -> str:
    """HTML (possibly entity-escaped twice, as Greenhouse does) to plain text."""
    if not text:
        return ""
    text = html.unescape(html.unescape(text))
    text = re.sub(r"<(br|/p|/li|/h\d)\s*/?>", "\n", text, flags=re.I)
    text = _TAG.sub(" ", text)
    lines = [_WS.sub(" ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def normalize(text: str) -> str:
    """Lowercase, drop accents, gender tags and company suffixes, collapse spaces."""
    text = (text or "").lower()
    text = _GENDER_TAG.sub(" ", text)
    text = text.replace("ß", "ss")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _COMPANY_SUFFIX.sub(" ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return _WS.sub(" ", text).strip()


def contains_term(haystack_lower: str, term: str) -> bool:
    """Whole-word-ish match so 'sql' does not match 'nosqlite' and 'ag' nothing."""
    term = term.lower().strip()
    if not term:
        return False
    pattern = r"(?<![a-z0-9äöüß])" + re.escape(term) + r"(?![a-z0-9äöüß])"
    return re.search(pattern, haystack_lower) is not None


_DE_WORDS = {"und", "der", "die", "das", "wir", "sie", "mit", "für", "ist", "bei", "ein", "eine", "deine", "dein", "ihre", "werden", "auf", "zu"}
_EN_WORDS = {"and", "the", "we", "you", "with", "for", "is", "at", "a", "an", "your", "our", "will", "to", "of"}


def detect_language(text: str) -> str:
    words = re.findall(r"[a-zA-ZäöüÄÖÜß]+", (text or "").lower())
    de = sum(w in _DE_WORDS for w in words)
    en = sum(w in _EN_WORDS for w in words)
    return "de" if de > en else "en"
