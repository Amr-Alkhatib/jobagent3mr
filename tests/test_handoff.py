"""A site that turns the agent's browser away: never worked around; the application is handed to you."""
import json

import pytest

from jobagent import apply as applying
from jobagent import autoapply, browser, handoff
from jobagent.config import load_settings
from jobagent.db import Store

from .test_autoapply import _approved, _switch_on  # noqa: F401
from .test_browser import page_with, pw  # noqa: F401  (fixtures)
from .test_flow import home  # noqa: F401  (fixture)

BLOCK = "<!DOCTYPE html><html><body><h1>Access temporarily restricted</h1><p>Please try again later.</p></body></html>"
SR = "https://jobs.smartrecruiters.com/SAPITBusinessSysteme/744000164962900"


def test_a_block_page_is_read_as_one_and_a_form_is_not(pw, tmp_path):  # noqa: F811
    ctx, page = page_with(pw, tmp_path, BLOCK)
    assert autoapply.blocked_page(page) == "Access temporarily restricted"
    page.set_content("<p>Access denied for minors.</p><input name=a><input name=b>")   # a form: not a block
    assert autoapply.blocked_page(page) == ""
    page.set_content("<h1>Zugriff vorübergehend eingeschränkt</h1>")
    assert autoapply.blocked_page(page)
    ctx.close()


def test_after_your_captcha_a_block_ends_the_run_and_nothing_is_tried_around_it(pw, tmp_path, home):  # noqa: F811
    _switch_on(home)
    html = ("<!DOCTYPE html><html><body><div class='g-recaptcha' style='width:300px;height:80px'>captcha</div>"
            "</body></html>")
    ctx, page = page_with(pw, tmp_path, html)
    asked = []

    def ask(prompt):   # you solve the captcha; the site answers with its block page
        asked.append(prompt)
        page.set_content(BLOCK)
        return ""
    res = autoapply.run(page, ctx, load_settings(home), {}, {"first_name": "Max"}, tmp_path / "shots", ask=ask)
    assert res.status == "blocked" and "Access temporarily restricted" in res.detail
    assert len(asked) == 1 and "captcha" in asked[0].lower()
    assert any(p.name.endswith("blocked.png") for p in res.shots)
    ctx.close()


def _sap_job(home):  # noqa: F811
    _switch_on(home)
    s, store, row = _approved(home)
    store.update(row["key"], url=SR, apply_email=None)
    return s, store, store.get(row["key"])


def test_apply_for_me_hands_a_blocked_site_to_you_and_remembers_it(home, monkeypatch, capsys):  # noqa: F811
    from jobagent import cli
    s, store, row = _sap_job(home)
    opened, shown = [], []
    monkeypatch.setattr(applying, "apply_target", lambda r: (SR, "company"))
    monkeypatch.setattr("jobagent.liveness.check", lambda url, *a, **k: "open")   # no network in tests
    monkeypatch.setattr("webbrowser.open", lambda url, *a, **k: opened.append(url) or True)
    monkeypatch.setattr(handoff, "open_path", lambda p: shown.append(p))
    monkeypatch.setattr("builtins.input", lambda p: "")
    monkeypatch.setattr(browser, "assist", lambda *a, **k: autoapply.Result(
        status="blocked", detail='The site turned the agent\'s browser away ("Access temporarily restricted").',
        urls=["https://jobs.smartrecruiters.com/oneclick-ui/company/SAPITBusinessSysteme/publication/x"]))
    cli.main(["--home", str(home), "apply", row["key"][:8], "--submit"])
    out = capsys.readouterr().out
    assert "Apply by hand" in out and "jobs.smartrecruiters.com account" in out
    assert opened == [SR] and len(shown) == 1
    sheet = (shown[0] / "for-the-form.txt").read_text(encoding="utf-8")
    assert f"Email: {s.profile['email']}" in sheet and "TODO" not in sheet
    assert Store(s.db_path).get(row["key"])["status"] == "opened"
    sites = json.loads((s.data_dir / "manual_sites.json").read_text(encoding="utf-8"))
    assert list(sites) == ["jobs.smartrecruiters.com"]
    # The next time: straight to you, the agent's browser is not opened again
    monkeypatch.setattr(browser, "assist", lambda *a, **k: pytest.fail("must not open the agent's browser"))
    store = Store(s.db_path)
    store.set_status(row["key"], "approved", "again")
    cli.main(["--home", str(home), "apply", row["key"][:8], "--submit"])
    assert opened == [SR, SR] and "turns the agent's browser away" in capsys.readouterr().out


def test_sites_lists_them_and_retry_lets_the_agent_try_again(home, capsys):  # noqa: F811
    from jobagent import cli
    s = load_settings(home)
    handoff.remember(s.data_dir, SR, "Access temporarily restricted")
    cli.main(["--home", str(home), "sites"])
    assert "jobs.smartrecruiters.com" in capsys.readouterr().out
    cli.main(["--home", str(home), "sites", "retry", "jobs.smartrecruiters.com"])
    assert handoff.by_hand(s.data_dir, SR) == ""


def _agent_window(monkeypatch, pw, pages):  # noqa: F811
    """The agent's window, served from `pages` ({url: html}) with no network."""
    import contextlib
    ctx = pw.new_context()
    ctx.route("**/*", lambda route: route.fulfill(body=pages.get(route.request.url, BLOCK), content_type="text/html"))
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: contextlib.nullcontext(None))
    monkeypatch.setattr(browser, "browser_context", lambda p, profile, channel: ctx)
    return ctx


def test_a_block_hands_over_at_once_without_waiting_for_enter(pw, tmp_path, home, monkeypatch):  # noqa: F811
    _switch_on(home)
    _agent_window(monkeypatch, pw, {})        # every page answers with the block page
    asked = []
    res = browser.assist("http://127.0.0.1:9/apply/1", load_settings(home), {},
                         ask=lambda p: asked.append(p) or "", wait_first=True, shots=tmp_path / "s", submit=True)
    assert res.status == "blocked" and "Access temporarily restricted" in res.detail
    assert len(asked) == 1 and "application form is open" in asked[0]     # no "press Enter to close" any more
    assert res.urls[-1] == "http://127.0.0.1:9/apply/1"


def test_a_remembered_site_goes_to_you_before_anything_is_filled(pw, tmp_path, home, monkeypatch):  # noqa: F811
    _switch_on(home)
    form = "<form><label for=f>Vorname</label><input id=f required><button>Bewerben</button></form>"
    _agent_window(monkeypatch, pw, {"http://127.0.0.1:9/apply/2": form})
    s = load_settings(home)
    handoff.remember(s.data_dir, "http://127.0.0.1:9/apply/1", "Access temporarily restricted")
    monkeypatch.setattr(autoapply, "run", lambda *a, **k: pytest.fail("must not fill a remembered site"))
    res = browser.assist("http://127.0.0.1:9/apply/2", s, {}, ask=lambda p: "", wait_first=True,
                         shots=tmp_path / "s", submit=True)
    assert res.status == "blocked" and "turned the agent's browser away before" in res.detail
