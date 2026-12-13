"""Clickable digest: a tiny web server on your own computer, only while you run it.

Safety, in order of the checks below:
- It listens on 127.0.0.1 only, so other devices on your network cannot reach it.
- A new random key is made each time it starts. The page gets it in its address and must send it
  with every button click; a request without the right key is refused.
- The Host and Origin headers must be this server's own address. Other websites open in your
  browser cannot click the buttons for you, and DNS-rebinding tricks are refused.
- The page can only name one of a few fixed actions and a job id from your database. It never
  sends a command line, and nothing it sends reaches a shell.
- It stops when you close the terminal or press Ctrl+C.
Applying still works as before: it saves email drafts or fills forms, and you send or submit.

Letters are written in the background (LetterQueue), so the page opens at once and fills in.
"""
from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .config import Settings
from .db import Store
from .digest import render_card, render_digest

log = logging.getLogger("jobagent.server")

ID = re.compile(r"^[0-9a-f]{6,16}$")
MARKS = {"interview", "offer", "rejected", "withdrawn"}

# action -> (jobagent arguments, needs a job id, runs in its own terminal window)
# Actions that ask questions or take long get their own window, so you can answer there.
ACTIONS: dict[str, tuple[list[str], bool, bool]] = {
    "approve": (["approve", "{id}"], True, False),
    "skip": (["skip", "{id}"], True, False),
    "edit": (["edit", "{id}"], True, False),
    "letter": (["letter", "{id}"], True, False),
    "apply": (["apply", "{id}", "--approve"], True, False),
    "open": (["apply", "{id}", "--open", "--approve"], True, False),
    "assist": (["apply", "{id}", "--assist", "--approve"], True, True),
    # Only offered when applying.auto_submit is on (cmd_apply checks it again)
    "submit": (["apply", "{id}", "--submit"], True, True),
    "send": (["apply", "{id}", "--send"], True, False),
    "tailor": (["cv", "tailor", "{id}"], True, True),
    "applied": (["mark", "{id}", "applied"], True, False),
    "mark": (["mark", "{id}", "{status}"], True, False),
    "followup": (["followup", "{id}"], True, False),
    "show": (["show", "{id}"], True, False),
    "status": (["status"], False, False),
    "run": (["run", "--no-open"], False, True),
}


def build_command(action: str, job_id: str = "", status: str = "") -> tuple[list[str], bool]:
    """Fixed argument list for an allowed action. Raises ValueError for anything else."""
    if action not in ACTIONS:
        raise ValueError("Unknown action")
    template, needs_id, own_window = ACTIONS[action]
    if needs_id and not ID.match(job_id or ""):
        raise ValueError("Bad job id")
    if action == "mark" and status not in MARKS:
        raise ValueError("Bad status")
    args = [a.replace("{id}", job_id).replace("{status}", status) for a in template]
    return args, own_window


class LetterQueue:
    """Writes cover letters one after another in a background thread while the page is open."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self.waiting: list[str] = []
        self.current = ""
        self.done: list[str] = []
        self.failed: dict[str, str] = {}
        self.stopped = ""
        self._thread: threading.Thread | None = None

    def add(self, keys: list[str]) -> int:
        with self._lock:
            new = [k for k in keys if k and k not in self.waiting and k != self.current and k not in self.done]
            self.waiting += new
            if new:
                self.stopped = ""
                for k in new:
                    self.failed.pop(k, None)
            if self.waiting and not (self._thread and self._thread.is_alive()):
                self._thread = threading.Thread(target=self._work, name="letters", daemon=True)
                self._thread.start()
        return len(new)

    def state(self) -> dict:
        with self._lock:
            return {"waiting": [k[:8] for k in self.waiting], "current": self.current[:8],
                    "done": [k[:8] for k in self.done], "failed": {k[:8]: v for k, v in self.failed.items()},
                    "stopped": self.stopped}

    def _work(self) -> None:
        from . import referral
        from .claude_code import ClaudeConnectionError
        from .llm import make_drafter
        from .pipeline import draft_one

        store = Store(self.settings.db_path)   # this thread's own database connection
        drafter = None
        refs = referral.load(self.settings.config)
        while True:
            with self._lock:
                if not self.waiting:
                    self.current = ""
                    return
                key = self.current = self.waiting.pop(0)
            try:
                row = store.get(key)
                if row and row["status"] in ("scored", "drafted") and not row.get("draft"):
                    drafter = drafter or make_drafter(self.settings)
                    draft_one(self.settings, store, drafter, refs, row)
                    with self._lock:
                        self.done.append(key)
                    print(f"  Letter ready: {row['title'][:60]} ({key[:8]})")
            except ClaudeConnectionError as exc:
                with self._lock:
                    self.stopped = str(exc).splitlines()[0][:300]
                    self.failed[key] = "Claude could not be reached"
                    self.waiting.clear()
                print(f"  Letter writing stopped: {exc}")
            except Exception as exc:  # one failed letter must not stop the others
                log.warning("Letter for %s failed: %s", key, exc)
                with self._lock:
                    self.failed[key] = str(exc)[:200]


class _Handler(BaseHTTPRequestHandler):
    server: "DigestServer"

    def log_message(self, fmt, *args):  # keep the terminal quiet
        log.debug(fmt, *args)

    # --- checks -----------------------------------------------------------------
    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.server.allowed_hosts

    def _origin_ok(self) -> bool:
        return self.headers.get("Origin", "") in self.server.allowed_origins

    def _token_ok(self, value: str | None) -> bool:
        return bool(value) and hmac.compare_digest(value, self.server.token)

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                         "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, data: dict) -> None:
        self._send(code, json.dumps(data).encode(), "application/json")

    # --- routes -----------------------------------------------------------------
    def do_GET(self):  # noqa: N802
        from urllib.parse import parse_qs, urlparse

        url = urlparse(self.path)
        if self._host_ok() and url.path == "/progress":
            if not self._token_ok(self.headers.get("X-Jobagent-Token")):
                return self._json(403, {"error": "Refused"})
            return self._json(200, self.server.letters.state())
        if self._host_ok() and url.path == "/card":
            if not self._token_ok(self.headers.get("X-Jobagent-Token")):
                return self._send(403, b"Refused", "text/plain")
            job_id = (parse_qs(url.query).get("id") or [""])[0]
            if not ID.match(job_id):
                return self._send(400, b"Bad job id", "text/plain")
            try:
                html = render_card(self.server._store(), self.server.settings.data_dir, job_id,
                                   auto=self.server.auto_submit)
            except SystemExit:
                html = ""
            return self._send(200 if html else 404, html.encode("utf-8"), "text/html; charset=utf-8")
        if not self._host_ok() or url.path != "/":
            return self._send(404, b"Not found", "text/plain")
        if not self._token_ok((parse_qs(url.query).get("t") or [""])[0]):
            return self._send(403, b"Open the address printed in your terminal.", "text/plain")
        html = self.server.page()
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

    def do_POST(self):  # noqa: N802
        if self.path != "/action" or not self._host_ok():
            return self._json(404, {"error": "Not found"})
        if not self._origin_ok() or not self._token_ok(self.headers.get("X-Jobagent-Token")):
            return self._json(403, {"error": "Refused"})
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            return self._json(415, {"error": "Refused"})
        try:
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            data = json.loads(self.rfile.read(length) or b"{}")
            if data.get("action") == "draft":   # handled here, in the background: no command at all
                return self._draft(str(data.get("id", "")))
            args, own_window = build_command(str(data.get("action", "")), str(data.get("id", "")),
                                             str(data.get("status", "")))
        except (ValueError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)})
        output = self.server.run(args, own_window)
        status = self.server.status_of(str(data.get("id", "")))
        self._json(200, {"output": output, "status": status})

    def _draft(self, job_id: str):
        if not ID.match(job_id):
            return self._json(400, {"error": "Bad job id"})
        try:
            row = self.server._store().get(job_id)
        except SystemExit:
            row = None
        if not row or row["status"] not in ("scored", "drafted"):
            return self._json(400, {"error": "No job with that id to write a letter for"})
        if row.get("draft"):
            return self._json(200, {"output": "This job already has a letter: open 'Cover letter draft' on its card.",
                                    "status": row["status"]})
        self.server.letters.add([row["key"]])
        return self._json(200, {"output": "Generating the motivation letter in the background (about a minute). "
                                          "It appears on this card when it is ready; you can keep working.",
                                "status": row["status"]})


class DigestServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, settings: Settings, port: int = 0):
        super().__init__(("127.0.0.1", port), _Handler)
        self.settings = settings
        self.token = secrets.token_urlsafe(32)
        real_port = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{real_port}", f"localhost:{real_port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}
        self.url = f"http://127.0.0.1:{real_port}/?t={self.token}"
        self._lock = threading.Lock()  # one action at a time: no clashing writes to the database
        self.letters = LetterQueue(settings)

    def _store(self) -> Store:
        return Store(self.settings.db_path)

    @property
    def auto_submit(self) -> bool:
        """"Apply for me" / "Send email" buttons only when applying.auto_submit is on in config.yaml."""
        return bool((self.settings.section("applying", default={}) or {}).get("auto_submit", False))

    def page(self) -> str:
        return render_digest(self._store(), self.settings.data_dir, None, token=self.token, auto=self.auto_submit)

    def status_of(self, job_id: str) -> str:
        if not ID.match(job_id or ""):
            return ""
        try:
            row = self._store().get(job_id)
        except SystemExit:
            return ""
        return row["status"] if row else ""

    def run(self, args: list[str], own_window: bool) -> str:
        cmd = [sys.executable, "-m", "jobagent.cli", "--home", str(self.settings.root), *args]
        shown = "jobagent " + " ".join(args)
        print(f"> {shown}")
        if own_window:
            return self._run_in_window(cmd, shown)
        with self._lock:
            try:
                done = subprocess.run(cmd, cwd=self.settings.root, capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=600, stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                return f"{shown} took too long and was stopped."
        out = (done.stdout + done.stderr).strip()
        print(out)
        return f"$ {shown}\n{out or 'Done.'}"

    def _run_in_window(self, cmd: list[str], shown: str) -> str:
        if sys.platform == "win32":
            # A new terminal window that stays open, so you can answer questions and read the result
            subprocess.Popen(["cmd.exe", "/k", *cmd], cwd=self.settings.root,
                             creationflags=subprocess.CREATE_NEW_CONSOLE)  # type: ignore[attr-defined]
            return f"$ {shown}\nOpened in a new terminal window. Answer there; press Refresh here when it is done."
        return f"Run this in a terminal: {shown}"


def serve(settings: Settings, port: int = 0, open_browser: bool = True, draft_keys: list[str] | None = None) -> None:
    server = DigestServer(settings, port)
    if draft_keys:
        server.letters.add(draft_keys)
        print(f"Writing letters for the best {len(draft_keys)} jobs in the background; the page shows them as they finish.")
    print("Your digest with buttons is open in the browser. Keep this window open while you use it.")
    print(f"If it did not open, paste this address: {server.url}")
    print("Press Ctrl+C here to close it.")
    if open_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nClosed. The buttons stop working until you run `jobagent serve` again.")
    finally:
        server.server_close()


def can_serve() -> bool:
    """Only when a person is at the terminal (not in the scheduled morning task)."""
    return sys.stdin is not None and sys.stdin.isatty() and sys.stdout.isatty()


__all__ = ["serve", "build_command", "DigestServer", "LetterQueue", "can_serve"]
