"""End to end on sample data: store, dedupe, filter, score, draft (Claude mocked), digest, apply, track."""
import email
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml

from jobagent import apply as applying
from jobagent import cli, pipeline
from jobagent.config import load_settings
from jobagent.db import Store
from jobagent.models import Job

ROOT = Path(__file__).resolve().parents[1]

SAMPLE = [
    Job("arbeitsagentur", "a1", "Werkstudent Data Analytics (m/w/d)", "Acme GmbH", "Heilbronn",
        "https://www.arbeitsagentur.de/jobsuche/jobdetail/a1",
        "Wir suchen dich für 20 Stunden pro Woche. Python, SQL, pandas. Bewerbung an jobs@acme.de",
        posted_at=datetime.now() - timedelta(days=1), apply_email="jobs@acme.de"),
    # Same job via LinkedIn alert: must merge, not duplicate
    Job("linkedin", "999", "Werkstudent Data Analytics (w/m/d)", "ACME", "Heilbronn",
        "https://www.linkedin.com/jobs/view/999/", partial=True),
    Job("lever", "b2", "Working Student Machine Learning", "Beta", "Remote, Germany",
        "https://jobs.lever.co/beta/b2", "We need Python and machine learning, 16 hours per week.", remote=True),
    Job("arbeitnow", "c3", "Senior Backend Engineer", "Gamma", "Berlin", "https://x/c3", "Full-time 40 hours"),
    Job("adzuna", "d4", "Werkstudent Vertrieb", "Delta", "Hamburg", "https://x/d4", "20 Std. Vertrieb"),
]


class FakeDrafter:
    def __init__(self, *a, **k):
        pass

    def draft(self, job, score, language, partner=None):
        return {"explanation": f"Score {score.total} because of skills and location.",
                "company_name": job.company, "recipient_address": ["Heilbronn", "Germany"],
                "subject": f"Bewerbung als {job.title}", "salutation": "Sehr geehrte Damen und Herren,",
                "paragraphs": [f"Absatz eins zu {job.title}.", "Absatz zwei.", "Absatz drei.", "Absatz vier."],
                "closing": "Mit freundlichen Grüßen",
                "selected_projects": ["Emi"], "screening_answers": [{"question": "Start?", "answer": "Sofort"}],
                "missing_info": []}


@pytest.fixture
def home(tmp_path, monkeypatch):
    (tmp_path / "config.yaml").write_text((ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "profile.yaml").write_text((ROOT / "profile.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr("jobagent.llm.Drafter", FakeDrafter)
    monkeypatch.setattr("webbrowser.open", lambda *a, **k: True)
    # No real PDF rendering in the flow test (covered in test_documents)
    def fake_pdf(html, out, channel="msedge"):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF-1.4 fake")
        return out
    monkeypatch.setattr("jobagent.documents.html_to_pdf", fake_pdf)
    return tmp_path


def test_full_flow(home, monkeypatch, capsys):
    s = load_settings(home)
    store = Store(s.db_path)
    assert pipeline.store_jobs(store, SAMPLE) == 4  # LinkedIn copy merged
    merged = [r for r in store.all() if r["title"].startswith("Werkstudent Data")][0]
    assert "https://www.linkedin.com/jobs/view/999/" in merged["extra_urls"]

    kept, dropped = pipeline.filter_and_score(s, store)
    assert (kept, dropped) == (2, 2)
    assert pipeline.draft_top(s, store, limit=10) == 2

    monkeypatch.setattr(pipeline, "collect_all", lambda settings: [])
    cli.main(["--home", str(home), "digest", "--no-open"])
    digest = next((home / "data" / "digests").glob("*.html")).read_text(encoding="utf-8")
    assert "Werkstudent Data Analytics" in digest and "Machine Learning" in digest and "Senior" not in digest

    key = merged["key"][:8]
    with pytest.raises(SystemExit):  # cannot apply before approving
        cli.main(["--home", str(home), "apply", key])

    saved = {}
    monkeypatch.setattr(applying, "save_draft", lambda msg: saved.setdefault("msg", msg) and "Drafts")
    cli.main(["--home", str(home), "approve", key])
    cli.main(["--home", str(home), "apply", key])
    msg = saved["msg"]
    assert msg["To"] == "jobs@acme.de" and msg["Subject"].startswith("Bewerbung als")
    names = [p.get_filename() for p in msg.walk() if p.get_filename()]
    assert any(n.endswith("Cover_Letter_Max_Mustermann.pdf") for n in names)
    assert store.get(key)["status"] == "draft_saved"

    cli.main(["--home", str(home), "mark", key, "applied"])
    row = store.get(key)
    assert row["status"] == "applied"
    assert row["follow_up_at"] == (datetime.now() + timedelta(days=7)).date().isoformat()
    assert store.due_follow_ups() == []
    assert len(store.due_follow_ups((datetime.now() + timedelta(days=7)).date().isoformat())) == 1


def test_edited_letter_wins(home, monkeypatch):
    s = load_settings(home)
    store = Store(s.db_path)
    pipeline.store_jobs(store, SAMPLE[:1])
    pipeline.filter_and_score(s, store)
    pipeline.draft_top(s, store, limit=10)
    cli.main(["--home", str(home), "digest", "--no-open"])
    key = store.all()[0]["key"]
    edited = "Hallo Team,\n\nMein eigener Absatz.\n\nViele Grüße\nMax"
    (home / "data" / "applications" / key / "cover_letter.txt").write_text(edited, encoding="utf-8")
    saved = {}
    monkeypatch.setattr(applying, "save_draft", lambda msg: saved.setdefault("msg", msg) and "Drafts")
    cli.main(["--home", str(home), "approve", key[:8]])
    cli.main(["--home", str(home), "apply", key[:8]])
    assert saved["msg"].get_body(("plain",)).get_content().strip() == edited


def test_board_links_never_automated(home):
    from jobagent.browser import assist
    assert applying.is_board_link("https://www.linkedin.com/jobs/view/1/")
    assert applying.is_board_link("https://de.indeed.com/viewjob?jk=1")
    assert not applying.is_board_link("https://jobs.lever.co/acme/1")
    with pytest.raises(RuntimeError):
        assist("https://www.stepstone.de/x", load_settings(home), {})


def test_email_draft_has_cv(tmp_path):
    cv = tmp_path / "CV.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    msg = applying.build_email({"name": "A B", "email": "a@b.de"}, {"apply_email": "jobs@x.de"}, "Hallo", "Betreff", [cv])
    parsed = email.message_from_bytes(msg.as_bytes())
    assert [p.get_filename() for p in parsed.walk() if p.get_filename()] == ["CV.pdf"]


def test_private_files_are_gitignored():
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split()
    for entry in ("/.env", "/config.yaml", "/profile.yaml", "/cv/", "/data/"):
        assert entry in ignored


def test_gitignore_keeps_the_code_and_drops_private_files(tmp_path):
    """Ask git itself: private files are ignored, the shipped town list is not."""
    import shutil
    import subprocess
    if not shutil.which("git"):
        pytest.skip("git is not installed")
    shutil.copy(ROOT / ".gitignore", tmp_path / ".gitignore")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    def ignored(path: str) -> bool:
        return subprocess.run(["git", "check-ignore", "-q", path], cwd=tmp_path).returncode == 0

    for private in (".env", "config.yaml", "profile.yaml", "cv/CV.pdf", "data/jobs.db", "data/browser-profile/x"):
        assert ignored(private), private
    for shipped in ("jobagent/data/places_de.txt", "jobagent/data/__init__.py", "jobagent/geo.py",
                    "config.example.yaml", "profile.example.yaml", ".env.example"):
        assert not ignored(shipped), shipped


def test_no_secrets_in_code():
    import re
    code = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "jobagent").rglob("*.py"))
    assert not re.search(r"sk-ant-[A-Za-z0-9]", code)
    assert "alkhatib" not in code.lower()  # personal data lives only in git-ignored files


def test_drafting_stops_at_the_first_connection_error(home, monkeypatch, capsys):
    from jobagent.claude_code import ClaudeConnectionError
    calls = []

    class Offline(FakeDrafter):
        def draft(self, *a, **k):
            calls.append(1)
            raise ClaudeConnectionError("Claude Code could not connect to Claude (ECONNREFUSED).")

    monkeypatch.setattr("jobagent.llm.Drafter", Offline)
    s = load_settings(home)
    store = Store(s.db_path)
    pipeline.store_jobs(store, SAMPLE)
    pipeline.filter_and_score(s, store)
    assert pipeline.draft_top(s, store, limit=10) == 0 and len(calls) == 1
    assert "Stopped drafting after 0 of 2" in capsys.readouterr().out


def test_where_the_form_assistant_starts_and_which_buttons_show():
    from jobagent.apply import apply_target
    from jobagent.digest import _buttons
    li = {"key": "aaaaaaaa11", "title": "Werkstudent IT (m/w/d)", "company": "Rheinmetall", "status": "scored",
          "url": "https://www.linkedin.com/jobs/view/1/", "extra_urls": []}
    url, kind = apply_target(li)
    assert kind == "search" and url.startswith("https://duckduckgo.com/?q=Rheinmetall+Werkstudent+IT+Karriere")
    html = _buttons(li)
    assert "Find on company site and fill" in html and 'data-action="assist" data-id="aaaaaaaa"' in html and "Open ad" in html
    both = {**li, "extra_urls": ["https://www.arbeitsagentur.de/jobsuche/jobdetail/x",
                                 "https://jobs.smartrecruiters.com/BoschGroup/1"]}
    assert apply_target(both) == ("https://jobs.smartrecruiters.com/BoschGroup/1", "company")
    assert apply_target({**li, "url": "https://www.arbeitsagentur.de/jobsuche/jobdetail/x"})[1] == "ad"
    mail = {**li, "url": "https://careers.osapiens.com/en/postings/1", "apply_email": "jobs@acme.de", "draft": {"x": 1}}
    html = _buttons(mail)
    assert html.index("Save email draft") < html.index("Open and fill form") and "Write letter" not in html
    assert "disabled" not in html and "data-needs-approval" not in html


def test_apply_button_approves_on_click(home, capsys):
    s = load_settings(home)
    store = Store(s.db_path)
    pipeline.store_jobs(store, SAMPLE)
    pipeline.filter_and_score(s, store)
    row = next(r for r in store.by_status("scored") if not r.get("apply_email"))
    with pytest.raises(SystemExit):
        cli.main(["--home", str(home), "apply", row["key"][:8], "--open"])
    cli.main(["--home", str(home), "apply", row["key"][:8], "--open", "--approve"])
    assert Store(s.db_path).get(row["key"])["status"] == "opened"
