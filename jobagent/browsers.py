"""Which browser opens what.

- Your browser (`browser.yours` in config.yaml: brave, edge, chrome, firefox, or the path to the
  program; empty = the system's default browser) shows the pages you act on yourself: the app's own
  page, a job you apply to by hand, a job ad. It is your everyday browser with your sign-ins, and its
  own password manager fills in your saved passwords there. The agent never reads them: it only
  starts the browser with the address.
- The agent's window (`browser.channel`: msedge, chrome, chromium or brave) is a separate profile
  in data/, never your everyday profile, so the agent cannot reach your saved passwords, cookies or
  history. The passwords it needs come only from the OS credential store.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

# Playwright's own names for browsers it finds by itself
PLAYWRIGHT_CHANNELS = {"chromium", "chrome", "chrome-beta", "msedge", "msedge-beta", "msedge-dev"}
ALIASES = {"edge": "msedge", "microsoft edge": "msedge", "google chrome": "chrome", "brave browser": "brave"}

_WINDOWS = {   # relative to Program Files, Program Files (x86) and the user's AppData\Local
    "brave": ("BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
    "msedge": ("Microsoft", "Edge", "Application", "msedge.exe"),
    "chrome": ("Google", "Chrome", "Application", "chrome.exe"),
    "firefox": ("Mozilla Firefox", "firefox.exe"),
}
_MAC = {
    "brave": "Brave Browser.app/Contents/MacOS/Brave Browser",
    "msedge": "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "chrome": "Google Chrome.app/Contents/MacOS/Google Chrome",
    "firefox": "Firefox.app/Contents/MacOS/firefox",
}
_LINUX = {
    "brave": ["brave-browser", "brave-browser-stable", "brave"],
    "msedge": ["microsoft-edge", "microsoft-edge-stable"],
    "chrome": ["google-chrome", "google-chrome-stable"],
    "firefox": ["firefox"],
}


def normalize(name: str | None) -> str:
    name = (name or "").strip()
    return ALIASES.get(name.lower(), name.lower()) if name and not _looks_like_path(name) else name


def _looks_like_path(name: str) -> bool:
    return any(sep in name for sep in ("/", "\\")) or name.lower().endswith(".exe")


def find(name: str | None, platform: str | None = None, env: dict | None = None) -> str | None:
    """The program file of browser `name` (or `name` itself when it is the path of a program), else None."""
    name = normalize(name)
    if not name or name == "default":
        return None
    if _looks_like_path(name):
        return name if Path(name).is_file() else None
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if platform == "win32":
        rel = _WINDOWS.get(name)
        bases = [env.get(k) for k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        for base in filter(None, bases):
            if rel and Path(base).joinpath(*rel).is_file():
                return str(Path(base).joinpath(*rel))
        return None
    if platform == "darwin":
        rel = _MAC.get(name)
        for base in ("/Applications", str(Path.home() / "Applications")):
            if rel and (Path(base) / rel).is_file():
                return str(Path(base) / rel)
        return None
    for cmd in _LINUX.get(name, []):
        found = shutil.which(cmd)
        if found:
            return found
    return None


def open_in_yours(url: str, name: str | None = None, run=None, fallback=None) -> str:
    """Opens `url` (http or https only) in your browser. Returns what opened it ("" = the default browser).

    The address is the only thing passed; nothing is read back from the browser."""
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Not a web address, not opening it: {(url or '')[:80]!r}")
    run = run or subprocess.Popen
    program = find(name)
    if program:
        try:
            if sys.platform == "darwin" and ".app/" in program:
                run(["open", "-a", program.split(".app/")[0] + ".app", url])
            else:
                run([program, url])     # a list, never a shell: the address cannot become a command
            return program
        except OSError:
            pass
    if normalize(name) not in ("", "default"):
        print(f"{name} was not found on this computer, so your default browser opens instead "
              "(set browser.yours in config.yaml to the program's path if it is installed elsewhere).")
    (fallback or webbrowser.open)(url)
    return ""


def agent_launch(channel: str | None) -> dict:
    """Playwright launch settings for the agent's window: a Playwright channel or the program path.

    A browser that is not found falls back to Edge on Windows and Playwright's Chromium elsewhere."""
    channel = normalize(channel) or "msedge"
    if channel in PLAYWRIGHT_CHANNELS:
        return {} if channel == "chromium" else {"channel": channel}
    if channel == "firefox":
        print("The agent's window cannot be Firefox (it needs a Chromium browser); using Edge/Chromium instead.")
    else:
        program = find(channel)
        if program:
            return {"executable_path": program}
        print(f"{channel} was not found for the agent's window; using Edge/Chromium instead.")
    return {"channel": "msedge"} if sys.platform == "win32" else {}


def agent_profile(data_dir: Path, channel: str | None) -> Path:
    """The agent's own profile folder: one per browser, since profiles do not move between browsers."""
    channel = normalize(channel) or "msedge"
    if channel in PLAYWRIGHT_CHANNELS or channel == "firefox" or not find(channel):
        return Path(data_dir) / "browser-profile"
    tag = "custom" if _looks_like_path(channel) else channel
    return Path(data_dir) / f"browser-profile-{tag}"
