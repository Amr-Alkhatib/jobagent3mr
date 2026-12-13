"""The clickable digest server: only fixed actions, only from its own page, only with the key."""
import json
import threading
import urllib.error
import urllib.request

import pytest

from jobagent import pipeline, server
from jobagent.config import load_settings
from jobagent.db import Store

from .test_flow import SAMPLE, home  # noqa: F401  (fixture)


def test_only_fixed_actions_and_valid_ids():
    assert server.build_command("approve", "dc9db22f") == (["approve", "dc9db22f"], False)
    assert server.build_command("assist", "dc9db22f") == (["apply", "dc9db22f", "--assist", "--approve"], True)
    assert server.build_command("mark", "dc9db22f", "interview")[0] == ["mark", "dc9db22f", "interview"]
    for bad in [("approve", "x; del *"), ("approve", ""), ("approve", "../../etc"), ("rm", "dc9db22f"),
                ("mark", "dc9db22f", "applied && calc"), ("login", "")]:
        with pytest.raises(ValueError):
            server.build_command(*bad)


@pytest.fixture
def running(home):  # noqa: F811
    s = load_settings(home)
    store = Store(s.db_path)
    pipeline.store_jobs(store, SAMPLE)
    pipeline.filter_and_score(s, store)
    srv = server.DigestServer(s)
    calls = []
    srv.run = lambda args, own_window: calls.append(args) or "ok"  # no real subprocess in tests
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv, calls, store
    srv.shutdown()
    srv.server_close()


def _req(url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_page_needs_the_key_and_has_buttons(running):
    srv, _, _ = running
    base = srv.url.split("?")[0]
    assert _req(base)[0] == 403
    assert _req(base + "?t=wrong")[0] == 403
    code, html = _req(srv.url)
    assert code == 200 and 'data-action="assist"' in html and "Search for new jobs" in html
    assert 'rel="noreferrer noopener"' in html


def test_actions_need_key_origin_and_json(running):
    srv, calls, store = running
    key = store.by_status("scored")[0]["key"][:8]
    port = srv.server_address[1]
    url = f"http://127.0.0.1:{port}/action"
    body = json.dumps({"action": "approve", "id": key}).encode()
    good = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", "X-Jobagent-Token": srv.token}

    assert _req(url, body, {**good, "X-Jobagent-Token": "nope"})[0] == 403
    assert _req(url, body, {**good, "Origin": "https://evil.example"})[0] == 403
    assert _req(url, body, {k: v for k, v in good.items() if k != "Origin"})[0] == 403
    assert _req(url, body, {**good, "Content-Type": "text/plain"})[0] == 415
    assert _req(url, json.dumps({"action": "approve", "id": "x & calc"}).encode(), good)[0] == 400
    assert _req(url, b'{"action": "approve", "pad": "' + b"x" * 5000 + b'"}', good)[0] == 413
    assert calls == []

    code, out = _req(url, body, good)
    assert code == 200 and json.loads(out)["output"] == "ok"
    assert calls == [["approve", key]]


def test_wrong_host_header_is_refused(running):
    srv, _, _ = running
    req = urllib.request.Request(srv.url, headers={"Host": "attacker.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code == 404


def test_listens_on_localhost_only(running):
    srv, _, _ = running
    assert srv.server_address[0] == "127.0.0.1"


def test_page_lists_every_passed_job_with_filters(running):
    srv, _, store = running
    for i in range(30):   # many jobs, all listed
        from jobagent.models import Job
        store.upsert(Job("lever", f"x{i}", f"Working Student Data {i}", f"Firm{i}", "Heilbronn",
                         f"https://jobs.lever.co/x/{i}", "Python, 20 hours per week"))
    pipeline.filter_and_score(srv.settings, store)
    code, html = _req(srv.url)
    assert html.count('class="card" id=') == len(store.by_status("scored", "drafted")) >= 32
    assert "id='q'" in html and "/static/digest.js" in html and 'data-action="draft"' in html
    assert html.count(">Generate motivation letter</button>") == html.count('class="card" id=')   # one per job


def test_letters_are_written_in_the_background(running):
    import time
    srv, calls, store = running
    key = store.by_status("scored")[0]["key"]
    port = srv.server_address[1]
    good = {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}", "X-Jobagent-Token": srv.token}
    progress = f"http://127.0.0.1:{port}/progress"
    assert _req(progress)[0] == 403                                   # needs the key
    assert _req(progress, headers={"X-Jobagent-Token": "nope"})[0] == 403
    url = f"http://127.0.0.1:{port}/action"
    assert _req(url, json.dumps({"action": "draft", "id": "zz; calc"}).encode(), good)[0] == 400
    code, out = _req(url, json.dumps({"action": "draft", "id": key[:8]}).encode(), good)
    assert code == 200 and "background" in json.loads(out)["output"] and calls == []   # no command run
    for _ in range(50):
        state = json.loads(_req(progress, headers={"X-Jobagent-Token": srv.token})[1])
        if state["done"]:
            break
        time.sleep(0.1)
    assert state["done"] == [key[:8]] and not state["waiting"] and not state["current"]
    assert Store(srv.settings.db_path).get(key)["status"] == "drafted"
    # The finished card can be fetched on its own (to swap it in place), only with the key
    card = f"http://127.0.0.1:{port}/card?id={key[:8]}"
    assert _req(card)[0] == 403
    assert _req(f"http://127.0.0.1:{port}/card?id=zz;calc", headers={"X-Jobagent-Token": srv.token})[0] == 400
    code, html = _req(card, headers={"X-Jobagent-Token": srv.token})
    assert code == 200 and html.startswith("<div class=\"card\"") and "Letter ready" in html
    assert ">Generate motivation letter</button>" not in html
    # Asking again does not write a second letter
    code, out = _req(url, json.dumps({"action": "draft", "id": key[:8]}).encode(), good)
    assert code == 200 and "already has a letter" in json.loads(out)["output"]


def test_no_letters_are_written_unless_asked(running):
    srv, _, store = running
    assert pipeline.auto_letters(srv.settings) == 0
    assert pipeline.draft_candidates(srv.settings, store) == []
    assert pipeline.draft_top(srv.settings, store) == 0
    srv.settings.config["scoring"]["auto_letters"] = 1
    assert len(pipeline.draft_candidates(srv.settings, store)) == 1


def test_page_runs_no_inline_script(running):
    """The CSP allows scripts only from this server; the page has no inline script or handler."""
    import re
    srv, _, _ = running
    req = urllib.request.Request(srv.url)
    with urllib.request.urlopen(req, timeout=5) as r:
        csp = r.headers["Content-Security-Policy"]
        html = r.read().decode()
        assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "script-src 'self'" in csp and "unsafe-inline' ;" not in csp and "script-src 'unsafe-inline'" not in csp
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)              # every script has a src
    assert not re.search(r"\son[a-z]+=", html)                               # no onclick= / onchange=
    base = srv.url.split("?")[0]
    code, js = _req(base + "static/digest.js")
    assert code == 200 and "applyFilter" in js and "document.body.dataset.token" in js
    assert srv.token not in js                                                # the key is never in the file


def test_script_file_needs_this_servers_own_host(running):
    srv, _, _ = running
    port = srv.server_address[1]
    req = urllib.request.Request(f"http://127.0.0.1:{port}/static/digest.js", headers={"Host": f"evil.example:{port}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    assert code == 404


def test_buttons_work_from_the_script_file(running, tmp_path):
    """The page's buttons still reach the server with the key, now through the served script file."""
    sync = pytest.importorskip("playwright.sync_api")
    srv, calls, store = running
    with sync.sync_playwright() as p:
        browser = None
        for channel in ("msedge", "chrome", None):
            try:
                browser = p.chromium.launch(channel=channel, headless=True) if channel else p.chromium.launch(headless=True)
                break
            except Exception:
                continue
        if browser is None:
            pytest.skip("No local browser for this test")
        page = browser.new_page()
        errors = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(srv.url)
        key = store.by_status("scored")[0]["key"][:8]
        page.click(f'button[data-action="skip"][data-id="{key}"]')
        page.wait_for_function("document.getElementById('log').textContent.length > 0")
        page.fill("#q", "zzzz-no-such-job")
        assert "0 of" in page.inner_text("#count")
        browser.close()
    assert ["skip", key] in calls and not [e for e in errors if "Content Security Policy" in e]
