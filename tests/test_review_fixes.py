"""Review fixes that change results: language, hours, the German check, what the form filler types,
the drafts folder name, EDITOR with arguments and the shared source runner."""
from pathlib import Path

import pytest

from jobagent import pipeline
from jobagent.browser import form_values, match_field, pick_option
from jobagent.filters import apply_filters, hours_per_week, needs_fluent_german
from jobagent.mailbox import imap_utf7_decode, imap_utf7_encode
from jobagent.models import Job
from jobagent.scoring import score_job
from jobagent.textutil import detect_language


# ---------- language ----------

@pytest.mark.parametrize("text, lang", [
    ("Werkstudent (m/w/d) Softwareentwicklung", "de"),
    ("Werkstudent (m/w/d) Software Engineer", "de"),
    ("Studentische Hilfskraft Datenanalyse", "de"),
    ("Data Analyst", "de"),                                   # no evidence: German market, no English bonus
    ("Working Student Data Engineering (m/f/d)", "en"),
    ("We are looking for a working student to support our team.", "en"),
    ("Wir suchen eine:n Werkstudent:in für die Entwicklung und den Betrieb.", "de"),
])
def test_language_detection(text, lang):
    assert detect_language(text) == lang


def test_title_only_german_job_gets_no_english_bonus(rules, profile):
    job = Job("linkedin", "1", "Werkstudent (m/w/d) Softwareentwicklung", "ACME", "Heilbronn",
              "https://www.linkedin.com/jobs/view/1/", partial=True)
    sc = score_job(job, apply_filters(job, rules, profile), profile)
    lang = next(b for b in sc.breakdown if b["factor"] == "Language")
    assert sc.language == "de" and "Ad is in English" not in lang["detail"] and lang["points"] == 0


# ---------- hours ----------

@pytest.mark.parametrize("text, hours", [
    ("24h-Service für unsere Kunden", None),
    ("24h-Service für unsere Kunden, 20 Stunden pro Woche", 20),
    ("Vollzeit, 40 Stunden pro Woche. Nach 6 Stunden gibt es 30 Minuten Pause.", 40),
    ("40 Stunden pro Woche, nach 6 Stunden Pause", 40),
    ("120 hours of onboarding", None),
    ("120 hours of onboarding, then 15 hours per week", 15),
    ("Wir antworten innerhalb von 48 Stunden", None),
    ("8 Stunden am Tag, 16 Stunden pro Woche", 16),
    ("bis zu 20 Stunden", 20),
])
def test_hours_are_weekly_hours(text, hours):
    assert hours_per_week(text) == hours


# ---------- fluent German ----------

@pytest.mark.parametrize("text", [
    "Deutschkenntnisse: C1", "Deutsch (C1)", "sehr gute Englisch- und Deutschkenntnisse",
    "fluent in English and German", "Business fluent German and English", "Deutsch auf C1-Niveau",
])
def test_fluent_german_wordings(text):
    assert needs_fluent_german(text)


@pytest.mark.parametrize("text", [
    "Fließendes Deutsch ist nicht erforderlich.", "Fließend Deutsch von Vorteil",
    "German is a plus but not required. Fluent English.", "No fluent German needed",
    "Englisch fließend, Deutsch Grundkenntnisse", "Gute Deutschkenntnisse (B2)",
])
def test_optional_or_lower_german_is_not_a_demand(text):
    assert not needs_fluent_german(text)


# ---------- what the form filler types ----------

@pytest.mark.parametrize("label, key", [
    ("Country of citizenship", "nationality"), ("Herkunftsland", "nationality"),
    ("Staatsangehörigkeit", "nationality"), ("Country of birth", "nationality"),
    ("Place of birth", "birth_place"), ("Geburtsort", "birth_place"), ("Geburtsdatum", "birth_date"),
    ("Job title", "job_title"), ("Current position", "job_title"), ("Akademischer Titel", "academic_title"),
    ("Title", "salutation"), ("Anrede", "salutation"),
    ("Referral", "referral"), ("Who referred you?", "referral"), ("Mitarbeiterempfehlung", "referral"),
    ("How did you hear about us?", "source"), ("Bundesland", "region"), ("Land", "country"),
    ("Postal code", "postal_code"), ("Verification code", "verification_code"),
])
def test_fields_map_to_the_right_fact(label, key):
    assert match_field({"label": label, "type": "text"}) == key


def test_never_types_facts_that_need_your_own_answer(profile):
    profile = {**profile, "form_data": {"country": "Germany", "nationality": "x", "job_title": "Herr",
                                        "referral": "Online job board", "salutation": "Herr"}}
    v = form_values(profile)
    for key in ("nationality", "job_title", "referral", "birth_place", "academic_title", "region"):
        assert key not in v
    assert v["country"] == "Germany" and v["salutation"] == "Herr" and v["source"] == "Online job board"


def test_dropdown_picks_the_right_option():
    assert pick_option(["Bitte wählen", "0", "10", "20", "30"], "20") == "20"
    assert pick_option(["Bitte wählen", "0", "5", "10"], "20") is None              # "0" is not "20"
    assert pick_option(["-- select --", "bis 10 Stunden", "bis 20 Stunden"], "20") == "bis 20 Stunden"
    assert pick_option(["Deutschland", "Germany", "Österreich"], "Germany") == "Germany"
    assert pick_option(["Herr", "Frau", "Divers"], "Herr") == "Herr"
    assert pick_option(["Mr", "Ms"], "Herr") is None


# ---------- drafts folder, editor, sources ----------

def test_drafts_folder_names_with_umlauts():
    assert imap_utf7_encode("Entwürfe") == "Entw&APw-rfe"
    assert imap_utf7_encode("Drafts") == "Drafts" and imap_utf7_encode("Entw&APw-rfe") == "Entw&APw-rfe"
    assert imap_utf7_decode("Entw&APw-rfe") == "Entwürfe"
    assert imap_utf7_encode("Entwürfe").isascii()


def test_save_draft_uses_the_imap_name(monkeypatch):
    from email.message import EmailMessage

    from jobagent import apply as applying, mailbox
    appended = []

    class FakeImap:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def append(self, folder, flags, when, data):
            folder.encode("ascii")            # imaplib sends ASCII only: this must not raise
            appended.append(folder)
            return "OK", [b""]

    monkeypatch.setenv("IMAP_DRAFTS_FOLDER", "Entwürfe")
    monkeypatch.setattr(mailbox, "is_configured", lambda: True)
    monkeypatch.setattr(mailbox, "open_imap", lambda: FakeImap())
    msg = EmailMessage()
    msg.set_content("x")
    assert applying.save_draft(msg) == "Entwürfe" and appended == ['"Entw&APw-rfe"']


def test_editor_with_arguments(tmp_path):
    from jobagent.cli import editor_command
    letter = tmp_path / "letter.txt"
    assert editor_command("code --wait", letter) == ["code", "--wait", str(letter)]
    assert editor_command("notepad", letter) == ["notepad", str(letter)]
    exe = tmp_path / "My Editor" / "edit.exe"
    exe.parent.mkdir()
    exe.write_text("")
    assert editor_command(str(exe), letter) == [str(exe), str(letter)]          # path with a space


def test_company_feeds_use_the_shared_runner(home, monkeypatch, capsys):  # noqa: F811
    from jobagent.config import load_settings
    from jobagent.sources import careers
    s = load_settings(home)
    s.config["sources"].update({"greenhouse": ["acme"], "lever": ["beta"], "personio": []})
    for name in ("arbeitsagentur", "arbeitnow", "adzuna", "jooble", "smartrecruiters", "pinpoint", "email_alerts"):
        s.config["sources"][name] = {"enabled": False}

    def interrupted(ids, http):
        raise KeyboardInterrupt

    monkeypatch.setattr(careers, "greenhouse", interrupted)
    monkeypatch.setattr(careers, "lever", lambda ids, http: [Job("lever", "1", "Werkstudent", "Beta", "Heilbronn", "https://jobs.lever.co/beta/1")])
    monkeypatch.setattr("time.sleep", lambda s: None)
    jobs = pipeline.collect_all(s)                          # Ctrl+C skips Greenhouse, not the run
    out = capsys.readouterr().out
    assert "greenhouse" in out and "skipped (Ctrl+C)" in out
    assert "lever" in out and "1 jobs" in out and len(jobs) == 1
    assert "personio" not in out                            # empty list: not run at all


from .test_flow import home  # noqa: E402,F401  (fixture)
