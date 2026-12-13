"""Apply modes: assist never sends; Apply for me submits only when it safely can, and records everything."""
import json
from pathlib import Path

import pytest

from jobagent import apply as applying
from jobagent import autoapply, modes, records
from jobagent.config import Settings, load_settings
from jobagent.db import Store, now_iso
from jobagent.formcheck import file_accepts, language_of

from .test_autoapply import _approved, _form, _run, _switch_on  # noqa: F401
from .test_browser import page_with, pw  # noqa: F401  (fixtures)
from .test_flow import home  # noqa: F401  (fixture)
from .test_server import _req, running  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def fresh_notes(monkeypatch):
    monkeypatch.setattr(modes, "_said", set())


def _settings(applying_cfg):
    return Settings(root=Path("."), config={} if applying_cfg is None else {"applying": applying_cfg}, profile={})


# ---------- the setting ----------

def test_old_auto_submit_key_maps_to_a_mode(capsys):
    assert modes.configured(_settings({"auto_submit": True})) == "apply_for_me"
    assert modes.configured(_settings({"auto_submit": True})) == "apply_for_me"
    assert capsys.readouterr().err.count("applying.auto_submit") == 1     # said once
    for old in ({"auto_submit": False}, {"auto_submit": "yes"}, {}, None):
        assert modes.configured(_settings(old)) == "assist"
    assert modes.configured(_settings({"mode": "Apply-for-me", "auto_submit": False})) == "apply_for_me"
    assert modes.configured(_settings({"mode": "send_everything"})) == "assist"     # unknown: the safe mode
    assert "send_everything" in capsys.readouterr().err


def test_autopilot_works_as_apply_for_me_for_now(capsys):
    s = _settings({"mode": "autopilot"})
    assert modes.configured(s) == "autopilot" and modes.effective(s) == "apply_for_me" and modes.may_send(s)
    modes.effective(s)
    err = capsys.readouterr().err
    assert err.count("autopilot is not built yet") == 1 and "applies to nothing" in err


def test_the_example_config_starts_in_assist(home):  # noqa: F811
    s = load_settings(home)
    assert modes.effective(s) == "assist" and not modes.may_send(s)


# ---------- assist: never sends, whoever asks ----------

def test_assist_server_refuses_submit_and_send_before_anything_runs(running, home):  # noqa: F811
    srv, calls, store = running
    key = store.by_status("scored")[0]["key"][:8]
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/action"
    good = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", "X-Jobagent-Token": srv.token}
    code, page = _req(srv.url)
    assert code == 200 and 'data-action="submit"' not in page and 'data-action="send"' not in page
    for action in ("submit", "send"):
        code, out = _req(url, json.dumps({"action": action, "id": key}).encode(), good)
        assert code == 403 and "assist" in json.loads(out)["error"]
    assert calls == []
    # Switched to apply_for_me, the same request reaches `jobagent apply ... --submit` (which checks again)
    _switch_on(home)
    srv.settings = load_settings(home)
    code, _ = _req(url, json.dumps({"action": "submit", "id": key}).encode(), good)
    assert code == 200 and calls == [["apply", key, "--submit"]]


def test_assist_autoapply_refuses_to_run(home):  # noqa: F811
    res = autoapply.run(None, None, load_settings(home), {}, {}, None, ask=lambda p: pytest.fail("no questions"))
    assert res.status == "stopped" and "assist" in res.detail


# ---------- Apply for me on fake pages ----------

TRUTH_BOX = "<label><input type=checkbox id=truth required> Ich bestätige, dass meine Angaben wahrheitsgemäß und vollständig sind. *</label>"


def _checked(page, box_id):
    return page.evaluate(f"() => !!(document.getElementById('{box_id}') || {{}}).checked")


def test_truth_box_is_ticked_when_every_answer_is_from_the_profile(pw, tmp_path, home):  # noqa: F811
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra=TRUTH_BOX))
    assert res.status == "submitted" and asked == []
    assert any("wahrheitsgemäß" in t for t in res.ticked)
    ctx.close()


def test_truth_box_stays_unticked_and_it_stops_when_a_required_field_was_skipped(pw, tmp_path, home):  # noqa: F811
    extra = "<label for=q>Lieblingsfarbe *</label><input id=q name=color required>" + TRUTH_BOX
    # [Enter] at the terminal question leaves it for the window; then "s" skips the job
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra=extra), answers=("", "s"))
    assert res.status == "stopped" and asked[0].startswith("Your answer") and "Lieblingsfarbe" in asked[1]
    assert len(asked) == 2
    assert not _checked(page, "truth") and "Vielen Dank" not in page.inner_text("body")
    assert not any("wahrheitsgemäß" in t for t in res.ticked)
    ctx.close()


def test_truth_box_stays_unticked_when_the_agent_guessed(pw, tmp_path, home):  # noqa: F811
    extra = ("<label for=src>Wie sind Sie auf uns aufmerksam geworden?</label><input id=src name=source>" + TRUTH_BOX)
    values = {"first_name": "Max", "last_name": "Mustermann", "email": "max@example.com", "source": "Online job board"}
    prof = home / "profile.yaml"   # no "source" of your own: the filler's default is a guess
    prof.write_text(prof.read_text(encoding="utf-8").replace('  source: "Online job board"\n', ""), encoding="utf-8")
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra=extra), answers=("s",), values=values)
    assert res.status == "stopped" and "guessed" in asked[0] and "Online job board" in asked[0]
    assert not _checked(page, "truth") and "Vielen Dank" not in page.inner_text("body")
    ctx.close()


def test_stops_on_a_page_in_a_language_without_guard_words(pw, tmp_path, home):  # noqa: F811
    html = ("<!DOCTYPE html><html lang='fr'><body><form onsubmit=\"event.preventDefault();document.title='SENT'\">"
            "<label for=fn>Prénom *</label><input id=fn required><label for=ln>Nom *</label><input id=ln required>"
            "<label><input type=checkbox id=opt required> J'accepte de recevoir des offres *</label>"
            "<button type=submit>Submit</button></form></body></html>")
    res, page, ctx, asked = _run(pw, tmp_path, home, html, answers=("s",))
    assert res.status == "stopped" and "'fr'" in asked[0] and len(asked) == 1
    assert page.title() != "SENT" and not _checked(page, "opt") and res.ticked == []
    ctx.close()


def test_a_letter_with_a_todo_is_refused_before_the_page_is_touched(pw, tmp_path, home):  # noqa: F811
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(), letter="Sehr geehrte [TODO: Name], ...")
    assert res.status == "stopped" and "TODO" in res.detail and asked == []
    assert page.input_value("#fn") == "" and "Vielen Dank" not in page.inner_text("body")
    ctx.close()


def test_a_file_the_form_does_not_take_stops_it(pw, tmp_path, home):  # noqa: F811
    cv = tmp_path / "CV.pdf"
    cv.write_bytes(b"%PDF cv")
    extra = "<label for=cv>Lebenslauf *</label><input type=file id=cv accept='.docx' required>"
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra=extra), answers=("s",), files={"cv_file": cv})
    assert res.status == "stopped" and "Lebenslauf" in asked[0] and res.files == []
    ctx.close()


def test_pure_rules_for_languages_and_file_types():
    assert language_of("de-DE", "") == "de" and language_of("en_GB", "") == "en" and language_of("fr", "") == "fr"
    assert language_of("", "Vorname Nachname E-Mail") == ""                    # a short form: no evidence
    assert language_of("", "nous vous votre leur avec pour dans chez sont " * 8) == "other"
    assert language_of("", "wir suchen dich und die Stelle ist in der Stadt " * 8) == ""
    pdf, docx = Path("CV.pdf"), Path("CV.docx")
    assert file_accepts("", pdf) and file_accepts(".pdf,.doc", pdf) and file_accepts("application/pdf", pdf)
    assert file_accepts("*/*", docx) and not file_accepts(".docx", pdf) and not file_accepts("image/*", pdf)


# ---------- the record, show and the card ----------

UPLOAD = "<label for=cv>Lebenslauf *</label><input type=file id=cv name=cv required>"


def _submit_end_to_end(pw, tmp_path, home, monkeypatch, html):  # noqa: F811
    """`jobagent apply <id> --submit` with the browser opening a local fake form."""
    from jobagent import browser, cli, liveness
    import jobagent.cli_apply as cli_apply

    _switch_on(home)
    s, store, row = _approved(home)
    store.update(row["key"], draft={"paragraphs": ["Hallo"], "cover_letter": "Sehr geehrte Damen und Herren, ..."})
    (home / "cv").mkdir(exist_ok=True)
    (home / "cv" / "CV.pdf").write_bytes(b"%PDF cv")
    letter = "Sehr geehrte Damen und Herren,\nich bewerbe mich.\nMit freundlichen Grüßen\nMax Mustermann"
    monkeypatch.setattr(cli_apply, "_letter_files", lambda s, r: (letter, None))
    monkeypatch.setattr(liveness, "check", lambda *a, **k: liveness.OPEN)

    def fake_assist(url, settings, files, ask=input, wait_first=False, values_extra=None, shots=None,
                    submit=False, letter=""):
        ctx, page = page_with(pw, tmp_path, html)
        values = browser.form_values(settings.profile)
        try:
            return autoapply.run(page, ctx, settings, files, values, shots, ask=lambda p: "s", letter=letter)
        finally:
            ctx.close()

    monkeypatch.setattr(browser, "assist", fake_assist)
    cli.main(["--home", str(home), "apply", row["key"][:8], "--submit"])
    return s, Store(s.db_path).get(row["key"]), letter


def test_the_record_has_every_typed_value_ticked_text_file_and_both_screenshots(pw, tmp_path, home, monkeypatch, capsys):  # noqa: F811
    from jobagent import cli
    s, row, letter = _submit_end_to_end(pw, tmp_path, home, monkeypatch, _form(extra=UPLOAD))
    assert row["status"] == "applied" and row["follow_up_at"]
    [rec] = records.load(s.data_dir, row["key"])
    typed = {f["label"].rstrip(" *"): f["value"] for f in rec["fields"]}
    assert typed["Vorname"] == "Max" and typed["Nachname"] == "Mustermann" and typed["E-Mail"] == "max@example.com"
    assert typed["Lebenslauf"] == "CV.pdf" and rec["files"] == ["CV.pdf"]
    at_submit = {f["label"].rstrip(" *"): f["value"] for f in rec["on_submit"]}
    assert at_submit["Vorname"] == "Max" and at_submit["Lebenslauf"] == "CV.pdf"
    assert at_submit["Ich habe die Datenschutzerklärung gelesen und willige ein."] == "ticked"
    assert "Newsletter abonnieren" not in at_submit
    assert rec["consents"] == ["Ich habe die Datenschutzerklärung gelesen und willige ein. *"]
    assert rec["letter"] == letter and rec["mode"] == "apply_for_me" and rec["status"] == "submitted"
    assert rec["urls"] and rec["urls"][0].startswith("file:")
    base = s.data_dir / "applications" / row["key"]
    for label in ("before_submit", "after_submit"):
        assert len(rec["screenshots"][label]) == 1 and (base / rec["screenshots"][label][0]).exists()
    # History, `jobagent show` and the card show it
    assert "record" in [e["note"] for e in Store(s.db_path).events(row["key"])][-1]
    capsys.readouterr()
    cli.main(["--home", str(home), "show", row["key"][:8]])
    shown = capsys.readouterr().out
    assert "Sent by the agent:" in shown and "Typed: Vorname * = Max" in shown and "Ticked: Ich habe" in shown
    assert "Screenshot before submit" in shown and "ich bewerbe mich" in shown
    assert "On the page at submit: Vorname * = Max" in shown
    from jobagent.digest import render_digest
    page = render_digest(Store(s.db_path), s.data_dir, token="t", auto=True)
    assert "<h2>Sent by the agent</h2>" in page and "Mustermann" in page and 'data-action="submit"' not in page.split(
        "<h2>Sent by the agent</h2>")[1]


def test_no_confirmation_page_means_not_confirmed(pw, tmp_path, home, monkeypatch):  # noqa: F811
    html = _form().replace("<h1>Vielen Dank für Ihre Bewerbung!</h1>", "<p>OK</p>")
    monkeypatch.setattr(autoapply, "outcome", lambda page, site, timeout=30.0, captcha_before=False: "unknown")
    s, row, _ = _submit_end_to_end(pw, tmp_path, home, monkeypatch, html)
    assert row["status"] == "not_confirmed" and row["applied_at"] and row["follow_up_at"]
    [rec] = records.load(s.data_dir, row["key"])
    assert rec["status"] == "unconfirmed"
    from jobagent.digest import render_card
    card = render_card(Store(s.db_path), s.data_dir, row["key"], auto=True)
    assert "Sent by the agent" in card and 'data-action="applied"' in card and 'data-action="submit"' not in card


def test_passwords_are_never_in_the_record(pw, tmp_path):  # noqa: F811
    from jobagent.browser import fill_page
    html = ("<form><label for=e>E-Mail</label><input id=e type=email><label for=p>Passwort</label>"
            "<input id=p type=password><label for=p2>Passwort wiederholen</label><input id=p2 type=password></form>")
    ctx, page = page_with(pw, tmp_path, html)
    typed = []
    fill_page(page, {"email": "max@example.com", "password": "secret-1"}, {}, typed=typed)
    assert typed == [{"label": "E-Mail", "key": "email", "value": "max@example.com"}]
    assert page.input_value("#p") == ""
    from jobagent.formcheck import field_values
    page.fill("#p", "secret-1")                       # as signing up does
    assert field_values(page) == [{"label": "E-Mail", "value": "max@example.com"}]
    ctx.close()


# ---------- never twice ----------

def test_a_job_already_applied_to_is_refused_unless_again(home, monkeypatch):  # noqa: F811
    from jobagent import browser, cli
    _switch_on(home)
    s, store, row = _approved(home)
    store.update(row["key"], apply_email="jobs@acme.de")
    store.set_status(row["key"], "applied", "by hand")
    monkeypatch.setattr(applying, "send_email", lambda msg: pytest.fail("must not send"))
    monkeypatch.setattr(browser, "assist", lambda *a, **k: pytest.fail("must not open the form"))
    for flag in ("--submit", "--send"):
        with pytest.raises(SystemExit, match="already applied.*--again"):
            cli.main(["--home", str(home), "apply", row["key"][:8], flag])


def test_same_company_and_title_within_six_months_is_a_duplicate(home):  # noqa: F811
    from jobagent.cli_apply import already_applied
    from jobagent.models import Job
    from jobagent import pipeline
    s, store, row = _approved(home)
    assert already_applied(store, row) == ""
    pipeline.store_jobs(store, [Job("stepstone", "z9", row["title"].upper() + " (w/m/d)", row["company"],
                                    "München", "https://x/z9", "copy")])
    other = [r for r in store.all() if r["source_id"] == "z9"][0]
    store.set_status(other["key"], "applied", "")
    assert "within the last 6 months" in already_applied(store, row)
    store.update(other["key"], applied_at="2020-01-01T10:00:00")
    assert already_applied(store, row) == ""
    store.update(other["key"], applied_at=now_iso())
    store.set_status(other["key"], "not_confirmed", "")
    assert already_applied(store, row)


SIGNUP = """<!DOCTYPE html><html><body><form onsubmit="event.preventDefault();document.title='CREATED'">
<label for=em>E-Mail</label><input id=em type=email>
<label for=p1>Passwort</label><input id=p1 type=password><label for=p2>Passwort wiederholen</label><input id=p2 type=password>
<label><input type=checkbox id=privacy required> Ich akzeptiere die Datenschutzerklärung *</label>
<label><input type=checkbox id=pool> Nehmen Sie mich in den Talentpool auf</label>
<button type=submit>Konto erstellen</button></form></body></html>"""


def test_apply_for_me_creates_the_account_without_asking(pw, tmp_path, monkeypatch, memvault):  # noqa: F811
    from jobagent import browser
    monkeypatch.setattr(browser, "wait_for_verification", lambda *a, **k: {})
    ctx, page = page_with(pw, tmp_path, SIGNUP)
    asked = []
    ticked = browser.handle_auth(page, ctx, {"email": "max@example.com", "name": "Max Mustermann"},
                                 ask=lambda p: asked.append(p) or "", auto=True)
    assert asked == [] and page.title() == "CREATED"
    assert ticked == ["Ich akzeptiere die Datenschutzerklärung *"] and not _checked(page, "pool")
    # The generated password was saved in the credential store before the form was sent
    saved = [v for v in memvault.values() if "max@example.com" in str(v)]
    assert saved and page.input_value("#p1") and page.input_value("#p1") == page.input_value("#p2")
    ctx.close()


def test_assist_still_asks_before_creating_an_account(pw, tmp_path, monkeypatch):  # noqa: F811
    from jobagent import browser
    monkeypatch.setattr(browser, "wait_for_verification", lambda *a, **k: pytest.fail("no account was wanted"))
    ctx, page = page_with(pw, tmp_path, SIGNUP)
    asked = []
    browser.handle_auth(page, ctx, {"email": "max@example.com"}, ask=lambda p: asked.append(p) or "n")
    assert "[y/N]" in asked[0] and page.title() != "CREATED" and not _checked(page, "privacy")
    ctx.close()


def test_the_old_auto_submit_line_is_updated_when_you_say_yes(home, capsys):  # noqa: F811
    from jobagent import modes as m
    cfg = home / "config.yaml"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("mode: assist", "auto_submit: true  # old key"),
                   encoding="utf-8")
    s = load_settings(home)
    assert m.upgrade_config(s, ask=lambda p: "n") is False and "auto_submit: true" in cfg.read_text(encoding="utf-8")
    assert m.upgrade_config(s, ask=lambda p: "") is True                     # [Y/n]: Enter is yes
    text = cfg.read_text(encoding="utf-8")
    import yaml
    assert "mode: apply_for_me  # old key" in text and "accept_required_consent" in text   # comments kept
    assert "auto_submit" not in yaml.safe_load(text)["applying"]
    assert m.configured(load_settings(home)) == m.APPLY_FOR_ME
    assert m.upgrade_config(load_settings(home), ask=lambda p: pytest.fail("asked again")) is False
