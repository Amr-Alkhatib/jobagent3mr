"""Render letters and CVs to PDF from the HTML templates in templates/.

The cover-letter template follows your own layout: sender block, recipient block,
date, bold subject line, salutation, justified paragraphs, closing, name;
A4, Times New Roman 11 pt.
"""
from __future__ import annotations

from datetime import date
from html import escape
from pathlib import Path
from string import Template

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"

MONTHS_DE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
             "Oktober", "November", "Dezember"]


def format_date(d: date, language: str) -> str:
    if language == "de":
        return f"{d.day}. {MONTHS_DE[d.month - 1]} {d.year}"
    return d.strftime("%d %B %Y").lstrip("0")


def _lines(lines: list[str]) -> str:
    return "".join(f"<div>{escape(l)}</div>" for l in lines if l and l.strip())


def letter_html(profile: dict, letter: dict, language: str, today: date | None = None) -> str:
    today = today or date.today()
    phone = profile.get("phone", "")
    sender = [profile.get("name", ""), f"{profile.get('city', '')}, Germany" if language == "en" else
              f"{profile.get('city', '')}, Deutschland",
              " · ".join(x for x in (profile.get("email", ""), phone) if x)]
    recipient = [letter.get("company_name", ""), *letter.get("recipient_address", [])]
    closing = letter.get("closing") or ("Mit freundlichen Grüßen" if language == "de" else "Sincerely,")
    paragraphs = "".join(f"<p>{escape(p)}</p>" for p in letter.get("paragraphs", []))
    tpl = Template((TEMPLATES / "cover_letter.html").read_text(encoding="utf-8"))
    return tpl.substitute(
        lang=language, title=escape(letter.get("subject", "Cover letter")), sender=_lines(sender),
        recipient=_lines(recipient), date=escape(format_date(today, language)),
        subject=escape(letter.get("subject", "")), salutation=escape(letter.get("salutation", "")),
        paragraphs=paragraphs, closing=escape(closing), name=escape(profile.get("name", "")),
    )


def letter_text(profile: dict, letter: dict, language: str) -> str:
    """Plain-text version for email bodies and copy-paste boxes."""
    closing = letter.get("closing") or ("Mit freundlichen Grüßen" if language == "de" else "Sincerely,")
    return "\n\n".join([letter.get("salutation", ""), *letter.get("paragraphs", []), f"{closing}\n{profile.get('name', '')}"])


def letter_from_text(text: str, base: dict) -> dict:
    """Turn the (possibly hand-edited) plain-text letter back into template parts."""
    blocks = [b.strip() for b in text.replace("\r\n", "\n").split("\n\n") if b.strip()]
    letter = dict(base)
    if len(blocks) >= 3:
        letter["salutation"] = blocks[0]
        closing_lines = blocks[-1].splitlines()
        letter["closing"] = closing_lines[0]
        letter["paragraphs"] = blocks[1:-1]
    return letter


def cv_html(cv: dict) -> str:
    parts = []
    if cv.get("summary"):
        parts.append(f"<h2>{escape(cv.get('summary_title', 'Profile'))}</h2><p>{escape(cv['summary'])}</p>")
    for section in cv.get("sections", []):
        entries = []
        for e in section.get("entries", []):
            bullets = "".join(f"<li>{escape(b)}</li>" for b in e.get("bullets", []))
            entries.append(
                f"<div class='entry'><div class='row'><b>{escape(e.get('title', ''))}</b><span>{escape(e.get('dates', ''))}</span></div>"
                + (f"<div class='sub'>{escape(e.get('subtitle', ''))}</div>" if e.get("subtitle") else "")
                + (f"<ul>{bullets}</ul>" if bullets else "") + "</div>"
            )
        parts.append(f"<h2>{escape(section.get('heading', ''))}</h2>{''.join(entries)}")
    if cv.get("skills"):
        rows = "".join(f"<p><b>{escape(s['label'])}:</b> {escape(s['items'])}</p>" for s in cv["skills"])
        parts.append(f"<h2>Skills</h2>{rows}")
    tpl = Template((TEMPLATES / "cv.html").read_text(encoding="utf-8"))
    return tpl.substitute(title=escape(cv.get("name", "CV")), name=escape(cv.get("name", "")),
                          contact=escape(" · ".join(cv.get("contact", []))), sections="".join(parts))


def html_to_pdf(html: str, out: Path, channel: str = "msedge") -> Path:
    """Print HTML to PDF with a headless browser (Edge on Windows needs no extra download)."""
    from playwright.sync_api import sync_playwright

    out.parent.mkdir(parents=True, exist_ok=True)
    html_path = out.with_suffix(".html")
    html_path.write_text(html, encoding="utf-8")
    with sync_playwright() as p:
        kwargs = {"headless": True}
        if channel and channel != "chromium":
            kwargs["channel"] = channel
        browser = p.chromium.launch(**kwargs)
        page = browser.new_page()
        page.goto(html_path.resolve().as_uri())
        page.pdf(path=str(out), format="A4", prefer_css_page_size=True, print_background=True)
        browser.close()
    return out
