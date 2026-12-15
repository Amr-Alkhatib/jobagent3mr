"""Which browser opens what: your own (Brave, ...) for pages you act on, a separate profile for the agent."""
from pathlib import Path

import pytest

from jobagent import apply as applying
from jobagent import browsers
from jobagent.browser import DESCRIBE_JS

from .test_browser import page_with, pw  # noqa: F401  (fixtures)

BRAVE = "BraveSoftware/Brave-Browser/Application/brave.exe"


def _program(tmp_path, rel):
    f = tmp_path / Path(rel)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"")
    return f


def test_brave_is_found_where_windows_installs_it(tmp_path):
    exe = _program(tmp_path / "Local", BRAVE)
    env = {"PROGRAMFILES": str(tmp_path / "PF"), "LOCALAPPDATA": str(tmp_path / "Local")}
    assert browsers.find("brave", "win32", env) == str(exe)
    assert browsers.find("Brave Browser", "win32", env) == str(exe)
    assert browsers.find("edge", "win32", env) is None              # not installed in this fake
    assert browsers.find("", "win32", env) is None and browsers.find("default", "win32", env) is None
    assert browsers.find(str(exe)) == str(exe)                      # a path to the program works too
    assert browsers.find(str(tmp_path / "nope.exe")) is None


def test_your_browser_gets_only_the_address(monkeypatch, capsys):
    started, fallback = [], []
    monkeypatch.setattr(browsers, "find", lambda name, *a, **k: "C:/Brave/brave.exe" if name == "brave" else None)
    assert browsers.open_in_yours("https://jobs.sap.com/x", "brave", run=started.append,
                                  fallback=fallback.append) == "C:/Brave/brave.exe"
    assert started == [["C:/Brave/brave.exe", "https://jobs.sap.com/x"]] and not fallback
    for bad in ("javascript:alert(1)", "file:///C:/Windows/System32/calc.exe", "-flag", "https://"):
        with pytest.raises(ValueError):
            browsers.open_in_yours(bad, "brave", run=started.append, fallback=fallback.append)
    # Not installed: your default browser opens it, and it says why
    assert browsers.open_in_yours("https://x.de/a", "opera", run=started.append, fallback=fallback.append) == ""
    assert fallback == ["https://x.de/a"] and "opera was not found" in capsys.readouterr().out
    # The hand-off and "open the job" go through the same door
    monkeypatch.setattr("subprocess.Popen", started.append)
    applying.open_link("https://jobs.smartrecruiters.com/SAP/1", "brave")
    assert started[-1] == ["C:/Brave/brave.exe", "https://jobs.smartrecruiters.com/SAP/1"]


def test_the_agents_window_uses_its_own_profile_never_yours(tmp_path, monkeypatch):
    monkeypatch.setattr(browsers, "find", lambda name, *a, **k: "C:/Brave/brave.exe" if name == "brave" else None)
    assert browsers.agent_launch("msedge") == {"channel": "msedge"}
    assert browsers.agent_launch("edge") == {"channel": "msedge"}
    assert browsers.agent_launch("chromium") == {}
    assert browsers.agent_launch("brave") == {"executable_path": "C:/Brave/brave.exe"}
    assert browsers.agent_profile(tmp_path, "msedge") == tmp_path / "browser-profile"
    assert browsers.agent_profile(tmp_path, "brave") == tmp_path / "browser-profile-brave"
    monkeypatch.setattr(browsers, "find", lambda name, *a, **k: None)   # Brave missing: Edge/Chromium instead
    assert browsers.agent_launch("brave") in ({"channel": "msedge"}, {})
    assert browsers.agent_profile(tmp_path, "brave") == tmp_path / "browser-profile"


def test_a_password_field_is_never_read(pw, tmp_path):  # noqa: F811
    ctx, page = page_with(pw, tmp_path, '<label for="u">E-Mail</label><input id="u" value="me@x.de">'
                                        '<label for="p">Passwort</label><input id="p" type="password" value="s3cret!">')
    fields = page.evaluate(DESCRIBE_JS)
    assert [f["value"] for f in fields] == ["me@x.de", ""]
    assert "s3cret!" not in str(fields)
    ctx.close()
