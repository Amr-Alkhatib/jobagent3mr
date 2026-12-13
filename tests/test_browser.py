"""Browser assistant on local test pages (no real portals). Needs a local Chrome/Edge."""
from pathlib import Path

import pytest

from jobagent import browser, mailcodes, vault
from jobagent.browser import ClickRefused, fill_page, form_values, match_field, safe_click

APPLY_FORM = """<!DOCTYPE html><html><body><form onsubmit="document.title='SUBMITTED';return false">
<label for=fn>Vorname *</label><input id=fn name=firstName required>
<label for=ln>Nachname *</label><input id=ln name=lastName>
<label>E-Mail-Adresse <input type=email name=mail></label>
<input name=phone placeholder="Telefonnummer">
<label for=c>Land</label><select id=c name=country><option value="">Bitte wählen</option><option>Deutschland</option><option>Germany</option><option>Österreich</option></select>
<label for=cv>Lebenslauf hochladen</label><input type=file id=cv name=resume>
<label for=cl>Anschreiben</label><input type=file id=cl name=coverLetter>
<label for=im>Immatrikulationsbescheinigung</label><input type=file id=im name=attachment3>
<label for=sal>Gehaltsvorstellung</label><input id=sal name=salary value="already typed">
<label><input type=checkbox id=consent name=privacy> Ich akzeptiere die Datenschutzerklärung</label>
<button type=submit id=go>Bewerbung absenden</button></form></body></html>"""

SIGNUP = """<!DOCTYPE html><html><body>
<div id=reg><label for=e>E-Mail</label><input id=e type=email>
<label for=p1>Passwort</label><input id=p1 type=password><label for=p2>Passwort wiederholen</label><input id=p2 type=password>
<label><input type=checkbox id=terms> AGB akzeptieren</label>
<button id=create onclick="document.getElementById('reg').style.display='none';document.getElementById('ver').style.display='block'">Konto erstellen</button></div>
<div id=ver style="display:none"><label for=code>Bestätigungscode</label><input id=code name=verificationCode>
<button id=vb onclick="document.title='VERIFIED:'+document.getElementById('code').value">Bestätigen</button></div>
</body></html>"""

LOGIN = """<!DOCTYPE html><html><body><input type=email id=u><input type=password id=p>
<button onclick="document.title='LOGIN:'+document.getElementById('u').value+':'+document.getElementById('p').value">Anmelden</button></body></html>"""


@pytest.fixture(scope="module")
def pw():
    sync = pytest.importorskip("playwright.sync_api")
    with sync.sync_playwright() as p:
        b = None
        for channel in ("msedge", "chrome"):
            try:
                b = p.chromium.launch(channel=channel, headless=True)
                break
            except Exception:
                continue
        if b is None:
            pytest.skip("No local Edge/Chrome for browser tests")
        yield b
        b.close()


def page_with(pw, tmp_path, html, name="p.html"):
    f = tmp_path / name
    f.write_text(html, encoding="utf-8")
    ctx = pw.new_context()
    page = ctx.new_page()
    page.goto(f.as_uri())
    return ctx, page


def test_match_field_de_en():
    assert match_field({"label": "Vorname *", "type": "text"}) == "first_name"
    assert match_field({"label": "Last name", "type": "text"}) == "last_name"
    assert match_field({"name": "plz", "type": "text"}) == "postal_code"
    assert match_field({"autocomplete": "given-name"}) == "first_name"
    assert match_field({"label": "Passwort wiederholen", "type": "password"}) == "password_confirm"
    assert match_field({"label": "Lebenslauf", "type": "file"}) == "cv_file"
    assert match_field({"label": "Motivationsschreiben", "type": "file"}) == "cover_letter_file"
    assert match_field({"label": "Anschreiben", "type": "text", "tag": "input"}) is None
    assert match_field({"label": "Anschreiben", "tag": "textarea"}) == "cover_letter_text"
    assert match_field({"label": "Datenschutz", "type": "checkbox"}) is None
    assert match_field({"label": "Certificate of enrollment", "type": "file"}) == "enrollment_file"


def test_wants_enrollment():
    from jobagent.apply import wants_enrollment
    assert wants_enrollment("Bitte senden Sie Lebenslauf und aktuelle Immatrikulationsbescheinigung")
    assert not wants_enrollment("Bitte senden Sie Ihren Lebenslauf")


def test_form_values_skip_todo(profile):
    profile = {**profile, "available_from": "TODO", "form_data": {"street": "TODO", "country": "Germany"}}
    v = form_values(profile)
    assert "start_date" not in v and "street" not in v and v["country"] == "Germany"
    assert v["first_name"] == "Max" and v["last_name"] == "Mustermann"


def test_fill_application_form_never_submits(pw, tmp_path, profile):
    cv = tmp_path / "CV.pdf"; cv.write_bytes(b"%PDF cv")
    cl = tmp_path / "Letter.pdf"; cl.write_bytes(b"%PDF letter")
    ctx, page = page_with(pw, tmp_path, APPLY_FORM)
    im = tmp_path / "Enrollment.pdf"; im.write_bytes(b"%PDF enrol")
    filled = fill_page(page, form_values(profile), {"cv_file": cv, "cover_letter_file": cl, "enrollment_file": im})
    assert page.input_value("#fn") == "Max" and page.input_value("#ln") == "Mustermann"
    assert page.input_value("input[name=mail]") == "max@example.com"
    assert page.input_value("input[name=phone]") == profile["phone"]
    assert page.eval_on_selector("#c", "e => e.selectedOptions[0].text") == "Germany"
    assert page.eval_on_selector("#cv", "e => e.files[0].name") == "CV.pdf"
    assert page.eval_on_selector("#cl", "e => e.files[0].name") == "Letter.pdf"
    assert page.eval_on_selector("#im", "e => e.files[0].name") == "Enrollment.pdf"
    assert page.input_value("#sal") == "already typed"           # never overwrites
    assert not page.is_checked("#consent")                       # consent is yours
    assert page.title() != "SUBMITTED"                           # never submits
    with pytest.raises(ClickRefused):
        safe_click(page.locator("#go"), browser.SIGNUP_CLICK)
    assert page.title() != "SUBMITTED"
    assert len(filled) >= 7
    ctx.close()


def test_signup_saves_password_first_and_enters_code(pw, tmp_path, profile, monkeypatch):
    ctx, page = page_with(pw, tmp_path, SIGNUP)
    seen = {}

    def fake_wait(context, domain, since, timeout=180):
        seen["account_before_code"] = vault.portal_account(domain)
        return {"code": "482913", "link": None}

    monkeypatch.setattr(browser, "wait_for_verification", fake_wait)
    answers = iter(["y", ""])  # confirm creation, then "ticked the terms"
    browser.signup(page, ctx, "careers.acme.de", profile, ask=lambda prompt: next(answers))
    acct = vault.portal_account("careers.acme.de")
    assert acct["username"] == "max@example.com" and len(acct["password"]) == 20
    assert seen["account_before_code"] == acct
    assert page.title() == "VERIFIED:482913"
    assert not page.is_checked("#terms")
    ctx.close()


def test_signup_declined_does_nothing(pw, tmp_path, profile):
    ctx, page = page_with(pw, tmp_path, SIGNUP)
    browser.signup(page, ctx, "x.de", profile, ask=lambda prompt: "n")
    assert vault.portal_account("x.de") is None and page.input_value("#e") == ""
    ctx.close()


def test_login_with_saved_account(pw, tmp_path, profile):
    ctx, page = page_with(pw, tmp_path, LOGIN)
    browser.login(page, "x.de", {"username": "me@tum.de", "password": "S3cret!"})
    assert page.title() == "LOGIN:me@tum.de:S3cret!"
    ctx.close()


def test_extract_codes_and_links():
    f = mailcodes.extract("Ihr Bestätigungscode lautet: 482913. Gültig 10 Minuten.", "", "careers.acme.de")
    assert f["code"] == "482913"
    html = '<a href="https://evil.example/verify?t=1">x</a><a href="https://jobs.acme.de/confirm?token=abc">Bestätigen</a>'
    f = mailcodes.extract("Bitte bestätigen Sie Ihre E-Mail.", html, "careers.acme.de")
    assert f["link"] == "https://jobs.acme.de/confirm?token=abc"
    assert mailcodes.extract("Welcome 2026!", "", "acme.de")["code"] is None


def test_vault_password_rules():
    for _ in range(20):
        pw_ = vault.new_password()
        assert any(c.isupper() for c in pw_) and any(c.isdigit() for c in pw_) and len(pw_) == 20


SIGNUP_AND_APPLY = """<!DOCTYPE html><html><body><form onsubmit="return false">
<label for=e>E-Mail</label><input id=e type=email>
<label for=p1>Passwort</label><input id=p1 type=password><label for=p2>Passwort wiederholen</label><input id=p2 type=password>
<button id=both onclick="document.title='APPLIED'">Registrieren und bewerben</button></form></body></html>"""

CODE_FAR_FROM_BUTTON = """<!DOCTYPE html><html><body>
<div><input id=e type=email><input id=p1 type=password><input id=p2 type=password></div>
<div><label for=code>Bestätigungscode</label><input id=code name=verificationCode></div>
<section><p>a</p><input name=a><input name=b><input name=c><input name=d>
<button onclick="document.title='CONFIRMED-ELSEWHERE'">Confirm</button></section>
<button onclick="document.title='APPLIED'">Bewerbung bestätigen</button></body></html>"""


def test_signup_never_clicks_register_and_apply(pw, tmp_path, profile, monkeypatch):
    ctx, page = page_with(pw, tmp_path, SIGNUP_AND_APPLY)
    monkeypatch.setattr(browser, "wait_for_verification", lambda *a, **k: {"code": None, "link": None})
    prompts = []
    answers = iter(["y", "", ""])
    browser.signup(page, ctx, "careers.acme.de", profile, ask=lambda p: prompts.append(p) or next(answers))
    assert page.title() != "APPLIED"
    assert any("create-account button yourself" in p for p in prompts)
    ctx.close()


def test_code_is_typed_but_far_away_buttons_are_not_clicked(pw, tmp_path, profile, monkeypatch):
    ctx, page = page_with(pw, tmp_path, CODE_FAR_FROM_BUTTON)
    monkeypatch.setattr(browser, "wait_for_verification", lambda *a, **k: {"code": "482913", "link": None})
    monkeypatch.setattr(browser, "_button", lambda page, pattern, near=None, need_form=False:
                        None if pattern is browser.SIGNUP_CLICK else _real_button(page, pattern, near, need_form))
    answers = iter(["y", "", ""])
    browser.signup(page, ctx, "careers.acme.de", profile, ask=lambda p: next(answers))
    assert page.input_value("#code") == "482913"
    assert page.title() not in ("APPLIED", "CONFIRMED-ELSEWHERE")
    ctx.close()


_real_button = browser._button


def test_files_are_uploaded_once_and_never_replaced(pw, tmp_path, profile):
    cv = tmp_path / "CV.pdf"; cv.write_bytes(b"%PDF cv")
    mine = tmp_path / "MyOwnCV.pdf"; mine.write_bytes(b"%PDF mine")
    ctx, page = page_with(pw, tmp_path, APPLY_FORM)
    page.set_input_files("#cv", str(mine))                       # you picked a file yourself
    uploaded = set()
    fill_page(page, form_values(profile), {"cv_file": cv}, uploaded)
    assert page.eval_on_selector("#cv", "e => e.files[0].name") == "MyOwnCV.pdf"
    # The field the agent filled is not filled again on the next Enter, even if the page cleared it
    page.eval_on_selector("#im", "e => { e.value = ''; }")
    first = fill_page(page, form_values(profile), {"cv_file": cv, "enrollment_file": cv}, uploaded)
    page.eval_on_selector("#im", "e => { e.value = ''; }")
    again = fill_page(page, form_values(profile), {"cv_file": cv, "enrollment_file": cv}, uploaded)
    assert any("CV.pdf" in f for f in first) and not any(".pdf" in f for f in again)
    ctx.close()
