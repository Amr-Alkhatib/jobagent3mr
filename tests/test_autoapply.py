"""Closed-posting check, career-site rules, screenshots, and 'Apply for me' / 'Send email'."""
import json

import httpx
import pytest

from jobagent import apply as applying
from jobagent import autoapply, liveness, sites
from jobagent.browser import fill_page, match_field
from jobagent.config import load_settings
from jobagent.db import Store

from .test_browser import page_with, pw  # noqa: F401  (fixtures)
from .test_flow import SAMPLE, home  # noqa: F401  (fixture)


# ---------- closed postings ----------

def test_closed_signs_per_site():
    c = liveness.classify
    assert c("lever", 404, "https://jobs.lever.co/acme/1") == "closed"
    assert c("lever", 200, "https://jobs.lever.co/acme/1") == "open"
    assert c("lever", 429, "https://jobs.lever.co/acme/1") == "unclear"
    assert c("greenhouse", 200, "https://boards.greenhouse.io/acme?error=true") == "closed"
    assert c("ashby", 404, "x", "<title>Jobs</title>") == "closed" and c("ashby", 404, "x", "<title>Oops</title>") == "unclear"
    assert c("workable", 200, "https://apply.workable.com/oops") == "closed"
    assert c("workday", 403, "x", json.dumps({"errorCode": "S22"})) == "closed"
    assert c("workday", 403, "x", json.dumps({"errorCode": "S99"})) == "unclear"
    assert c("smartrecruiters", 404, "x") == "closed"


def test_which_postings_can_be_checked():
    assert liveness.plan("https://jobs.lever.co/acme/1") == ("lever", "https://jobs.lever.co/acme/1")
    assert liveness.plan("https://acme.wd3.myworkdayjobs.com/en-US/Ext/job/Heilbronn/Werkstudent_R1/apply") == (
        "workday", "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/Ext/job/Heilbronn/Werkstudent_R1")
    assert liveness.plan("https://jobs.smartrecruiters.com/BoschGroup/744000012345678-werkstudent") == (
        "smartrecruiters", "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings/744000012345678")
    assert liveness.plan("https://www.arbeitsagentur.de/jobsuche/jobdetail/1") is None
    assert liveness.plan("javascript:alert(1)//jobs.lever.co") is None


def _http(answers: dict):
    def handler(request):
        status = answers.get(str(request.url), 200)
        return httpx.Response(status, text="<title>x</title>")
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_closed_jobs_leave_the_digest(home, tmp_path):  # noqa: F811
    from jobagent import pipeline
    from jobagent.models import Job
    s = load_settings(home)
    store = Store(s.db_path)
    pipeline.store_jobs(store, [
        Job("lever", "a", "Werkstudent Data (m/w/d)", "Acme", "Heilbronn", "https://jobs.lever.co/acme/a",
            "Python, 15 Stunden pro Woche"),
        Job("lever", "b", "Werkstudent Python (m/w/d)", "Beta", "Heilbronn", "https://jobs.lever.co/beta/b",
            "Python, 15 Stunden pro Woche"),
    ])
    pipeline.filter_and_score(s, store)
    http = _http({"https://jobs.lever.co/acme/a": 404})
    assert liveness.sweep(store, s.data_dir, http=http) == (2, 1)
    assert [r["company"] for r in store.by_status("closed")] == ["Acme"]
    assert liveness.sweep(store, s.data_dir, http=http) == (0, 0)        # checked once a day, not every run
    assert liveness.check("https://jobs.lever.co/beta/b", _http({})) == "open"
    broken = httpx.Client(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x"))))
    assert liveness.check("https://jobs.lever.co/beta/b", broken) == "unclear"   # never raises


# ---------- career-site rules ----------

def test_site_rules_and_form_addresses():
    assert sites.for_url("https://acme.jobs.personio.de/job/1").name == "Personio"
    assert sites.for_url("https://evil-personio.de/job/1") is None
    assert sites.form_url("https://jobs.lever.co/acme/abc") == "https://jobs.lever.co/acme/abc/apply"
    assert sites.form_url("https://jobs.lever.co/acme/abc/apply") == "https://jobs.lever.co/acme/abc/apply"
    assert sites.form_url("https://acme.jobs.personio.de/job/1?language=de") == "https://acme.jobs.personio.de/job/1/apply?language=de"
    assert sites.form_url("https://jobs.ashbyhq.com/acme/u1") == "https://jobs.ashbyhq.com/acme/u1/application"
    assert sites.form_url("https://karriere.acme.de/job/1") == "https://karriere.acme.de/job/1"


def test_honeypots_and_autofill_uploads_are_left_alone():
    assert match_field({"label": "This input is for robots only, do not enter if you're human.", "name": "website"}) is None
    assert match_field({"label": "Autofill from resume", "type": "file"}) is None
    assert match_field({"label": "Resume/CV", "type": "file"}) == "cv_file"


PERSONIO_LIKE = """<!DOCTYPE html><html><body><form>
<span id=doc-label-cv>Lebenslauf</span>
<div aria-labelledby="doc-label-cv"><button type=button onclick="document.getElementById('h').click()">Datei hinzufügen</button></div>
<input type=file id=h style="display:none" onchange="document.title='GOT:'+this.files[0].name">
</form></body></html>"""


def test_cv_goes_through_the_sites_upload_button(pw, tmp_path):  # noqa: F811
    cv = tmp_path / "CV.pdf"
    cv.write_bytes(b"%PDF cv")
    ctx, page = page_with(pw, tmp_path, PERSONIO_LIKE)
    filled = fill_page(page, {}, {"cv_file": cv}, set(), site=sites.for_url("https://acme.jobs.personio.de/job/1"))
    assert page.title() == "GOT:CV.pdf" and any("Personio" in f for f in filled)
    ctx.close()


# ---------- Apply for me ----------

def test_only_required_privacy_boxes_are_ticked():
    tick = autoapply.consent_to_tick
    assert tick("Ich habe die Datenschutzerklärung gelesen und stimme der Verarbeitung meiner Daten zu. *", True)
    assert tick("I agree to the Terms and Conditions", True)
    assert tick("Ich bestätige, dass meine Angaben wahrheitsgemäß sind *", True)
    assert not tick("Ich habe die Datenschutzerklärung gelesen", False)                 # optional: never
    assert not tick("Nehmen Sie mich in den Talentpool auf (Datenschutz beachtet) *", True)
    assert not tick("Subscribe me to the newsletter and accept the privacy policy", True)
    assert not tick("Keep me informed about other positions (I consent)", True)
    assert not tick("Ich möchte über zukünftige Stellen informiert werden, Einwilligung *", True)


FORM = """<!DOCTYPE html><html><body><form id=f onsubmit="event.preventDefault();
  if(!document.getElementById('privacy').checked){document.title='NO-CONSENT';return;}
  document.body.innerHTML='<h1>Vielen Dank für Ihre Bewerbung!</h1>'+(document.getElementById('news').checked?'NEWS':'');">
<label for=fn>Vorname *</label><input id=fn name=firstName required>
<label for=ln>Nachname *</label><input id=ln name=lastName required>
<label for=em>E-Mail *</label><input id=em type=email name=email required>
{extra}
<label><input type=checkbox id=privacy required> Ich habe die Datenschutzerklärung gelesen und willige ein. *</label>
<label><input type=checkbox id=news> Newsletter abonnieren</label>
<button type=submit>Bewerbung absenden</button></form>{captcha}</body></html>"""


def _form(extra="", captcha=""):
    # str.format would trip over the braces in the page's own JavaScript.
    return FORM.replace("{extra}", extra).replace("{captcha}", captcha)


def _switch_on(home):  # noqa: F811
    cfg = home / "config.yaml"
    cfg.write_text(cfg.read_text().replace("mode: assist", "mode: apply_for_me"))


def _run(pw, tmp_path, home, html, answers=("",) * 5, name="f.html", files=None, letter="", values=None):  # noqa: F811
    _switch_on(home)
    asked = []
    it = iter(answers)
    ctx, page = page_with(pw, tmp_path, html, name)
    values = values or {"first_name": "Max", "last_name": "Mustermann", "email": "max@example.com"}
    res = autoapply.run(page, ctx, load_settings(home), files or {}, values, tmp_path / "shots",
                        ask=lambda p: asked.append(p) or next(it), letter=letter)
    return res, page, ctx, asked


def test_apply_for_me_fills_ticks_privacy_only_and_sends(pw, tmp_path, home):  # noqa: F811
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra="", captcha=""))
    assert res.status == "submitted" and "NEWS" not in page.inner_text("body")
    assert len(res.ticked) == 1 and "Datenschutz" in res.ticked[0]
    assert any(p.name.endswith("before-send.png") for p in res.shots) and all(p.exists() for p in res.shots)
    assert asked == []
    ctx.close()


def test_captcha_waits_for_you_and_is_never_clicked(pw, tmp_path, home):  # noqa: F811
    captcha = ("<div class='g-recaptcha' style='width:300px;height:80px;background:#eee' "
               "onclick=\"document.title='CAPTCHA-CLICKED'\">I'm not a robot</div>")
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra="", captcha=captcha))
    assert any("captcha" in p.lower() for p in asked)
    assert page.title() != "CAPTCHA-CLICKED" and res.status == "submitted"
    ctx.close()


def test_captcha_is_asked_once_per_page(pw, tmp_path, home):  # noqa: F811
    captcha = "<div class='h-captcha' style='width:300px;height:80px;background:#eee'>hCaptcha</div>"
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(captcha=captcha))
    assert sum("captcha" in p.lower() for p in asked) == 1 and res.status == "submitted"
    ctx.close()


def test_invisible_recaptcha_badge_and_sitekey_button_need_nothing_from_you(pw, tmp_path, home):  # noqa: F811
    badge = ("<div class='grecaptcha-badge' style='position:fixed;right:0;bottom:0;width:256px;height:60px'>"
             "<iframe src='about:blank?size=invisible' width=256 height=60></iframe></div>"
             "<div style='visibility:hidden;position:absolute;top:-10000px'>"
             "<iframe title='recaptcha challenge' width=400 height=580></iframe></div>")
    html = _form(captcha=badge).replace("<button type=submit>",
                                        "<button type=submit class=g-recaptcha data-sitekey=abc>")
    res, page, ctx, asked = _run(pw, tmp_path, home, html)
    assert asked == [] and res.status == "submitted"
    ctx.close()


def test_stops_when_a_required_field_stays_empty(pw, tmp_path, home):  # noqa: F811
    extra = "<label for=q>Lieblingsfarbe *</label><input id=q name=color required>"
    # [Enter] at the terminal question leaves the field for the window; then "q" skips the job
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra=extra, captcha=""), answers=("", "q"))
    assert res.status == "stopped" and asked[0].startswith("Your answer") and "Lieblingsfarbe" in asked[1]
    assert "Vielen Dank" not in page.inner_text("body")
    ctx.close()


def test_a_required_question_is_asked_in_the_terminal_and_remembered(pw, tmp_path, home, capsys):  # noqa: F811
    from jobagent import answers
    extra = ("<label for=q>Wie haben Sie von uns erfahren? *</label><input id=q name=source2 required>"
             "<label for=s>Führerschein *</label><select id=s required><option value=''>Bitte wählen</option>"
             "<option>Ja</option><option>Nein</option></select>"
             "<fieldset><legend>Reisebereitschaft *</legend><label><input type=radio name=r value=a required> Keine"
             "</label><label><input type=radio name=r value=b> Bis 25 %</label></fieldset>")
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra=extra, captcha=""),
                                 answers=("Messe", "y", "1", "y", "2", "n"))
    assert res.status == "submitted"
    out = capsys.readouterr().out
    assert "The form asks (required): Führerschein" in out and "1) Ja" in out and "2) Nein" in out
    assert "Bitte wählen" not in out
    sent = {f["label"]: f["value"] for f in res.fields if f["key"] == "your_answer"}
    assert sent == {"Wie haben Sie von uns erfahren? *": "Messe", "Führerschein *": "Ja", "Reisebereitschaft *": "Bis 25 %"}
    kept = answers.load(load_settings(home).data_dir)
    assert {v["answer"] for v in kept.values()} == {"Messe", "Ja"}            # "n": travel not kept
    ctx.close()
    # The next form with the same questions: the kept answers go in without asking, the other is asked
    res, page, ctx, asked = _run(pw, tmp_path, home, _form(extra=extra, captcha=""), answers=("1", "n"),
                                 name="g.html")
    assert res.status == "submitted" and len([a for a in asked if a.startswith("Your")]) == 1
    ctx.close()


STEPS = """<!DOCTYPE html><html><body><form onsubmit="event.preventDefault();document.body.innerHTML='Thank you for applying!'">
<div id=s1><label for=fn>First name *</label><input id=fn required>
<button type=button onclick="document.getElementById('s1').style.display='none';document.getElementById('s2').style.display='block'">Weiter</button></div>
<div id=s2 style="display:none"><label for=em>Email *</label><input id=em type=email>
<label><input type=checkbox required> I accept the privacy policy *</label>
<button type=submit>Submit application</button></div></form></body></html>"""


def test_multi_step_forms_go_on_with_next(pw, tmp_path, home):  # noqa: F811
    res, page, ctx, asked = _run(pw, tmp_path, home, STEPS)
    assert res.status == "submitted" and asked == []
    ctx.close()


def test_never_clicks_a_pay_button(pw, tmp_path, home):  # noqa: F811
    html = ("<!DOCTYPE html><html><body><form><label for=fn>Vorname</label><input id=fn><label for=ln>Nachname</label>"
            "<input id=ln><label for=em>E-Mail</label><input id=em type=email>"
            "<button type=submit onclick=\"document.title='PAID'\">Jetzt kostenpflichtig bestellen</button></form></body></html>")
    res, page, ctx, asked = _run(pw, tmp_path, home, html, answers=("q",))
    assert page.title() != "PAID" and res.status == "stopped"
    ctx.close()


# ---------- only in the apply_for_me mode ----------

def _approved(home):  # noqa: F811
    from jobagent import pipeline
    s = load_settings(home)
    store = Store(s.db_path)
    pipeline.store_jobs(store, SAMPLE)
    pipeline.filter_and_score(s, store)
    return s, store, store.by_status("scored")[0]


def test_assist_mode_refuses_submit_and_send_in_the_cli(home, monkeypatch):  # noqa: F811
    from jobagent import browser, cli
    _, store, row = _approved(home)
    store.update(row["key"], apply_email="jobs@acme.de")
    monkeypatch.setattr(applying, "send_email", lambda msg: pytest.fail("must not send"))
    monkeypatch.setattr(browser, "assist", lambda *a, **k: pytest.fail("must not open the form"))
    for flag in ("--submit", "--send"):
        with pytest.raises(SystemExit, match="assist"):
            cli.main(["--home", str(home), "apply", row["key"][:8], flag, "--approve", "--again"])


def test_send_email_sends_keeps_a_copy_and_marks_applied(home, monkeypatch):  # noqa: F811
    import smtplib

    from jobagent import cli, mailbox
    _switch_on(home)
    s, store, row = _approved(home)
    store.update(row["key"], apply_email="jobs@acme.de", draft={"paragraphs": ["Hallo"], "subject": "Bewerbung",
                                                                  "cover_letter": "Sehr geehrte Damen und Herren, ..."})
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            calls.append(("connect", host, port))
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def starttls(self, context=None):
            calls.append(("starttls",))
        def login(self, user, password):
            calls.append(("login", user))
        def send_message(self, msg):
            calls.append(("send", msg["To"]))

    class FakeImap:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def append(self, folder, flags, when, data):
            calls.append(("copy", folder))
            return "OK", [b""]

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mailbox, "settings", lambda: ("xmail.mwn.de", 993, "ab12cde", "pw"))
    monkeypatch.setattr(mailbox, "open_imap", lambda: FakeImap())
    monkeypatch.setattr(cli, "_letter_files", lambda s, r: ("Sehr geehrte Damen und Herren, ...", None))
    import jobagent.cli_apply as cli_apply
    monkeypatch.setattr(cli_apply, "_letter_files", lambda s, r: ("Sehr geehrte Damen und Herren, ...", None))
    cli.main(["--home", str(home), "apply", row["key"][:8], "--send"])
    assert ("connect", "postout.lrz.de", 587) in calls and ("starttls",) in calls and ("login", "ab12cde") in calls
    assert ("send", "jobs@acme.de") in calls and ("copy", '"Sent Items"') in calls
    after = Store(s.db_path).get(row["key"])
    assert after["status"] == "applied" and after["follow_up_at"]
    # The record keeps the full message as it was sent
    import email as email_lib
    from pathlib import Path

    from jobagent import records
    recs = records.load(s.data_dir, row["key"])
    assert [r["kind"] for r in recs] == ["email"] and recs[0]["to"] == "jobs@acme.de" and recs[0]["mode"] == "apply_for_me"
    from email import policy
    sent = email_lib.message_from_bytes(Path(recs[0]["_path"]).with_name(recs[0]["eml"]).read_bytes(),
                                        policy=policy.default)
    assert sent["To"] == "jobs@acme.de" and "Sehr geehrte Damen und Herren" in sent.get_body().get_content()
    assert "Message as sent" in "\n".join(records.lines(recs[0]))


def test_a_letter_with_gaps_is_never_sent(home, monkeypatch):  # noqa: F811
    from jobagent import cli
    import jobagent.cli_apply as cli_apply
    _switch_on(home)
    s, store, row = _approved(home)
    store.update(row["key"], apply_email="jobs@acme.de", draft={"paragraphs": ["x"], "cover_letter": "x"})
    monkeypatch.setattr(cli_apply, "_letter_files", lambda s, r: ("Sehr geehrte [TODO: Name], ...", None))
    monkeypatch.setattr(applying, "send_email", lambda msg: pytest.fail("must not send"))
    with pytest.raises(SystemExit, match="TODO"):
        cli.main(["--home", str(home), "apply", row["key"][:8], "--send"])


def test_page_offers_apply_for_me_only_when_switched_on(home):  # noqa: F811
    from jobagent.digest import render_digest
    s, store, _ = _approved(home)
    off = render_digest(store, s.data_dir, token="t")
    on = render_digest(store, s.data_dir, token="t", auto=True)
    assert 'data-action="submit"' not in off and ">Apply for me</button>" in on and 'data-action="submit"' in on
    from jobagent.digest import script_text
    assert "confirm(SENDS[action])" in script_text()        # the page asks before anything is sent


# A form built from web components, as SmartRecruiters (where SAP's job site sends you) builds it:
# every real <input>, <textarea>, box and <button> sits in an open shadow root, two levels deep for
# the text fields, and the button shows its host's text through a <slot>.
WEB_COMPONENTS = r"""<!DOCTYPE html><html><head><meta charset="utf-8"></head><body>
<script>
class XInput extends HTMLElement {
  connectedCallback() {
    const outer = this.attachShadow({mode: 'open'});
    const inner = document.createElement('x-field');
    inner.dataset.label = this.dataset.label; inner.dataset.id = this.id;
    inner.dataset.kind = this.dataset.kind || 'input';
    outer.appendChild(inner);
  }
}
class XField extends HTMLElement {
  connectedCallback() {
    const root = this.attachShadow({mode: 'open'});
    const tag = this.dataset.kind === 'textarea' ? 'textarea' : 'input';
    root.innerHTML = `<label for="${this.dataset.id}">${this.dataset.label}</label><${tag} id="${this.dataset.id}" required></${tag}>`;
  }
}
class XCheckbox extends HTMLElement {
  connectedCallback() {
    const root = this.attachShadow({mode: 'open'});
    root.innerHTML = `<label><input type="checkbox" id="cb" required> ${this.dataset.label}</label>`;
  }
}
class XButton extends HTMLElement {
  connectedCallback() {
    const root = this.attachShadow({mode: 'open'});
    root.innerHTML = '<button type="button"><slot></slot></button>';
    root.querySelector('button').addEventListener('click', () => {
      const val = (id) => { const host = document.getElementById(id);
        return host.shadowRoot.querySelector('x-field').shadowRoot.querySelector('input, textarea').value; };
      const ok = document.querySelector('x-checkbox').shadowRoot.querySelector('input').checked;
      if (!val('first-name') || !val('email') || !ok) { document.title = 'INVALID'; return; }
      document.title = 'SENT:' + val('first-name') + ':' + val('start');
      document.body.innerHTML = '<h1>Application submitted!</h1>';
    });
  }
}
customElements.define('x-input', XInput); customElements.define('x-field', XField);
customElements.define('x-checkbox', XCheckbox); customElements.define('x-button', XButton);
</script>
<form onsubmit="event.preventDefault()">
<x-input id="first-name" data-label="First name *"></x-input>
<x-input id="last-name" data-label="Last name *"></x-input>
<x-input id="email" data-label="Email *"></x-input>
<x-input id="start" data-label="Wann können Sie frühestens anfangen? *"></x-input>
<x-checkbox data-label="I agree to the privacy policy *"></x-checkbox>
<x-button>Submit</x-button>
</form></body></html>"""


def test_a_form_built_from_web_components_is_filled_ticked_and_sent(pw, tmp_path, home):  # noqa: F811
    res, page, ctx, asked = _run(pw, tmp_path, home, WEB_COMPONENTS, answers=("1. Januar 2027", "n"))
    assert res.status == "submitted", res.detail
    assert page.title() == "SENT:Max:1. Januar 2027"
    typed = {f["label"]: f["value"] for f in res.fields}
    assert typed["First name *"] == "Max" and typed["Email *"] == "max@example.com"
    assert typed["Wann können Sie frühestens anfangen? *"] == "1. Januar 2027"   # asked in the terminal
    assert asked[0].startswith("Your answer") and res.ticked == ["I agree to the privacy policy *"]
    ctx.close()


def test_the_same_form_inside_a_frame_works_too(pw, tmp_path, home):  # noqa: F811
    (tmp_path / "inner.html").write_text(WEB_COMPONENTS, encoding="utf-8")
    outer = "<!DOCTYPE html><html><body><h1>Working Student</h1><iframe src='inner.html' width=800 height=600></iframe></body></html>"
    res, page, ctx, asked = _run(pw, tmp_path, home, outer, answers=("sofort", "n"), name="outer.html")
    assert res.status == "submitted", res.detail
    assert any(f["value"] == "sofort" for f in res.fields) and res.ticked == ["I agree to the privacy policy *"]
    ctx.close()


SUGGEST = """<!DOCTYPE html><html><head><meta charset="utf-8"></head><body><form id=f onsubmit="event.preventDefault();
  if(document.getElementById('city').dataset.picked!=='1'){document.title='CITY-NOT-PICKED';return;}
  document.body.innerHTML='<h1>Application submitted!</h1>';">
<label for=fn>First name *</label><input id=fn required>
<label for=em>Email *</label><input id=em type=email required>
<label for=city>City *</label><input id=city role=combobox aria-autocomplete=list required
  oninput="const l=document.getElementById('list');l.innerHTML='';l.style.display='block';
    for(const c of ['Heilbronn-Böckingen, Germany','Heilbronn, Germany']){const li=document.createElement('li');
    li.setAttribute('role','option');li.textContent=c;li.onclick=()=>{const i=document.getElementById('city');
    i.value=c;i.dataset.picked='1';l.style.display='none';};l.appendChild(li);}">
<ul id=list role=listbox style="display:none"></ul>
<button type=submit>Submit</button></form></body></html>"""


def test_a_field_that_suggests_as_you_type_gets_a_suggestion_clicked(pw, tmp_path, home):  # noqa: F811
    values = {"first_name": "Max", "email": "max@example.com", "city": "Heilbronn"}
    res, page, ctx, asked = _run(pw, tmp_path, home, SUGGEST, values=values)
    assert res.status == "submitted", (res.detail, page.title())
    assert {f["label"]: f["value"] for f in res.fields}["City *"] == "Heilbronn, Germany"   # not Böckingen
    ctx.close()
