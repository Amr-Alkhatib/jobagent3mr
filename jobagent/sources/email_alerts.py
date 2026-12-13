"""LinkedIn, Indeed and StepStone via their own job-alert emails.

These boards are never scraped or fetched. You subscribe to their alerts,
the alerts land in your mailbox, and this module reads them (read-only IMAP)
and pulls out title, company, location and the job link. The agent only ever
opens those links in your own browser for you.
"""
from __future__ import annotations

import email
import imaplib
import logging
import re
from datetime import datetime, timedelta
from email.message import Message
from email.utils import parseaddr
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlparse

from .. import mailbox
from ..models import Job
from ..textutil import host_of, on_domain, web_url

log = logging.getLogger("jobagent.sources.email_alerts")

# Sender domains of each board's alert emails (the From address must be on one of them)
SENDERS = {
    "linkedin": ("linkedin.com",),
    "indeed": ("indeed.com", "indeed.de"),
    "stepstone": ("stepstone.de", "stepstone.com"),
}
# Hosts a job link must be on. Links are rebuilt from the job id, so nothing else from the email survives.
LINK_HOSTS = {
    "linkedin": ("linkedin.com",),
    "indeed": ("indeed.com", "indeed.de"),
    "stepstone": ("stepstone.de",),
}

_LINKEDIN = re.compile(r"^/(?:comm/)?jobs/view/(\d+)")
_STEPSTONE = re.compile(r"^/stellenangebote--[\w%.\-]*?--(\d+)-inline\.html$")
_NOISE = re.compile(
    r"^(view job|apply|jetzt bewerben|mehr anzeigen|see all jobs|alle jobs|unsubscribe|abmelden|"
    r"easy apply|einfach bewerben|new|neu|promoted|gesponsert|\d+ (applicants|bewerber).*|"
    r"actively recruiting|aktiv auf der suche)$",
    re.I,
)
# LinkedIn "insight" lines that sit where the location usually is
_INSIGHT = re.compile(
    r"(\b\d+\s+(company|school)\s+alum(ni|nus|na)?\b|\b\d+\s+connections?\b|\b\d+\s+kontakte?\b|"
    r"\bverbindung|ehemalige|[€$£]|\b\d+k\b|/\s*(year|yr|jahr|month|monat|hour|stunde)\b|"
    r"early applicant|profile matches|profil passt|\bago\b|\bvor \d+|\bviewed\b|angesehen|"
    r"\bapplicants?\b|bewerbungen|bewerber|responses? (managed|insights)|easy apply|einfach bewerben)",
    re.I,
)


class _Collector(HTMLParser):
    """Collects (href, anchor text, following short texts) triples."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[dict] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._buf = []

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            text = " ".join(" ".join(self._buf).split())
            self.links.append({"href": self._href, "text": text, "after": []})
            self._href = None

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)
            return
        text = " ".join(data.split())
        if text and self.links and len(self.links[-1]["after"]) < 4:
            self.links[-1]["after"].append(text)


def _unwrap(href: str) -> str:
    """Follow tracking-redirect params like ?url=... or ?dest=... without any network call."""
    href = unquote(href or "")
    q = parse_qs(urlparse(href).query)
    for key in ("url", "u", "dest", "destination", "target", "redirect"):
        if key in q and q[key][0].startswith("http"):
            return unquote(q[key][0])
    return href


def canonical(board: str, href: str) -> tuple[str, str] | None:
    """(job id, clean URL) for a link that points at a job on the board's own site, else None.
    The URL is rebuilt from the job id: a link to any other site (or a javascript: link) is dropped."""
    href = _unwrap(href)
    if not web_url(href) or not any(on_domain(host_of(href), d) for d in LINK_HOSTS.get(board, ())):
        return None
    path = urlparse(href).path
    if board == "linkedin":
        m = _LINKEDIN.match(path)
        return (m.group(1), f"https://www.linkedin.com/jobs/view/{m.group(1)}/") if m else None
    if board == "indeed":
        jk = parse_qs(urlparse(href).query).get("jk")
        if jk and re.fullmatch(r"[0-9a-f]{8,32}", jk[0]):
            return jk[0], f"https://de.indeed.com/viewjob?jk={jk[0]}"
        return None
    if board == "stepstone":
        m = _STEPSTONE.match(path)
        return (m.group(1), f"https://www.stepstone.de{path}") if m else None
    return None


def _clean_lines(lines: list[str]) -> list[str]:
    out = []
    for line in lines:
        line = line.strip(" ·•|-")
        if line and not _NOISE.match(line) and not _INSIGHT.search(line) and len(line) < 120:
            out.append(line)
    return out


def parse_alert_html(board: str, html: str) -> list[Job]:
    parser = _Collector()
    parser.feed(html)
    # A job is often linked twice (logo + title): merge its links first
    grouped: dict[str, dict] = {}
    for link in parser.links:
        hit = canonical(board, link["href"])
        if not hit:
            continue
        job_id, url = hit
        g = grouped.setdefault(job_id, {"url": url, "title": "", "after": []})
        text = link["text"]
        if text and not _NOISE.match(text) and len(text) > len(g["title"]):
            g["title"] = text
        if len(_clean_lines(link["after"])) > len(_clean_lines(g["after"])):
            g["after"] = link["after"]

    jobs: dict[str, Job] = {}
    for job_id, g in grouped.items():
        url, title = g["url"], g["title"]
        after = _clean_lines(g["after"])
        if after and after[0] == title:
            after.pop(0)
        if not title:
            title = after.pop(0) if after else ""
        company = after[0] if after else ""
        location = after[1] if len(after) > 1 else ""
        if " · " in company:  # LinkedIn often writes "Company · City (Hybrid)" on one line
            company, _, location = company.partition(" · ")
        jobs[job_id] = Job(
            source=board, source_id=job_id, title=title, company=company, location=location,
            url=url, partial=True, remote=bool(re.search(r"remote|home.?office", location, re.I)),
        )
    return [j for j in jobs.values() if j.title]


def _html_part(msg: Message) -> str:
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            payload = part.get_payload(decode=True) or b""
            return payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    return ""


def _board_for(sender: str) -> str | None:
    """Which board sent this email, judged by the domain of the From address."""
    domain = parseaddr(sender or "")[1].lower().rpartition("@")[2]
    for board, domains in SENDERS.items():
        if domain and any(on_domain(domain, d) for d in domains):
            return board
    return None


def collect(cfg: dict) -> list[Job]:
    if not mailbox.is_configured():
        log.info("Job-alert emails skipped: IMAP_HOST / IMAP_USER / IMAP_PASSWORD not set")
        return []
    since = (datetime.now() - timedelta(days=int(cfg.get("days_back", 2)))).strftime("%d-%b-%Y")
    jobs: list[Job] = []
    try:
        with mailbox.open_imap() as imap:
            imap.select("INBOX", readonly=True)  # read-only: nothing is marked or moved
            for board, domains in SENDERS.items():
                nums: list[bytes] = []
                for domain in domains:  # stepstone.de and stepstone.com both send alerts
                    _, data = imap.search(None, "SINCE", since, "FROM", f'"{domain}"')
                    nums += [n for n in (data[0] or b"").split() if n not in nums]
                for num in nums:
                    _, msg_data = imap.fetch(num, "(BODY.PEEK[])")
                    msg = email.message_from_bytes(msg_data[0][1])
                    if _board_for(msg.get("From", "")) != board:
                        continue
                    jobs.extend(parse_alert_html(board, _html_part(msg)))
    except (imaplib.IMAP4.error, OSError, mailbox.MailLoginError) as exc:
        log.warning("Reading job-alert emails failed: %s", exc)
    return jobs
