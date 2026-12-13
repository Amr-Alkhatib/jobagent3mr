"""Claude Code + Canva wiring, with a fake `claude` executable (no real sign-in or Canva)."""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from jobagent import claude_code
from jobagent.config import load_settings

ROOT = Path(__file__).resolve().parents[1]

FAKE = r'''#!{python}
import json, os, sys
args = sys.argv[1:]
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
seen = {{k: os.environ.get(k) for k in ("FROM_DOTENV", "CLAUDECODE", "HTTPS_PROXY")}}
with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({{"args": args, "stdin": stdin, "env": seen}}) + "\n")
if args[:2] == ["auth", "status"]:
    sys.exit(int(os.environ.get("FAKE_AUTH_EXIT", "0")))
if args[:2] == ["mcp", "list"]:
    print(os.environ.get("FAKE_MCP_LIST", ""))
    sys.exit(0)
if args and args[0] == "-p" and "stream-json" in args:
    streams = json.loads(os.environ["FAKE_STREAMS"])
    counter = os.environ["FAKE_CLAUDE_LOG"] + ".n"
    n = int(open(counter).read()) if os.path.exists(counter) else 0
    open(counter, "w").write(str(n + 1))
    print(streams[min(n, len(streams) - 1)])
    sys.exit(0)
if args and args[0] == "-p":
    print(os.environ["FAKE_RESULT"])
    sys.exit(0)
sys.exit(0)
'''


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    if sys.platform == "win32":
        pytest.skip("fake `claude` script needs a POSIX shell; the real wiring is checked by `jobagent doctor`")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "claude"
    exe.write_text(FAKE.format(python=sys.executable), encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))

    def calls():
        return [json.loads(l) for l in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return calls


@pytest.fixture
def home(tmp_path):
    (tmp_path / "config.yaml").write_text((ROOT / "config.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "profile.yaml").write_text((ROOT / "profile.example.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    return tmp_path


def result(obj):
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "structured_output": obj})


def test_ask_is_locked_down(fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_RESULT", result({"ok": True}))
    assert claude_code.ask("do it", "BIG CV TEXT", {"type": "object"}) == {"ok": True}
    call = fake_claude()[-1]
    a = call["args"]
    assert a[a.index("--tools") + 1] == "" and a[a.index("--permission-mode") + 1] == "dontAsk"
    assert a[a.index("--disallowedTools") + 1] == "mcp__*" and "--allowedTools" not in a
    assert "--no-session-persistence" in a and call["stdin"] == "BIG CV TEXT"
    assert "BIG CV TEXT" not in " ".join(a)  # content goes via stdin, not the command line

    with pytest.raises(TypeError):     # no way to ask for Canva tools here: only the two CV runs get them
        claude_code.ask("do it", "x", {"type": "object"}, canva=True)


def test_canva_tool_lists_are_short_and_safe():
    for tools in (claude_code.CANVA_COPY_TOOLS, claude_code.CANVA_EDIT_TOOLS):
        allowed = claude_code.canva_allowed_tools(tools).split(",")
        assert "mcp__canva" not in allowed and all(t.startswith("mcp__canva__") for t in allowed)
        for risky in ("upload-asset-from-url", "import-design-from-url", "comment-on-design", "publish-brand-template",
                      "move-item-to-folder", "create-design"):
            assert f"mcp__canva__{risky}" not in allowed
    assert not hasattr(claude_code, "CANVA_TOOLS")      # the old copy+edit list in one run is gone


def test_connection_check_is_locked_down_too(fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_RESULT", json.dumps({"type": "result", "is_error": False, "result": "OK"}))
    assert claude_code.check_connection()[0]
    a = fake_claude()[-1]["args"]
    assert a[a.index("--tools") + 1] == "" and a[a.index("--permission-mode") + 1] == "dontAsk"
    assert a[a.index("--disallowedTools") + 1] == "mcp__*" and "--allowedTools" not in a


def test_ask_error(fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_RESULT", json.dumps({"subtype": "error_max_turns", "is_error": True}))
    with pytest.raises(claude_code.ClaudeCodeError):
        claude_code.ask("x", "y", {"type": "object"})


def test_canva_state(fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_MCP_LIST", "github: https://x (HTTP) - ✓ Connected")
    assert claude_code.canva_state() == "missing"
    monkeypatch.setenv("FAKE_MCP_LIST", "canva: https://mcp.canva.com/mcp (HTTP) - ⚠ Needs authentication")
    assert claude_code.canva_state() == "needs_auth"
    monkeypatch.setenv("FAKE_MCP_LIST", "canva: https://mcp.canva.com/mcp (HTTP) - ✓ Connected")
    assert claude_code.canva_state() == "connected"


def test_login_connects_canva(fake_claude, monkeypatch, home):
    from jobagent import cli
    monkeypatch.setenv("FAKE_MCP_LIST", "canva: https://mcp.canva.com/mcp (HTTP) - ✓ Connected")
    cli.main(["--home", str(home), "login", "claude"])
    cmds = [c["args"][:2] for c in fake_claude()]
    assert ["auth", "status"] in cmds and ["mcp", "list"] in cmds
    assert ["auth", "login"] not in cmds  # already signed in: no new sign-in


def test_decide_canva(home):
    from jobagent.cli_cv import decide_canva
    s = load_settings(home)
    assert decide_canva(s, None) is True                      # default true
    (home / "config.yaml").write_text((home / "config.yaml").read_text().replace("use_canva: true", "use_canva: false"))
    s = load_settings(home)
    assert decide_canva(s, "shorter please") is False          # off and not mentioned
    assert decide_canva(s, "redo it in Canva", ask=lambda p: "n") is True   # mentioned: used this time
    assert "use_canva: false" in (home / "config.yaml").read_text()
    assert decide_canva(s, "use canva", ask=lambda p: "y") is True
    assert "use_canva: true" in (home / "config.yaml").read_text()   # switched back on


def _stream(calls, out):
    """A stream-json transcript: each (tool, input, result) as a tool call and its result, then the result."""
    lines = []
    for i, (tool, inp, res) in enumerate(calls):
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": f"mcp__canva__{tool}", "input": inp}]}})
        lines.append({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"t{i}", "content": res}]}})
    lines.append({"type": "result", "subtype": "success", "is_error": False, "structured_output": out})
    return "\n".join(json.dumps(x) for x in lines)


def test_cv_polish_in_canva(fake_claude, monkeypatch, home, capsys):
    from jobagent import cli
    orig, copy, url = "DAGorig0001", "DAGcopy0002", "https://export.canva.com/x.pdf"
    copy_run = _stream([("search-designs", {"query": "CV"}, f"[{{'id': '{orig}'}}]"),
                        ("copy-design", {"design_id": orig}, f'{{"design_id": "{copy}"}}')],
                       {"source_design_id": orig, "source_design_title": "My CV", "copy_design_id": copy,
                        "copy_design_url": f"https://www.canva.com/design/{copy}/edit", "problems": []})
    edit_run = _stream([("read-design", {"design_id": copy, "open_transaction": True}, '{"transaction_id": "t1"}'),
                        ("edit-design-v2", {"transaction_id": "t1", "finalize": "commit"}, "ok"),
                        ("export-design", {"design_id": copy, "format": {"type": "pdf"}}, json.dumps({"url": url}))],
                       {"export_pdf_url": url, "changes": ["Fixed dates"], "suggestions_not_applied": [],
                        "problems": []})
    monkeypatch.setenv("FAKE_STREAMS", json.dumps([copy_run, edit_run]))
    got = {}

    def fake_download(url, out):
        got["url"] = url
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"%PDF")
        return out
    from jobagent import cli_cv
    monkeypatch.setattr(cli_cv, "_download", fake_download)
    cli.main(["--home", str(home), "cv", "polish", "--prompt", "keep it one page"])
    first, second = [c for c in fake_claude() if c["args"][:1] == ["-p"]][-2:]
    allowed = lambda c: c["args"][c["args"].index("--allowedTools") + 1].split(",")  # noqa: E731
    assert "mcp__canva__copy-design" in allowed(first) and "mcp__canva__export-design" not in allowed(first)
    assert "mcp__canva__export-design" in allowed(second) and "mcp__canva__search-designs" not in allowed(second)
    assert "--settings" not in first["args"]
    hook = json.loads(second["args"][second["args"].index("--settings") + 1])["hooks"]["PreToolUse"][0]
    assert hook["hooks"][0]["command"].endswith(f"jobagent.canva_guard {copy}")
    assert copy in second["stdin"] and orig not in second["stdin"] and "keep it one page" in second["stdin"]
    assert got["url"] == url
    assert "Fixed dates" in capsys.readouterr().out


def test_cv_flow_stops_when_the_edit_run_left_the_copy(fake_claude, monkeypatch, home, capsys):
    from jobagent import cli, cli_cv
    orig, copy, url = "DAGorig0001", "DAGcopy0002", "https://export.canva.com/x.pdf"
    copy_run = _stream([("copy-design", {"design_id": orig}, f'{{"design_id": "{copy}"}}')],
                       {"source_design_id": orig, "source_design_title": "My CV", "copy_design_id": copy,
                        "copy_design_url": "", "problems": []})
    edit_run = _stream([("export-design", {"design_id": orig, "format": {"type": "pdf"}}, json.dumps({"url": url}))],
                       {"export_pdf_url": url, "changes": [], "suggestions_not_applied": [], "problems": []})
    monkeypatch.setenv("FAKE_STREAMS", json.dumps([copy_run, edit_run]))
    monkeypatch.setattr(cli_cv, "_download", lambda url, out: pytest.fail("must not download"))
    with pytest.raises(SystemExit, match="Version history"):
        cli.main(["--home", str(home), "cv", "polish"])


def test_dotenv_and_session_markers_are_not_passed_to_claude(fake_claude, monkeypatch):
    from jobagent import config
    monkeypatch.setenv("FAKE_RESULT", result({"ok": True}))
    monkeypatch.setenv("FROM_DOTENV", "x")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")   # a real system setting stays
    monkeypatch.setattr(config, "DOTENV_KEYS", {"FROM_DOTENV"})
    claude_code.ask("x", "y", {"type": "object"})
    assert fake_claude()[-1]["env"] == {"FROM_DOTENV": None, "CLAUDECODE": None, "HTTPS_PROXY": "http://proxy.example:8080"}


def test_connection_refused_is_explained(fake_claude, monkeypatch, tmp_path):
    import socket
    for name in claude_code.NETWORK_VARS:   # start from a clean network setup
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    with socket.socket() as sock:          # a local port with nothing listening
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setenv("HTTPS_PROXY", f"http://user:secret@127.0.0.1:{port}")
    monkeypatch.setenv("FAKE_RESULT", json.dumps({
        "subtype": "success", "is_error": True,
        "result": "API Error: Connection refused - a firewall or proxy may be blocking it (ECONNREFUSED)"}))
    with pytest.raises(claude_code.ClaudeConnectionError) as err:
        claude_code.ask("x", "y", {"type": "object"})
    text = str(err.value)
    assert "HTTPS_PROXY" in text and "nothing is listening" in text and "secret" not in text
    assert 'claude -p "Reply with OK"' in text
    # Claude Code's own settings file is checked too
    monkeypatch.delenv("HTTPS_PROXY")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(
        json.dumps({"env": {"ANTHROPIC_BASE_URL": f"http://localhost:{port}"}}), encoding="utf-8")
    report = claude_code.network_report(tmp_path)
    assert len(report) == 1 and "ANTHROPIC_BASE_URL" in report[0] and "Likely the cause" in report[0]


def test_connection_check_never_waits_forever(fake_claude, monkeypatch):
    import subprocess
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", fake_run)
    ok, said = claude_code.check_connection(timeout=5)
    assert not ok and "no answer within 5 s" in said
    assert seen["stdin"] == subprocess.DEVNULL and seen["env"]["CLAUDE_CODE_MAX_RETRIES"] == "1"


def test_one_year_token_is_passed_from_the_credential_store(fake_claude, monkeypatch):
    from jobagent import vault
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setenv("FAKE_RESULT", result({"ok": True}))
    assert not claude_code.has_token() and "CLAUDE_CODE_OAUTH_TOKEN" not in claude_code._env()
    vault.put("CLAUDE_CODE_OAUTH_TOKEN", "tok-123")
    assert claude_code.has_token() and claude_code._env()["CLAUDE_CODE_OAUTH_TOKEN"] == "tok-123"


class _Resp:
    """A tiny stand-in for httpx's streamed response."""
    def __init__(self, status, body=b"", location=""):
        import httpx
        self.status_code, self.body = status, body
        self.headers = {"location": location} if location else {}
        self.is_redirect = status in (301, 302, 303, 307, 308)
        self.url = httpx.URL("https://export.canva.com/x")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            import httpx
            raise httpx.HTTPStatusError("bad", request=None, response=None)

    def iter_bytes(self):
        yield self.body


def _fake_http(monkeypatch, responses):
    import httpx
    seen = []

    class FakeClient:
        def __init__(self, **kw):
            assert kw.get("follow_redirects") is False      # every redirect is checked by hand
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def stream(self, method, url):
            seen.append(url)
            return responses[url]
    monkeypatch.setattr(httpx, "Client", FakeClient)
    return seen


def test_canva_export_must_be_a_real_pdf(monkeypatch, tmp_path, capsys):
    from jobagent import cli_cv as cli
    out = tmp_path / "CV_tailored.pdf"
    _fake_http(monkeypatch, {"https://export.canva.com/a": _Resp(200, b"<html>not a pdf</html>")})
    assert cli._download("https://export.canva.com/a", out) is None and not out.exists()
    assert "not a PDF" in capsys.readouterr().out

    _fake_http(monkeypatch, {"https://export.canva.com/b": _Resp(302, location="http://evil.example/x.pdf")})
    assert cli._download("https://export.canva.com/b", out) is None and not out.exists()   # no downgrade to http

    assert cli._download("http://export.canva.com/c", out) is None                          # https only

    seen = _fake_http(monkeypatch, {"https://export.canva.com/d": _Resp(302, location="https://cdn.canva.com/e.pdf"),
                                    "https://cdn.canva.com/e.pdf": _Resp(200, b"%PDF-1.7 real")})
    assert cli._download("https://export.canva.com/d", out) == out and out.read_bytes() == b"%PDF-1.7 real"
    assert seen == ["https://export.canva.com/d", "https://cdn.canva.com/e.pdf"]
