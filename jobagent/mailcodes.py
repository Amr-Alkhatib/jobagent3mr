"""Find the sign-up verification code or link a career portal emails you.

Preferred: read-only IMAP on your TUM mailbox (TUM Exchange via LRZ: host xmail.mwn.de,
user = your TUM ID). Fallback: the webmail at mail.tum.de in the agent's own browser
profile. Last resort: you type the code into the terminal.
"""
from __future__ import annotations

import email
import email.header
import imaplib
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlparse

from . import mailbox
from .config import secret

log = logging.getLogger("jobagent.mailcodes")

VERIFY_WORDS = re.compile(
    r"verif|bestätig|bestaetig|confirm|aktivier|activat|code|einmal|one.?time|passcode|sicherheitscode|anmelde", re.I
)
CODE_NEAR_WORD = re.compile(
    r"(?:code|passcode|pin|sicherheitscode|bestätigungscode|verification code|einmalcode|otp)\D{0,40}?\b([A-Z0-9]{4,8})\b",
    re.I,
)
LONE_CODE = re.compile(r"(?<![\w-])(\d{4,8})(?![\w-])")


def base_domain(host_or_url: str) -> str:
    host = urlparse(host_or_url).netloc or host_or_url
    parts = host.lower().split(":")[0].split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def extract(text: str, html: str, portal_domain: str) -> dict:
    """{'code': str|None, 'link': str|None}. Links only on the portal's own domain."""
    code = None
    m = CODE_NEAR_WORD.search(text)
    if m and any(c.isdigit() for c in m.group(1)):
        code = m.group(1)
    else:
        lone = [c for c in LONE_CODE.findall(text) if not re.fullmatch(r"(19|20)\d\d", c)]
        if len(lone) == 1:
            code = lone[0]
    link = None
    parser = _Links()
    parser.feed(html or "")
    want = base_domain(portal_domain)
    for href in parser.hrefs + re.findall(r"https?://\S+", text):
        host = urlparse(href).netloc.lower()
        if host.endswith(want) and VERIFY_WORDS.search(href):
            link = href.rstrip(").,>\"'")
            break
    return {"code": code, "link": link}


def _bodies(msg) -> tuple[str, str]:
    text, html = "", ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html"):
            continue
        payload = (part.get_payload(decode=True) or b"").decode(part.get_content_charset() or "utf-8", "replace")
        if ctype == "text/plain":
            text += payload
        else:
            html += payload
    if not text and html:
        text = re.sub(r"<[^>]+>", " ", html)
    return text, html


def from_imap(portal_domain: str, since: datetime, timeout: int = 180, poll: int = 10) -> dict | None:
    if not mailbox.is_configured():
        return None
    want = base_domain(portal_domain).split(".")[0]
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with mailbox.open_imap() as imap:
                imap.select("INBOX", readonly=True)
                _, data = imap.search(None, "SINCE", (since - timedelta(days=1)).strftime("%d-%b-%Y"))
                for num in reversed((data[0] or b"").split()[-30:]):
                    _, msg_data = imap.fetch(num, "(BODY.PEEK[])")
                    msg = email.message_from_bytes(msg_data[0][1])
                    try:
                        sent = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc).replace(tzinfo=None)
                    except (TypeError, ValueError):
                        continue
                    if sent < since - timedelta(minutes=2):
                        continue
                    sender = (msg.get("From") or "").lower()
                    subject = str(email.header.make_header(email.header.decode_header(msg.get("Subject") or "")))
                    if want not in sender and not VERIFY_WORDS.search(subject):
                        continue
                    text, html = _bodies(msg)
                    found = extract(f"{subject}\n{text}", html, portal_domain)
                    if found["code"] or found["link"]:
                        return found
        except (imaplib.IMAP4.error, OSError, mailbox.MailLoginError) as exc:
            log.warning("IMAP check failed: %s", exc)
            return None
        time.sleep(poll)
    return None


def from_webmail(context, portal_domain: str, timeout: int = 180) -> dict | None:
    """Open mail.tum.de in the agent's browser and read the newest messages' text.

    You sign in there once yourself (the session is kept in the agent's own
    browser profile). If TUM_ID and TUM_PASSWORD are stored, the login form is filled.
    """
    page = context.new_page()
    try:
        page.goto("https://mail.tum.de/", wait_until="domcontentloaded")
        pw_field = page.locator("input[type=password]:visible").first
        if pw_field.count() and secret("TUM_PASSWORD") and secret("TUM_ID"):
            user_field = page.locator("input[type=text]:visible, input[type=email]:visible").first
            if user_field.count():
                user_field.fill(secret("TUM_ID"))
            pw_field.fill(secret("TUM_PASSWORD"))
            pw_field.press("Enter")
        elif pw_field.count():
            print("Sign in to mail.tum.de in the browser window; the agent waits.")
        want = base_domain(portal_domain).split(".")[0]
        deadline = time.time() + timeout
        while time.time() < deadline:
            page.wait_for_timeout(5000)
            items = page.locator("[role=option], [role=listitem]").all()[:15]
            for item in items:
                txt = item.inner_text(timeout=2000)
                if want in txt.lower() or VERIFY_WORDS.search(txt):
                    item.click()
                    page.wait_for_timeout(2500)
                    body = page.locator("[role=main], [aria-label*=Nachricht], [aria-label*=Message]").first
                    text = body.inner_text(timeout=5000) if body.count() else page.inner_text("body")
                    html = body.inner_html(timeout=5000) if body.count() else ""
                    found = extract(text, html, portal_domain)
                    if found["code"] or found["link"]:
                        return found
        return None
    except Exception as exc:  # webmail layout changes must not crash the run
        log.warning("Webmail check failed: %s", exc)
        return None
    finally:
        page.close()


def wait_for_verification(context, portal_domain: str, since: datetime, timeout: int = 180) -> dict:
    found = from_imap(portal_domain, since, timeout)
    if not found and context is not None:
        found = from_webmail(context, portal_domain, timeout)
    if not found:
        typed = input("No code found automatically. Type the code from the email (or Enter to skip): ").strip()
        found = {"code": typed or None, "link": None}
    return found
