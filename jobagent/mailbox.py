"""One place that opens your mailbox over IMAP (SSL), so every feature signs in the same way.

TUM mail (Exchange at LRZ): host xmail.mwn.de, port 993, SSL/TLS. The username is your
TUM ID (for example ab12cde), not your email address. Some LRZ guides write it as
ads\\ab12cde; if the plain ID is refused we try that form too and remember the one that works.
"""
from __future__ import annotations

import imaplib
import logging

from . import vault
from .config import secret

log = logging.getLogger("jobagent.mailbox")

DEFAULT_HOST = "xmail.mwn.de"


class MailLoginError(Exception):
    pass


def settings() -> tuple[str, int, str, str]:
    host = secret("IMAP_HOST") or DEFAULT_HOST
    port = int(secret("IMAP_PORT") or 993)
    return host, port, secret("IMAP_USER") or "", secret("IMAP_PASSWORD") or ""


def is_configured() -> bool:
    _, _, user, password = settings()
    return bool(user and password)


def candidates(user: str, host: str) -> list[str]:
    """Usernames to try, in order."""
    out = [user]
    if host.endswith("mwn.de") and "\\" not in user:
        local = user.split("@")[0] if "@" in user else user
        for form in (local, f"ads\\{local}"):
            if form not in out:
                out.append(form)
    return out


def hint(user: str, host: str) -> str:
    tips = []
    if "@" in user and host.endswith("mwn.de"):
        tips.append("For TUM the username is your TUM ID (like ab12cde), not your email address.")
    if host.endswith("mwn.de"):
        tips.append("Use your TUM password. If it still fails, check in TUMonline that your "
                    "TUM mailbox (Exchange) is active, and try signing in at mail.tum.de with the same ID.")
    return " ".join(tips)


def open_imap(timeout: float = 30) -> imaplib.IMAP4_SSL:
    """Return a signed-in IMAP connection, or raise MailLoginError with a clear message."""
    host, port, user, password = settings()
    if not (user and password):
        raise MailLoginError("Mailbox not set up. Run: jobagent login mail")
    last = ""
    for name in candidates(user, host):
        try:
            imap = imaplib.IMAP4_SSL(host, port, timeout=timeout)
        except OSError as exc:
            raise MailLoginError(f"Cannot reach {host}:{port} ({exc}). Check IMAP_HOST in .env and your internet.") from exc
        try:
            imap.login(name, password)
        except imaplib.IMAP4.error as exc:
            last = exc.args[0].decode() if exc.args and isinstance(exc.args[0], bytes) else str(exc)
            try:
                imap.logout()
            except Exception:
                pass
            continue
        if name != user:
            log.info("Mailbox accepted the username form %r; remembering it.", name)
            vault.put("IMAP_USER", name)
        return imap
    raise MailLoginError(f"{host} refused the login for {user!r} ({last}). {hint(user, host)}".strip())
