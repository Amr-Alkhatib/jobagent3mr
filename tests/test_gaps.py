"""Letter gaps: Apply for me fills them from your data, asks once, or rewrites them away; never invents."""
import pytest
import yaml

from jobagent import apply as applying
from jobagent import gaps
from jobagent.config import load_settings
from jobagent.db import Store
from jobagent.digest import letter_path
from jobagent.llm import Drafter as RealDrafter  # the home fixture swaps llm.Drafter for a fake

from .test_autoapply import _approved, _switch_on  # noqa: F401
from .test_flow import FakeDrafter, home  # noqa: F401  (fixture)

LETTER = "Sehr geehrte Damen und Herren,\n\n{body}\n\nMit freundlichen Grüßen\nMax Mustermann"


class GapDrafter(FakeDrafter):
    """Claude, mocked: rewrites as told by `rewrites` (a substring -> the new sentence) and flags `claims`."""
    rewrites: dict = {}
    claims: list = []
    calls: list = []

    def fix_gaps(self, items, language):
        GapDrafter.calls.append(("fix", items))
        out = []
        for item in items:
            new = next((v for k, v in GapDrafter.rewrites.items() if k in item["sentence"]), item["sentence"])
            out.append({"id": item["id"], "sentence": new})
        return out

    def check_claims(self, letter, ad):
        GapDrafter.calls.append(("check", letter))
        return [c for c in GapDrafter.claims if c["sentence"] in letter]


@pytest.fixture
def claude(monkeypatch):
    monkeypatch.setattr("jobagent.llm.Drafter", GapDrafter)
    GapDrafter.rewrites, GapDrafter.claims, GapDrafter.calls = {}, [], []
    return GapDrafter


def _no_questions(prompt):
    raise AssertionError(f"must not ask: {prompt}")


def _job_with_letter(home, body, description=None, index=0):  # noqa: F811
    s, store, row = _approved(home)
    row = store.by_status("scored")[index]
    if description is not None:
        store.update(row["key"], description=description)
    store.update(row["key"], draft={"paragraphs": ["x"], "subject": "Bewerbung", "cover_letter": "x"})
    path = letter_path(s.data_dir, row["key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(LETTER.format(body=body), encoding="utf-8")
    return s, store, store.get(row["key"]), path


def _without_fact(home, key):  # noqa: F811
    prof = home / "profile.yaml"
    data = prof.read_text(encoding="utf-8")
    prof.write_text("\n".join(line for line in data.splitlines() if not line.strip().startswith(f"{key}:")) + "\n",
                    encoding="utf-8")


# ---------- finding gaps ----------

def test_what_counts_as_a_gap():
    text = "A [TODO: Startdatum] b [...] c […] d TODO e [todo] f."
    assert [g.hint for g in gaps.find_gaps(text)] == ["Startdatum", "", "", "", ""]
    assert not gaps.has_gaps("I built a todo-list app.") and gaps.has_gaps("I start [TODO")
    assert applying.has_placeholders("Gehalt: [TODO: Gehalt]") and not applying.has_placeholders("Mein todo app.")
    text = "Ich studiere z. B. Mathematik im B.Sc. Wirtschaftsinformatik. Ab [TODO: Start] bin ich da!"
    assert gaps.gap_sentences(text) == ["Ab [TODO: Start] bin ich da!"]


# ---------- 1. filled from your data ----------

def test_a_gap_for_a_screening_fact_is_filled(home, claude):  # noqa: F811
    _switch_on(home)
    body = ("Ich bin ab dem [TODO: Startdatum] verfügbar. Zur Arbeitserlaubnis: [TODO: Arbeitserlaubnis]. "
            "Ich freue mich auf Ihre Antwort.")
    s, store, row, path = _job_with_letter(home, body)
    fixed = gaps.prepare(s, store, row, ask=_no_questions)
    text = path.read_text(encoding="utf-8")
    assert "ab dem 1. Januar 2027 verfügbar" in text and "EU citizen, no work permit needed" in text
    assert not gaps.has_gaps(text) and [c["how"] for c in fixed.changes] == [
        "filled from your earliest start date", "filled from your work permit"]
    assert not [c for c in claude.calls if c[0] == "fix"]          # no Claude needed to fill a known fact
    notes = [e["note"] for e in store.events(row["key"]) if e["status"] == "letter_fixed"]
    assert len(notes) == 2 and '"Ich bin ab dem [TODO: Startdatum] verfügbar."' in notes[0]
    assert '"Ich bin ab dem 1. Januar 2027 verfügbar."' in notes[0]


# ---------- 2. rewritten without a missing, non-essential fact ----------

def test_a_missing_non_essential_fact_gets_its_sentence_rewritten(home, claude):  # noqa: F811
    _switch_on(home)
    body = "Ich studiere im 3. Semester mit einem Notendurchschnitt von [TODO: Notendurchschnitt]. Danke."
    s, store, row, path = _job_with_letter(home, body)
    claude.rewrites = {"Notendurchschnitt": "Ich studiere im 3. Semester."}
    gaps.prepare(s, store, row, ask=_no_questions)
    [(_, items)] = [c for c in claude.calls if c[0] == "fix"]
    assert items[0]["action"] == "rewrite" and items[0]["missing"] == ["grade average"]
    text = path.read_text(encoding="utf-8")
    assert "Ich studiere im 3. Semester. Danke." in text and "Notendurchschnitt" not in text
    assert any(c[0] == "check" for c in claude.calls)                 # the changed letter was checked


# ---------- 3. asked once, saved, never asked again ----------

def test_a_fact_the_ad_asks_for_is_asked_once_saved_and_not_asked_again(home, claude):  # noqa: F811
    _switch_on(home)
    _without_fact(home, "salary_expectation")
    ad = "Werkstudent Data. Bitte senden Sie uns Ihre Gehaltsvorstellung und Ihren Lebenslauf."
    s, store, row, path = _job_with_letter(home, "Meine Gehaltsvorstellung: [TODO: Gehaltsvorstellung].", ad)
    asked = []
    gaps.prepare(s, store, row, ask=lambda p: asked.append(p) or "15 Euro pro Stunde")
    assert len(asked) == 1 and "salary expectation" in asked[0]
    assert "Meine Gehaltsvorstellung: 15 Euro pro Stunde." in path.read_text(encoding="utf-8")
    saved = yaml.safe_load((home / "profile.yaml").read_text(encoding="utf-8"))
    assert saved["screening_facts"]["salary_expectation"] == "15 Euro pro Stunde"
    assert "# Standard answers for screening questions" in (home / "profile.yaml").read_text(encoding="utf-8")
    # The next job: filled from the saved answer, no question (a fresh start reads profile.yaml again)
    s2, store2, row2, path2 = _job_with_letter(home, "Gehalt: [TODO: Gehaltsvorstellung].", ad, index=1)
    gaps.prepare(load_settings(home), store2, row2, ask=_no_questions)
    assert "Gehalt: 15 Euro pro Stunde." in path2.read_text(encoding="utf-8")


def test_a_skipped_question_is_not_asked_again_and_the_sentence_is_rewritten(home, claude):  # noqa: F811
    _switch_on(home)
    _without_fact(home, "salary_expectation")
    ad = "Bitte nennen Sie Ihre Gehaltsvorstellung."
    s, store, row, path = _job_with_letter(home, "Meine Gehaltsvorstellung: [TODO: Gehaltsvorstellung]. Danke.", ad)
    claude.rewrites = {"Gehaltsvorstellung": ""}
    asked = []
    gaps.prepare(s, store, row, ask=lambda p: asked.append(p) or "")
    assert len(asked) == 1 and "Gehaltsvorstellung" not in path.read_text(encoding="utf-8")
    s2, store2, row2, path2 = _job_with_letter(home, "Gehalt: [TODO: Gehaltsvorstellung]. Danke.", ad, index=1)
    gaps.prepare(load_settings(home), store2, row2, ask=_no_questions)
    assert "Gehalt" not in path2.read_text(encoding="utf-8")


# ---------- 4. never sent with a gap or a claim that is not yours ----------

def _terminal(answers, asked=None):
    """A terminal that types `answers` in order; after the last one there is no terminal (EOFError),
    as in a background run."""
    answers = list(answers)

    def ask(prompt):
        if asked is not None:
            asked.append(prompt)
        if not answers:
            raise EOFError
        return answers.pop(0)
    return ask


def _send(home, monkeypatch, row, answers=(), asked=None):  # noqa: F811
    """Send email with Apply for me; returns the messages sent (none: it stopped)."""
    from jobagent import cli
    store = Store(load_settings(home).db_path)
    store.update(row["key"], apply_email="jobs@acme.de")
    sent = []
    monkeypatch.setattr(applying, "send_email", lambda msg: sent.append(msg) or "smtp.example")
    monkeypatch.setattr("jobagent.cli_apply._letter_files",
                        lambda s, r: (letter_path(s.data_dir, r["key"]).read_text(encoding="utf-8"), None))
    monkeypatch.setattr("builtins.input", _terminal(answers, asked))
    cli.main(["--home", str(home), "apply", row["key"][:8], "--send", "--again"])
    return sent


def test_a_gap_claude_could_not_clear_is_never_sent(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Mein Ansprechpartner ist [TODO: Name]. Danke.")
    claude.rewrites = {"Ansprechpartner": "Mein Ansprechpartner ist [TODO: Name]."}
    with pytest.raises(SystemExit, match=r"(?s)still has a gap.*Ansprechpartner.*Apply for me on the job's card"):
        _send(home, monkeypatch, row)                                # no terminal to ask in
    assert "[TODO: Name]" in path.read_text(encoding="utf-8")       # the letter is left as it was


def test_a_number_that_is_not_in_your_data_is_never_sent(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Ich habe 17 Jahre Erfahrung mit Python. Danke.")
    with pytest.raises(SystemExit, match=r"(?s)number.*Ich habe 17 Jahre Erfahrung mit Python\."):
        _send(home, monkeypatch, row)


def test_a_claim_claude_finds_unsupported_is_never_sent(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Ich bin ab dem [TODO: Startdatum] da. Ich leite ein Team.")
    claude.claims = [{"sentence": "Ich leite ein Team.", "claim": "no team lead in the CV"}]
    with pytest.raises(SystemExit, match=r"(?s)do not support.*Ich leite ein Team\..*no team lead"):
        _send(home, monkeypatch, row)
    assert "[TODO: Startdatum]" in path.read_text(encoding="utf-8")


# ---------- a sentence that fails a check: a y/n question, then it goes on ----------

def test_no_to_an_unsupported_sentence_has_it_rewritten_and_sent(home, claude, monkeypatch):  # noqa: F811
    from jobagent import records
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Ich bin ab dem [TODO: Startdatum] da. Ich leite ein Team.")
    claude.claims = [{"sentence": "Ich leite ein Team.", "claim": "no team lead in the CV"}]
    claude.rewrites = {"Ich leite ein Team": "Ich arbeite gern im Team."}
    asked = []
    sent = _send(home, monkeypatch, row, ["n"], asked)
    assert asked == ["Is it true? [y/N] "]
    assert sent and "Ich arbeite gern im Team." in sent[0].get_body().get_content()
    assert "Ich leite ein Team" not in path.read_text(encoding="utf-8")
    assert [c[0] for c in claude.calls] == ["check", "fix", "check"]    # the rewrite is checked again
    [rec] = records.load(s.data_dir, row["key"])
    assert {"how": "rewritten without what you said is not true", "before": "Ich leite ein Team.",
            "after": "Ich arbeite gern im Team."} in rec["letter_changes"]


def test_yes_keeps_the_sentence_for_this_job_and_is_not_asked_again(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Ich bin ab dem [TODO: Startdatum] da. Ich leite ein Team.")
    claude.claims = [{"sentence": "Ich leite ein Team.", "claim": "no team lead in the CV"}]
    assert _send(home, monkeypatch, row, ["y", "n"])                     # true; not for every letter
    assert "Ich leite ein Team." in path.read_text(encoding="utf-8")
    events = [e["status"] for e in Store(s.db_path).events(row["key"])]
    assert "letter_confirmed" in events
    facts = yaml.safe_load((home / "profile.yaml").read_text(encoding="utf-8"))["screening_facts"]
    assert "note_1" not in facts                                         # not saved for other letters
    # A new gap makes Claude check the letter again: it flags the sentence, you said it is true, no question
    path.write_text(path.read_text(encoding="utf-8").replace("Ich leite", "Ab [TODO: Startdatum] geht es los. "
                                                             "Ich leite"), encoding="utf-8")
    calls = len(claude.calls)
    assert _send(home, monkeypatch, row, [])
    assert ("check" in [c[0] for c in claude.calls[calls:]]) and "Ich leite ein Team." in path.read_text(encoding="utf-8")


def test_yes_and_save_puts_the_fact_in_your_profile_for_every_letter(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    on_site = "Ich kann zweimal pro Woche im Büro in Walldorf sein und an den anderen Tagen remote arbeiten."
    s, store, row, path = _job_with_letter(home, f"Ich bin ab dem [TODO: Startdatum] da. {on_site}")
    claude.claims = [{"sentence": on_site, "claim": "commute not in the profile"}]
    assert _send(home, monkeypatch, row, ["y", "y"])
    facts = yaml.safe_load((home / "profile.yaml").read_text(encoding="utf-8"))["screening_facts"]
    assert facts["on_site"] == on_site                                   # saved under the fact it is about


def test_a_general_version_you_type_is_what_gets_saved(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Ich bin ab dem [TODO: Startdatum] da. Ich leite ein Team.")
    claude.claims = [{"sentence": "Ich leite ein Team.", "claim": "no team lead in the CV"}]
    assert _send(home, monkeypatch, row, ["y", "Ich habe ein Studententeam von 4 Leuten geleitet"])
    facts = yaml.safe_load((home / "profile.yaml").read_text(encoding="utf-8"))["screening_facts"]
    assert facts["note_1"] == "Ich habe ein Studententeam von 4 Leuten geleitet"


def test_a_number_you_say_is_right_is_kept(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Ich habe 17 Jahre Erfahrung mit Python. Danke.")
    asked = []
    assert _send(home, monkeypatch, row, ["y"], asked)
    assert asked == ["Is it right? [y/N] "]


def test_a_gap_left_over_is_filled_with_what_you_type(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Mein Ansprechpartner ist [TODO: Name]. Danke.")
    claude.rewrites = {"Ansprechpartner": "Mein Ansprechpartner ist [TODO: Name]."}
    sent = _send(home, monkeypatch, row, ["Frau Schmidt"])
    assert sent and "Mein Ansprechpartner ist Frau Schmidt." in path.read_text(encoding="utf-8")


# ---------- on-site days ----------

def test_your_on_site_rule_is_worded_in_by_claude_not_pasted(home, claude, monkeypatch):  # noqa: F811
    from jobagent import records
    _switch_on(home)
    s = load_settings(home)
    gaps.save_screening_fact(s, "on_site", "Ich kann bei jedem Unternehmen in Baden-Württemberg vor Ort sein.")
    s, store, row, path = _job_with_letter(home, "Ich bin [TODO: Präsenztage] im Büro.")
    claude.rewrites = {"Präsenztage": "Ich bin so oft wie nötig im Büro in Walldorf."}
    assert _send(home, monkeypatch, row, [])                             # nothing to ask
    fix = next(items for kind, items in claude.calls if kind == "fix")
    assert fix[0]["action"] == "fill_or_rewrite"
    [rec] = records.load(s.data_dir, row["key"])
    assert rec["letter_changes"][0]["how"] == "worded from your on-site days and commute"


def test_on_site_days_the_ad_requires_are_asked_once(home, claude, monkeypatch):  # noqa: F811
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Ich bin [TODO: Präsenztage] im Büro.",
                                           description="Du bist mindestens zweimal pro Woche vor Ort in Walldorf.")
    claude.rewrites = {"Präsenztage": "Ich bin zweimal pro Woche im Büro."}
    asked = []
    assert _send(home, monkeypatch, row, ["Ich kann überall in Baden-Württemberg vor Ort sein."], asked)
    assert asked[0].startswith("The ad asks for your on-site days and commute.")
    facts = yaml.safe_load((home / "profile.yaml").read_text(encoding="utf-8"))["screening_facts"]
    assert facts["on_site"] == "Ich kann überall in Baden-Württemberg vor Ort sein."


# ---------- assist never changes the letter ----------

def test_assist_still_stops_at_a_todo(home, claude, monkeypatch):  # noqa: F811
    from jobagent import cli, browser
    s, store, row, path = _job_with_letter(home, "Ich bin ab dem [TODO: Startdatum] verfügbar.")
    store.update(row["key"], apply_email="jobs@acme.de")
    monkeypatch.setattr(applying, "save_draft", lambda msg: pytest.fail("must not save a draft"))
    monkeypatch.setattr(browser, "assist", lambda *a, **k: pytest.fail("must not fill"))
    before = path.read_text(encoding="utf-8")
    for extra in ([], ["--assist"]):
        with pytest.raises(SystemExit, match=r"(?s)\[TODO\].*Ich bin ab dem \[TODO: Startdatum\] verfügbar\."):
            cli.main(["--home", str(home), "apply", row["key"][:8], "--approve", *extra])
    assert path.read_text(encoding="utf-8") == before and claude.calls == []


# ---------- 6. no letter yet: written first ----------

def test_send_email_writes_the_letter_first_when_there_is_none(home, claude, monkeypatch):  # noqa: F811
    from jobagent import cli, records
    _switch_on(home)
    s, store, row = _approved(home)
    store.update(row["key"], apply_email="jobs@acme.de")
    sent = []
    monkeypatch.setattr(applying, "send_email", lambda msg: sent.append(msg) or "smtp.example")
    monkeypatch.setattr("jobagent.cli_apply._letter_files",
                        lambda s, r: (letter_path(s.data_dir, r["key"]).read_text(encoding="utf-8")
                                      if letter_path(s.data_dir, r["key"]).exists()
                                      else (r.get("draft") or {}).get("cover_letter", ""), None))
    cli.main(["--home", str(home), "apply", row["key"][:8], "--send"])
    after = Store(s.db_path).get(row["key"])
    assert after["draft"]["paragraphs"] and sent and "Absatz eins" in sent[0].get_content()
    assert after["status"] == "applied" and records.load(s.data_dir, row["key"])


# ---------- the record and the history ----------

def test_the_record_keeps_every_changed_sentence(home, claude, monkeypatch):  # noqa: F811
    from jobagent import cli, records
    _switch_on(home)
    s, store, row, path = _job_with_letter(home, "Ich bin ab dem [TODO: Startdatum] verfügbar.")
    store.update(row["key"], apply_email="jobs@acme.de")
    monkeypatch.setattr(applying, "send_email", lambda msg: "smtp.example")
    monkeypatch.setattr("jobagent.cli_apply._letter_files",
                        lambda s, r: (letter_path(s.data_dir, r["key"]).read_text(encoding="utf-8"), None))
    cli.main(["--home", str(home), "apply", row["key"][:8], "--send"])
    [rec] = records.load(s.data_dir, row["key"])
    assert rec["letter_changes"] == [{"how": "filled from your earliest start date",
                                      "before": "Ich bin ab dem [TODO: Startdatum] verfügbar.",
                                      "after": "Ich bin ab dem 1. Januar 2027 verfügbar."}]
    assert "1. Januar 2027" in rec["letter"]
    assert any("Letter changed" in line for line in records.lines(rec))


# ---------- preventing gaps ----------

def test_the_drafting_prompt_has_your_screening_facts(home):  # noqa: F811
    from jobagent.models import Job
    from jobagent.scoring import Score
    s = load_settings(home)
    d = RealDrafter(s.profile, "CV text", backend="claude_code")
    seen = []
    d._ask = lambda user, schema, effort=None: seen.append(user) or {}
    d.draft(Job("x", "1", "Werkstudent", "Acme", "Heilbronn", "https://x/1", "Ad"), Score(50, [], "de"), "de")
    assert "<screening_facts>" in seen[0] and "EU citizen, no work permit needed" in seen[0]
    assert "available_from: '2027-01-01'" in seen[0] or "available_from: 2027-01-01" in seen[0]


def test_profile_gaps_lists_what_letters_needed_and_asks_in_one_go(home, claude, capsys):  # noqa: F811
    _without_fact(home, "salary_expectation")
    s, store, row, _ = _job_with_letter(home, "Gehalt: [TODO: Gehaltsvorstellung]. Note: [TODO: Notendurchschnitt].")
    _job_with_letter(home, "Mein Gehalt: [TODO: Gehaltsvorstellung].", index=1)
    answers = iter(["14 Euro pro Stunde", ""])
    saved = gaps.profile_gaps(load_settings(home), Store(s.db_path), ask=lambda p: next(answers))
    out = capsys.readouterr().out
    assert "salary expectation (needed by 2 letters)" in out and "grade average (needed by 1 letter)" in out
    assert saved == ["salary_expectation"]
    facts = yaml.safe_load((home / "profile.yaml").read_text(encoding="utf-8"))["screening_facts"]
    assert facts["salary_expectation"] == "14 Euro pro Stunde" and "gpa" not in facts


def test_saving_a_fact_keeps_the_rest_of_profile_yaml(home):  # noqa: F811
    s = load_settings(home)
    before = (home / "profile.yaml").read_text(encoding="utf-8")
    gaps.save_screening_fact(s, "work_permit", 'EU citizen: "no permit needed"')
    gaps.save_screening_fact(s, "start_date", "1 March 2027")
    after = (home / "profile.yaml").read_text(encoding="utf-8")
    data = yaml.safe_load(after)
    assert data["screening_facts"]["work_permit"] == 'EU citizen: "no permit needed"'
    assert data["screening_facts"]["start_date"] == "1 March 2027"
    assert data["skills"] == yaml.safe_load(before)["skills"] and after.count("#") == before.count("#")
    assert s.profile["screening_facts"]["start_date"] == "1 March 2027"
