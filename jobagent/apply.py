"""Apply step. Human in the loop, always:

- Email applications become a DRAFT in your mailbox (IMAP APPEND). Never sent.
- Company portals (Greenhouse, Lever, Personio, ...): the browser assistant (browser.py)
  logs in or signs up and fills the form in a visible window; you click submit yourself.
- LinkedIn, Indeed, StepStone: never automated. The link is only opened in your browser, or the
  agent's browser opens a web search for the same job on the company's own site, where it can help.
"""
from __future__ import annotations

import imaplib
import re
import mimetypes
import time
import webbrowser
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from urllib.parse import urlencode

from . import mailbox
from .config import secret
from .textutil import host_of, on_domain, web_url

NO_AUTOMATION_DOMAINS = ("linkedin.com", "indeed.com", "stepstone.de", "stepstone.com", "xing.com")


def is_board_link(url: str) -> bool:
    host = host_of(url)
    return any(on_domain(host, d) for d in NO_AUTOMATION_DOMAINS)


# Job boards whose ad pages link on to the company's form: fine to open, but not the form itself
AGGREGATORS = ("arbeitsagentur.de", "adzuna.de", "adzuna.com", "jooble.org", "arbeitnow.com")
_GENDER = re.compile(r"\((?:[mwfdx]\s*[/|,]\s*){1,3}[mwfdx]\)|\(all genders?\)", re.I)


def _host_in(url: str, domains: tuple[str, ...]) -> bool:
    host = host_of(url)
    return any(on_domain(host, d) for d in domains)


def search_url(row: dict) -> str:
    """A web search for this job on the company's own career site."""
    title = _GENDER.sub("", row.get("title") or "").strip()
    return "https://duckduckgo.com/?" + urlencode({"q": f"{row.get('company') or ''} {title} Karriere".strip()})


def apply_target(row: dict) -> tuple[str, str]:
    """Where the form assistant starts, and what kind of page that is:
    'company' (the company's own site or its job portal), 'ad' (a job-board ad that links on to the
    company's form), or 'search' (the job is known only from LinkedIn/Indeed/StepStone/XING)."""
    urls = [u for u in (web_url(x) for x in [row.get("url") or "", *(row.get("extra_urls") or [])]) if u]
    direct = [u for u in urls if not is_board_link(u) and not _host_in(u, AGGREGATORS)]
    if direct:
        return direct[0], "company"
    ads = [u for u in urls if not is_board_link(u)]
    if ads:
        return ads[0], "ad"
    return search_url(row), "search"


def build_email(profile: dict, row: dict, letter: str, subject: str, attachments: list[Path] | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f'{profile.get("name", "")} <{profile.get("email", "")}>'
    msg["To"] = row["apply_email"]
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    msg.set_content(letter)
    for path in attachments or []:
        if path and path.exists():
            ctype, _ = mimetypes.guess_type(path.name)
            maintype, subtype = (ctype or "application/pdf").split("/")
            msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)
    return msg


def save_draft(msg: EmailMessage) -> str:
    """Store the message in the Drafts folder. This does not send anything."""
    folder = secret("IMAP_DRAFTS_FOLDER") or "Drafts"
    if not mailbox.is_configured():
        raise RuntimeError("Mailbox not set up. Run: jobagent login mail")
    with mailbox.open_imap() as imap:
        quoted = '"' + mailbox.imap_utf7_encode(folder).replace('"', '\\"') + '"'
        status, _ = imap.append(quoted, "\\Draft", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        if status != "OK":
            raise RuntimeError(f"Could not save draft to folder {folder!r}; check IMAP_DRAFTS_FOLDER")
    return folder


ENROLLMENT_WORDS = ("immatrikul", "studienbescheinigung", "enrollment certificate", "enrolment certificate",
                    "certificate of enrol", "proof of enrol", "einschreibebescheinigung")


def wants_enrollment(text: str) -> bool:
    low = (text or "").lower()
    return any(w in low for w in ENROLLMENT_WORDS)


def open_link(url: str) -> None:
    """Opens a web page in your normal browser. Only http(s): never a file, program or script link."""
    if not web_url(url):
        raise ValueError(f"Not a web address, not opening it: {url[:80]!r}")
    webbrowser.open(url)


def follow_up_text(profile: dict, row: dict, language: str) -> tuple[str, str]:
    name = profile.get("name", "")
    applied = (row.get("applied_at") or "")[:10]
    if language == "de":
        subject = f"Nachfrage zu meiner Bewerbung: {row['title']}"
        body = (f"Sehr geehrte Damen und Herren,\n\nam {applied} habe ich mich auf die Stelle „{row['title']}“ beworben. "
                "Ich interessiere mich weiterhin sehr für die Position und wollte freundlich nachfragen, "
                "ob es zum Stand des Verfahrens bereits Neuigkeiten gibt.\n\n"
                f"Für Rückfragen stehe ich gern zur Verfügung.\n\nMit freundlichen Grüßen\n{name}")
    else:
        subject = f"Following up on my application: {row['title']}"
        body = (f"Dear Hiring Team,\n\nI applied for the {row['title']} position on {applied}. "
                "I am still very interested in the role and wanted to ask whether there is any update on the process.\n\n"
                f"I am happy to provide anything else you need.\n\nBest regards,\n{name}")
    return subject, body
