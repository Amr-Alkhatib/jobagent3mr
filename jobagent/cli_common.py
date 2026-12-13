"""Small helpers shared by the command modules."""
from __future__ import annotations

from pathlib import Path

from .db import Store
from .digest import letter_path

def _store(settings) -> Store:
    return Store(settings.db_path)


def _job(store: Store, short: str) -> dict:
    row = store.get(short)
    if not row:
        raise SystemExit(f"No job with id {short!r}. See `jobagent list`.")
    return row


def _letter_files(s, r) -> tuple[str, Path | None]:
    """Current letter text (your edits win) and a fresh PDF in your template."""
    from .documents import html_to_pdf, letter_from_text, letter_html

    draft = r.get("draft") or {}
    lp = letter_path(s.data_dir, r["key"])
    text = lp.read_text(encoding="utf-8") if lp.exists() else draft.get("cover_letter", "")
    if not draft.get("paragraphs") and not text:
        return text, None
    language = r.get("language") or "de"
    letter = letter_from_text(text, draft) if text else draft
    name = (s.profile.get("name") or "Applicant").replace(" ", "_")
    company = "".join(c for c in (r.get("company") or "Company") if c.isalnum() or c in " -_").strip().replace(" ", "_")
    out = s.data_dir / "applications" / r["key"] / f"{company}_Cover_Letter_{name}.pdf"
    try:
        html_to_pdf(letter_html(s.profile, letter, language), out, s.section("browser", "channel", default="msedge"))
    except Exception as exc:
        print(f"Could not render the letter PDF ({exc}); the text version is still used.")
        return text, None
    return text, out


def _drafter(s):
    from .llm import make_drafter

    return make_drafter(s)
