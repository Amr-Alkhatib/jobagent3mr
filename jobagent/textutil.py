from __future__ import annotations

import html
import re
import unicodedata
from functools import lru_cache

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


_DE_WORDS = {"und", "der", "die", "das", "wir", "sie", "mit", "für", "ist", "bei", "ein", "eine", "deine", "dein",
             "ihre", "werden", "auf", "zu", "im", "oder", "bzw", "suchen", "unterstützt", "unterstützung"}
_EN_WORDS = {"and", "the", "we", "you", "with", "for", "is", "at", "a", "an", "your", "our", "will", "to", "of",
             "or", "are", "looking"}
# Words that give a title away when there is no ad text (alert emails, ads without details)
_DE_MARK = re.compile(
    r"^(werkstudent\w*|studentisch\w*|praktik\w*|hilfskraft|aushilfe|teilzeit|minijob|nebenjob|ausbildung|"
    r"mitarbeiter\w*|bereich|wissenschaftlich\w*|kaufm\w*|tutor(in|en|innen)|\w{3,}(ung|ungen|keit|heit|schaft))$"
)
# English job words that German titles spell differently (Assistent, Forschung, Wissenschaftler).
# Words German titles use as they are (Analyst, Engineer, Developer) are no evidence either way.
_EN_MARK = re.compile(r"^(working|internships?|intern|interns|assistants?|research|researchers?|scientists?)$")


def detect_language(text: str) -> str:
    """'de' or 'en'. A tie (for example a bare title) counts as German: these are German job ads,
    so an ad only counts as English when the English evidence wins."""
    low = (text or "").lower()
    words = re.findall(r"[a-zäöüß]+", low)
    de = sum(w in _DE_WORDS or bool(_DE_MARK.match(w)) for w in words)
    en = sum(w in _EN_WORDS or bool(_EN_MARK.match(w)) for w in words)
    if re.search(r"\((?:[mwd]\s*/\s*){2}[mwd]\)", low):   # (m/w/d): German
        de += 1
    elif re.search(r"\((?:[mfd]\s*/\s*){2}[mfd]\)", low):  # (m/f/d): English
        en += 1
    return "en" if en > de else "de"


def web_url(url: str) -> str:
    """The URL if it is a normal http(s) web address, else '' (no javascript:, file: or data: links)."""
    from urllib.parse import urlparse

    url = (url or "").strip()
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    return url if parsed.scheme in ("http", "https") and parsed.hostname else ""


def host_of(url: str) -> str:
    """Lower-case host name of a URL ('' if none), without port or trailing dot."""
    from urllib.parse import urlparse

    try:
        return (urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def on_domain(host: str, domain: str) -> bool:
    """host is domain itself or a subdomain of it: 'jobs.acme.de' is on 'acme.de', 'evilacme.de' is not."""
    host, domain = host.lower().rstrip("."), domain.lower().rstrip(".")
    return bool(domain) and (host == domain or host.endswith("." + domain))


@lru_cache(maxsize=1)
def _suffixes():
    # The Public Suffix List (publicsuffix.org) as bundled in the publicsuffixlist package: no network
    from publicsuffixlist import PublicSuffixList
    return PublicSuffixList()


def registrable_domain(host_or_url: str) -> str:
    """The part of a host name one owner registers: 'jobs.acme.co.uk' -> 'acme.co.uk',
    'careers.acme.de' -> 'acme.de', 'x.github.io' -> 'x.github.io'. Uses the Public Suffix List, so
    '.co.uk', '.com.au' and hosting suffixes are never mistaken for a company. '' for a public suffix
    itself ('co.uk') or an empty host; an IP address stays as it is."""
    import ipaddress

    raw = (host_or_url or "").strip()
    host = host_of(raw if "//" in raw else "//" + raw)
    if not host:
        return ""
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if "." not in host:
        return host  # 'localhost'
    return _suffixes().privatesuffix(host) or ""

