"""Secrets live in the operating system's credential store, never in the repo.

Windows: Credential Manager. macOS: Keychain. Linux: Secret Service.
Entries belong to the logged-in OS user on this machine only, so a clone of
the repository (or a copy of the folder) contains no passwords, keys or tokens.
"""
from __future__ import annotations

import getpass
import json
import os
import secrets
import string

SERVICE = "job-application-agent"

# Names the CLI knows about, with a hint shown when asking
KNOWN = {
    "ANTHROPIC_API_KEY": "Claude API key (skip if you use `ant auth login`)",
    "CLAUDE_CODE_OAUTH_TOKEN": "Paste the token that `claude setup-token` printed (input stays hidden)",
    "IMAP_PASSWORD": "Password / app password of the mailbox that gets job alerts and codes",
    "TUM_PASSWORD": "TUM password (only for reading codes on mail.tum.de if IMAP is not possible)",
    "ADZUNA_APP_ID": "Adzuna app ID (from developer.adzuna.com > Dashboard > API Access Details)",
    "ADZUNA_APP_KEY": "Adzuna app key (same page as the app ID)",
    "JOOBLE_API_KEY": "Jooble API key (sent to you by email after jooble.org/api/about)",
}


def _kr():
    import keyring
    return keyring


# Other names people use for the same thing; found in .env, the environment or the credential store
ALIASES = {
    "ADZUNA_APP_ID": ["ADZUNA_ID", "ADZUNA_APPID", "ADZUNA_APPLICATION_ID"],
    "ADZUNA_APP_KEY": ["ADZUNA_KEY", "ADZUNA_API_KEY", "ADZUNA_APPKEY", "ADZUNA_APPLICATION_KEY"],
    "JOOBLE_API_KEY": ["JOOBLE_KEY", "JOOBLE", "JOOBLE_APIKEY"],
}


def _stored(name: str) -> str:
    try:
        return _kr().get_password(SERVICE, name) or ""
    except Exception:  # no backend available
        return ""


def find(name: str) -> tuple[str, str]:
    """(value, where it was found) for a secret or setting; ("", "") if nowhere."""
    from .config import DOTENV_KEYS

    for candidate in [name, *ALIASES.get(name, [])]:
        value = os.environ.get(candidate, "").strip()
        if value:
            label = ".env" if candidate in DOTENV_KEYS else "environment variable"
            return value, label + (f" (as {candidate})" if candidate != name else "")
        value = _stored(candidate).strip()
        if value:
            return value, "Windows credential store" + (f" (as {candidate})" if candidate != name else "")
    # `jobagent login adzuna` used to store one value as ADZUNA: an 8-character id or a longer key
    if name in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY"):
        value = _stored("ADZUNA").strip()
        if value and (len(value) <= 12) == (name == "ADZUNA_APP_ID"):
            return value, "Windows credential store (as ADZUNA)"
    return "", ""


def get(name: str) -> str:
    """Environment and .env first (handy for CI/tests), then the OS credential store."""
    return find(name)[0]


def put(name: str, value: str) -> None:
    _kr().set_password(SERVICE, name, value)


def delete(name: str) -> None:
    try:
        _kr().delete_password(SERVICE, name)
    except Exception:
        pass


def ask_and_store(name: str, prompt: str | None = None) -> str:
    value = getpass.getpass(f"{prompt or KNOWN.get(name, name)}: ").strip()
    if value:
        put(name, value)
    return value


# ---- career-portal accounts ----

def _portal_key(domain: str) -> str:
    return f"portal:{domain.lower().removeprefix('www.')}"


def portal_account(domain: str) -> dict | None:
    raw = get(_portal_key(domain))
    return json.loads(raw) if raw else None


def save_portal_account(domain: str, username: str, password: str) -> None:
    put(_portal_key(domain), json.dumps({"username": username, "password": password}))
    domains = set(portal_domains())
    domains.add(domain.lower().removeprefix("www."))
    put("portal:index", json.dumps(sorted(domains)))


def portal_domains() -> list[str]:
    raw = get("portal:index")
    return json.loads(raw) if raw else []


def delete_portal_account(domain: str) -> None:
    delete(_portal_key(domain))
    put("portal:index", json.dumps([d for d in portal_domains() if d != domain]))


def new_password(length: int = 20) -> str:
    """Strong random password that satisfies typical portal rules (upper, lower, digit, symbol)."""
    alphabet = string.ascii_letters + string.digits + "!@#$%&*?-_"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pw) and any(c.isupper() for c in pw)
                and any(c.isdigit() for c in pw) and any(c in "!@#$%&*?-_" for c in pw)):
            return pw
