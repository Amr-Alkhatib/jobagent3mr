"""Claude through the Claude Code CLI on this computer.

Why: one sign-in (your Claude plan, remembered by Claude Code), and Claude Code
manages the Canva MCP server's OAuth sign-in and token refresh for us. Nothing
is stored by this tool.

Every call runs `claude -p` with:
- no built-in tools (`--tools ""`): Claude cannot read files or run commands;
- `--permission-mode dontAsk`: anything not explicitly allowed is denied;
- only the listed Canva tools (CANVA_TOOLS) when the caller asks for Canva, all MCP tools denied otherwise;
- `--no-session-persistence`, and the content passed on stdin (not on the command line).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

CANVA_NAME = "canva"
CANVA_URL = "https://mcp.canva.com/mcp"
# The only Canva tools the CV flow may use: find, read, copy, edit and export a design. Nothing that
# fetches from a URL, uploads, shares, publishes, comments or deletes (the job ad Claude reads is
# written by strangers, so it must not be able to reach anything else).
CANVA_TOOLS = ("search-designs", "resolve-shortlink", "read-design", "copy-design", "edit-design-v2",
               "get-export-formats", "export-design", "help")


def canva_allowed_tools() -> str:
    return ",".join(f"mcp__{CANVA_NAME}__{name}" for name in CANVA_TOOLS)


class ClaudeCodeError(RuntimeError):
    pass


class ClaudeConnectionError(ClaudeCodeError):
    """Claude Code is installed but cannot reach Claude: retrying the next job will not help."""


# Settings that change where Claude Code sends its requests
NETWORK_VARS = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY", "ANTHROPIC_BASE_URL",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "NODE_EXTRA_CA_CERTS")
# One-year sign-in token from `claude setup-token`, for unattended runs (Task Scheduler)
TOKEN_VAR = "CLAUDE_CODE_OAUTH_TOKEN"
# Set by a surrounding Claude Code session; a nested `claude -p` must not inherit them
SESSION_VARS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SSE_PORT")
_CONNECTION = re.compile(r"connection ?refused|econnrefused|unable to connect|enotfound|etimedout|"
                         r"econnreset|getaddrinfo|socket hang up|fetch failed", re.I)


def _env() -> dict[str, str]:
    """Your normal environment, minus what jobagent read from .env and minus the markers of a
    Claude Code session this might be running inside."""
    from .config import DOTENV_KEYS

    env = {k: v for k, v in os.environ.items() if k not in DOTENV_KEYS}
    for k in SESSION_VARS:
        env.pop(k, None)
    if not env.get(TOKEN_VAR):
        from . import vault
        token = vault.get(TOKEN_VAR)   # from `jobagent login claude --token`, kept in Credential Manager
        if token:
            env[TOKEN_VAR] = token
    return env


def has_token() -> bool:
    from . import vault
    return bool(vault.get(TOKEN_VAR))


def setup_token() -> bool:
    """Interactive: `claude setup-token` signs in in the browser and prints a one-year token for your
    Claude plan. You paste it once; it is kept in the OS credential store, not in any file."""
    from . import vault
    print("Opening the Claude sign-in in your browser. After you approve, Claude Code prints a token.")
    subprocess.call([find(), "setup-token"])
    return bool(vault.ask_and_store(TOKEN_VAR))


def _safe(value: str) -> str:
    """A proxy URL without any user name or password in it."""
    try:
        parts = urlsplit(value if "://" in value else f"http://{value}")
        if parts.username or parts.password:
            return f"{parts.scheme}://***@{parts.hostname}{':' + str(parts.port) if parts.port else ''}"
    except ValueError:
        return "(unreadable value)"
    return value


def _local_port_closed(value: str) -> bool:
    """True if the URL points at this computer and nothing is listening on that port."""
    try:
        parts = urlsplit(value if "://" in value else f"http://{value}")
        host, port = parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return False
    if host not in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return False
    try:
        with socket.create_connection(("127.0.0.1" if host == "0.0.0.0" else host, port), timeout=1):
            return False
    except OSError:
        return True


def network_report(home: Path | None = None) -> list[str]:
    """Where Claude Code's connection settings come from, with likely culprits first. No secrets."""
    from .config import DOTENV_KEYS

    found: list[tuple[str, str, str]] = []   # (name, value, where)
    for name, value in os.environ.items():
        if name.upper() in NETWORK_VARS and value:
            where = "jobagent's .env (not passed to Claude Code)" if name in DOTENV_KEYS else "your Windows environment variables"
            found.append((name, value, where))
    for settings in (".claude/settings.json", ".claude/settings.local.json"):
        path = (home or Path.home()) / settings
        try:
            env = (json.loads(path.read_text(encoding="utf-8")).get("env") or {}) if path.exists() else {}
        except (OSError, ValueError, AttributeError):
            env = {}
        for name, value in env.items() if isinstance(env, dict) else []:
            if name.upper() in NETWORK_VARS and value:
                found.append((name, str(value), f"Claude Code settings ({path})"))
    lines = []
    for name, value, where in found:
        note = ""
        if name.upper() != "NO_PROXY" and _local_port_closed(str(value)):
            note = "  <- points at this computer, but nothing is listening there. Likely the cause."
        lines.append(f"{name} = {_safe(str(value))}  (from {where}){note}")
    return lines


def find() -> str:
    exe = shutil.which("claude")
    if not exe:
        raise ClaudeCodeError(
            "Claude Code is not installed. In PowerShell run:  irm https://claude.ai/install.ps1 | iex\n"
            "then open a new terminal and run:  jobagent login claude"
        )
    return exe


def _run(args: list[str], env_extra: dict[str, str] | None = None, **kw) -> subprocess.CompletedProcess:
    if "input" not in kw:
        kw["stdin"] = subprocess.DEVNULL   # never wait for keyboard input that nobody can see
    return subprocess.run([find(), *args], capture_output=True, text=True, encoding="utf-8",
                          env={**_env(), **(env_extra or {})}, **kw)


def signed_in() -> bool:
    return _run(["auth", "status"]).returncode == 0


def sign_in() -> None:
    """Interactive: opens the browser for your Claude account. Claude Code remembers it."""
    subprocess.call([find(), "auth", "login"])


def canva_state() -> str:
    """'missing', 'needs_auth' or 'connected' for the Canva MCP server in Claude Code."""
    out = _run(["mcp", "list"]).stdout
    line = next((l for l in out.splitlines() if l.lower().startswith(f"{CANVA_NAME}:")), "")
    if not line:
        return "missing"
    return "connected" if "connected" in line.lower() and "not connected" not in line.lower() else "needs_auth"


def connect_canva() -> str:
    """Add Canva's official MCP server to Claude Code (user scope) and sign in to Canva once."""
    state = canva_state()
    if state == "missing":
        res = _run(["mcp", "add", "--transport", "http", "--scope", "user", CANVA_NAME, CANVA_URL])
        if res.returncode != 0:
            raise ClaudeCodeError(f"Could not add the Canva MCP server: {res.stderr.strip() or res.stdout.strip()}")
        state = canva_state()
    if state != "connected":
        print("Opening Canva in your browser: sign in and allow access. Claude Code keeps this sign-in.")
        subprocess.call([find(), "mcp", "login", CANVA_NAME])
        state = canva_state()
    return state


def ask(prompt: str, content: str, schema: dict, *, canva: bool = False, model: str = "opus",
        system: str = "", max_turns: int = 40, timeout: int = 900) -> dict:
    """One headless Claude Code run that must return JSON matching `schema`."""
    args = [
        "-p", prompt,
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--model", model,
        "--tools", "",
        "--permission-mode", "dontAsk",
        "--no-session-persistence",
        "--max-turns", str(max_turns if canva else 3),
    ]
    if canva:
        args += ["--allowedTools", canva_allowed_tools()]
    else:
        args += ["--disallowedTools", "mcp__*"]
    if system:
        args += ["--append-system-prompt", system]
    try:
        res = _run(args, input=content, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ClaudeCodeError("Claude took too long; try again") from exc
    try:
        result = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        _raise_if_offline(res.stderr or res.stdout)
        raise ClaudeCodeError(f"Claude Code failed: {(res.stderr or res.stdout).strip()[:500]}") from exc
    if result.get("is_error") or not result.get("structured_output"):
        _raise_if_offline(str(result.get("result")))
        raise ClaudeCodeError(f"Claude did not return a result ({result.get('subtype')}): {str(result.get('result'))[:300]}")
    return result["structured_output"]


def _raise_if_offline(text: str) -> None:
    if not _CONNECTION.search(text or ""):
        return
    hints = network_report()
    detail = ("\n  Settings that change Claude Code's connection:\n    " + "\n    ".join(hints)) if hints else ""
    raise ClaudeConnectionError(
        f"Claude Code could not connect to Claude ({(text or '').strip()[:160]}).{detail}\n"
        "  Check with:  claude -p \"Reply with OK\"   and   jobagent doctor"
    )


def reachability(timeout: float = 8) -> list[tuple[bool, str]]:
    """Can this computer reach Claude's servers at all? Checked from Python, without Claude Code."""
    import httpx

    out = []
    try:
        with socket.create_connection(("api.anthropic.com", 443), timeout=timeout):
            out.append((True, "Direct connection to api.anthropic.com:443 works"))
    except OSError as exc:
        out.append((False, f"Direct connection to api.anthropic.com:443 fails: {exc}"))
    try:
        # trust_env: uses the same proxy variables Claude Code sees (not the ones from .env)
        with httpx.Client(timeout=timeout, trust_env=True) as http:
            http.get("https://api.anthropic.com/")
        out.append((True, "HTTPS request to api.anthropic.com works (with your proxy settings)"))
    except httpx.HTTPError as exc:
        out.append((False, f"HTTPS request to api.anthropic.com fails (with your proxy settings): {exc}"))
    return out


def check_connection(timeout: int = 60) -> tuple[bool, str]:
    """One tiny request through Claude Code, as jobagent makes it, failing fast instead of retrying."""
    try:
        res = _run(["-p", "Reply with the single word OK.", "--output-format", "json", "--tools", "",
                    "--max-turns", "1", "--no-session-persistence"],
                   env_extra={"CLAUDE_CODE_MAX_RETRIES": "1", "API_TIMEOUT_MS": "30000"}, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, (f"no answer within {timeout} s. Run  claude -p \"Reply with OK\"  yourself to see "
                       "whether it shows an error or waits for something")
    try:
        result = json.loads(res.stdout)
    except json.JSONDecodeError:
        return False, (res.stderr or res.stdout).strip()[:300] or f"exit code {res.returncode}"
    if result.get("is_error"):
        return False, str(result.get("result"))[:300]
    return True, str(result.get("result", "")).strip()[:40]
