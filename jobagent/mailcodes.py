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
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

from . import mailbox
from .config import secret
from .textutil import host_of, on_domain, registrable_domain, web_url

log = logging.getLogger("jobagent.mailcodes")

VERIFY_WORDS = re.compile(
    r"verif|bestätig|bestaetig|confirm|aktivier|activat|code|einmal|one.?time|passcode|sicherheitscode|anmelde", re.I
)
CODE_NEAR_WORD = re.compile(
    r"(?:code|passcode|pin|sicherheitscode|bestätigungscode|verification code|einmalcode|otp)\D{0,40}?\b(?=[A-Z]*\d)([A-Z0-9]{4,8})\b",
    re.I,
)
# A code alone on its own line ("\n  482913\n"). A number inside a sentence or an address
# ("74076 Heilbronn") is never taken as the code.
LONE_CODE = re.compile(r"^[ \t>*]*(\d{4,8})[ \t*]*$", re.M)
# Words right before "code" that mean it is something else
_OTHER_CODE = re.compile(r"(post(al)?|zip|area|promo|rabatt|gutschein|voucher|discount|country|sort|bank|"
                         r"iban|bic|swift|tracking|sendungs|qr|bar|dress|source)[\s-]*$", re.I)

# Career platforms that host many companies under one domain: there, only the portal's own host counts
SHARED_PLATFORMS = (
    "personio.de", "personio.com", "successfactors.eu", "successfactors.com", "myworkdayjobs.com",
    "workday.com", "greenhouse.io", "lever.co", "smartrecruiters.com", "softgarden.io", "softgarden.de",
    "recruitee.com", "workable.com", "join.com", "bamboohr.com", "icims.com", "taleo.net", "onlyfy.jobs",
    "rexx-systems.com", "dvinci-hr.com", "pinpointhq.com", "teamtailor.com", "ashbyhq.com", "jobvite.com",
)


# Platforms that email from another domain than the one their portal runs on. Only these pairs
# count; "acme.xyz" never stands in for "acme.de".
PLATFORM_MAIL = {
    "myworkdayjobs.com": ("myworkday.com", "workday.com"),
    "workday.com": ("myworkday.com",),
    "myworkday.com": ("workday.com",),
    "successfactors.eu": ("successfactors.com",),
    "successfactors.com": ("successfactors.eu",),
    "personio.de": ("personio.com",),
    "personio.com": ("personio.de",),
    "softgarden.io": ("softgarden.de",),
    "softgarden.de": ("softgarden.io",),
}


def base_domain(host_or_url: str) -> str:
    """The registered domain, by the Public Suffix List: 'careers.acme.co.uk' -> 'acme.co.uk'."""
    return registrable_domain(host_or_url)


def _portal_host(portal: str) -> str:
    return (host_of(portal) if "//" in portal else portal.lower().split(":")[0]).removeprefix("www.")


def link_allowed(link: str, portal: str) -> bool:
    """A verification link may be opened automatically only if it is http(s) and on the portal's
    own site: 'jobs.acme.de' for 'acme.de', never 'evilacme.de'. On shared platforms such as
    Personio only the portal's own host counts, not another company's page there."""
    if not web_url(link):
        return False
    host, portal_host = host_of(link).removeprefix("www."), _portal_host(portal)
    base = base_domain(portal_host)
    if base in SHARED_PLATFORMS:
        return on_domain(host, portal_host)
    return on_domain(host, base)


_AUTH_PART = re.compile(r"\b(dkim|spf|dmarc)\s*=\s*(\w+)", re.I)
_AUTH_DOMAIN = re.compile(r"\b(?:header\.d|header\.i|smtp\.mailfrom|header\.from)\s*=\s*[^\s;@]*@?([^\s;]+)", re.I)


def sender_verified(auth_results: list[str] | None, domain: str) -> bool | None:
    """What your mail server found when the mail arrived (its Authentication-Results header, the
    top one, which it adds itself): True when DMARC passed, or DKIM or SPF passed for `domain`;
    False when DMARC failed or every DKIM/SPF check failed; None when it says nothing."""
    if not auth_results:
        return None
    header = str(auth_results[0])
    passed, failed, seen = False, False, False
    for part in header.split(";"):
        m = _AUTH_PART.search(part)
        if not m:
            continue
        method, result = m.group(1).lower(), m.group(2).lower()
        where = _AUTH_DOMAIN.search(part)
        aligned = bool(where) and registrable_domain(where.group(1)) == domain
        if method == "dmarc":
            if result == "pass":
                return True
            if result == "fail":
                return False
            continue
        seen = True
        if result == "pass" and aligned:
            passed = True
        elif result in ("fail", "softfail", "permerror"):
            failed = True
    if passed:
        return True
    if seen and failed:
        return False
    return None


def sender_matches(from_header: str, portal: str, auth_results: list[str] | None = None) -> bool:
    """The email comes from the portal's own registered domain, or from the domain its platform
    mails from (Workday portals on myworkdayjobs.com mail from myworkday.com). When your mail server
    checked the sender (DKIM/SPF/DMARC) and the check failed, the mail is ignored too."""
    addr = parseaddr(from_header or "")[1].lower()
    sender = registrable_domain(addr.rpartition("@")[2]) if "@" in addr else ""
    base = base_domain(_portal_host(portal))
    if not sender or not base:
        return False
    if sender != base and sender not in PLATFORM_MAIL.get(base, ()):
        return False
    return sender_verified(auth_results, sender) is not False


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.hrefs.append(href)


def find_code(text: str) -> str | None:
    """The one-time code in an email: next to a word like "Code", or alone on its own line.
    Postal codes, years and other numbers are not codes."""
    for m in CODE_NEAR_WORD.finditer(text or ""):
        before = text[max(0, m.start() - 15): m.start()]
        if _OTHER_CODE.search(before) or not any(c.isdigit() for c in m.group(1)):
            continue
        return m.group(1)
    lone = {c for c in LONE_CODE.findall(text or "") if not re.fullmatch(r"(19|20)\d\d", c)}
    return lone.pop() if len(lone) == 1 else None


def extract(text: str, html: str, portal_domain: str) -> dict:
    """{'code': str|None, 'link': str|None}. Links only on the portal's own site."""
    code = find_code(text)
    link = None
    parser = _Links()
    parser.feed(html or "")
    for href in parser.hrefs + re.findall(r"https?://\S+", text):
        href = href.rstrip(").,>\"'")
        if VERIFY_WORDS.search(href) and link_allowed(href, portal_domain):
            link = href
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
                    if not sender_matches(msg.get("From") or "", portal_domain,
                                          msg.get_all("Authentication-Results") or []):
                        continue  # only mail from the portal itself, never from anyone else
                    subject = str(email.header.make_header(email.header.decode_header(msg.get("Subject") or "")))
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
        if pw_field.count() and not is_tum_login_page(page.url):
            print(f"The TUM mail page redirected to {host_of(page.url) or page.url}, which is not a TUM address. "
                  "Not typing your TUM password there; sign in yourself if it is right.")
        elif pw_field.count() and secret("TUM_PASSWORD") and secret("TUM_ID"):
            user_field = page.locator("input[type=text]:visible, input[type=email]:visible").first
            if user_field.count():
                user_field.fill(secret("TUM_ID"))
            pw_field.fill(secret("TUM_PASSWORD"))
            pw_field.press("Enter")
        elif pw_field.count():
            print("Sign in to mail.tum.de in the browser window; the agent waits.")
        name = base_domain(_portal_host(portal_domain)).split(".")[0]
        if not name:
            return None
        want = re.compile(r"(?<![a-z0-9])" + re.escape(name) + r"(?![a-z0-9])")
        deadline = time.time() + timeout
        while time.time() < deadline:
            page.wait_for_timeout(5000)
            items = page.locator("[role=option], [role=listitem]").all()[:15]
            for item in items:
                txt = item.inner_text(timeout=2000)
                if want.search(txt.lower()):  # the portal's name must appear (sender or subject)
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


TUM_DOMAINS = ("tum.de", "lrz.de", "mwn.de")


def is_tum_login_page(url: str) -> bool:
    """Only an https page on a TUM / LRZ address gets your TUM password."""
    return url.startswith("https://") and any(on_domain(host_of(url), d) for d in TUM_DOMAINS)


def wait_for_verification(context, portal_domain: str, since: datetime, timeout: int = 180) -> dict:
    found = from_imap(portal_domain, since, timeout)
    if not found and context is not None:
        found = from_webmail(context, portal_domain, timeout)
    if not found:
        typed = input("No code found automatically. Type the code from the email (or Enter to skip): ").strip()
        found = {"code": typed or None, "link": None}
    return found
