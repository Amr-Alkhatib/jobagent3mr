from datetime import date

import pytest

from jobagent.documents import format_date, html_to_pdf, letter_from_text, letter_html, letter_text

LETTER = {"company_name": "osapiens Services GmbH", "recipient_address": ["Julius-Hatry-Straße 1", "68163 Mannheim", "Germany"],
          "subject": "Application for Working Student – IT Support", "salutation": "Dear Hiring Manager,",
          "paragraphs": ["One.", "Two.", "Three.", "Four."], "closing": "Sincerely,"}


def test_dates():
    assert format_date(date(2026, 11, 24), "en") == "24 November 2026"
    assert format_date(date(2026, 3, 5), "de") == "5. März 2026"


def test_letter_html_matches_template(profile):
    html = letter_html(profile, LETTER, "en", date(2026, 11, 24))
    for part in ("Max Mustermann", "Heilbronn, Germany", "osapiens Services GmbH", "24 November 2026",
                 'class="subject">Application for Working Student', "Dear Hiring Manager,", "<p>Four.</p>", "Sincerely,"):
        assert part in html
    assert "Times New Roman" in html


def test_text_roundtrip(profile):
    text = letter_text(profile, LETTER, "en")
    back = letter_from_text(text, LETTER)
    assert back["paragraphs"] == LETTER["paragraphs"] and back["salutation"] == "Dear Hiring Manager,"


def test_pdf_render(tmp_path, profile):
    pytest.importorskip("playwright")
    out = None
    for channel in ("msedge", "chrome"):
        try:
            out = html_to_pdf(letter_html(profile, LETTER, "en"), tmp_path / "letter.pdf", channel=channel)
            break
        except Exception:
            continue
    if out is None:
        pytest.skip("No local Edge/Chrome")
    from pypdf import PdfReader
    r = PdfReader(str(out))
    assert len(r.pages) == 1 and "osapiens" in r.pages[0].extract_text()
