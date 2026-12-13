"""Claude through the Claude Code CLI on this computer.

Why: one sign-in (your Claude plan, remembered by Claude Code), and Claude Code
manages the Canva MCP server's OAuth sign-in and token refresh for us. Nothing
is stored by this tool.

Every call runs `claude -p` with:
- no built-in tools (`--tools ""`): Claude cannot read files or run commands;
- `--permission-mode dontAsk`: anything not explicitly allowed is denied;
- all MCP tools denied, except the CV-in-Canva runs, which get only their own short list of Canva tools;
- for the CV in Canva, two separate runs (see llm.Drafter.canva_cv): one copies your design and never
  sees a job ad, the other edits only that copy, with a hook that blocks any other design;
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
# The CV flow never gets a Canva tool that fetches from a URL, uploads, shares, publishes, comments,
# moves or deletes. It runs twice, with different tools:
# 1. the copy run finds your CV design and copies it. It never sees a job ad.
CANVA_COPY_TOOLS = ("search-designs", "resolve-shortlink", "copy-design", "help")
# 2. the edit run reads, edits and exports the copy. It sees the job ad (written by strangers), but it
#    has no way to find any other design (no search), and is never told your original's ID.
CANVA_EDIT_TOOLS = ("read-design", "edit-design-v2", "get-export-formats", "export-design", "help")
DESIGN_ID = re.compile(r"^D[A-Za-z0-9_-]{10}$")


def canva_allowed_tools(names: tuple[str, ...]) -> str:
    return ",".join(f"mcp__{CANVA_NAME}__{name}" for name in names)


def guard_settings(design_id: str) -> str:
    """Claude Code settings for the edit run: before every Canva call, `python -m jobagent.canva_guard`
    checks it, and a call that names any design but `design_id` is blocked (exit code 2)."""
    import sys

    if not DESIGN_ID.match(design_id or ""):
        raise ClaudeCodeError(f"Not a Canva design ID: {design_id!r}")
    python = Path(sys.executable).as_posix()
    python = f'"{python}"' if " " in python else python
    command = f"{python} -m jobagent.canva_guard {design_id}"
    return json.dumps({"hooks": {"PreToolUse": [
        {"matcher": f"mcp__{CANVA_NAME}__.*", "hooks": [{"type": "command", "command": command, "timeout": 30}]},
    ]}})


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


def _args(prompt: str, schema: dict, model: str, system: str, max_turns: int, tools: tuple[str, ...] | None,
          stream: bool = False, settings: str = "") -> list[str]:
    args = [
        "-p", prompt,
        "--output-format", "stream-json" if stream else "json",
        "--json-schema", json.dumps(schema),
        "--model", model,
        "--tools", "",
        "--permission-mode", "dontAsk",
        "--no-session-persistence",
        "--max-turns", str(max_turns if tools else 3),
    ]
    if stream:
        args += ["--verbose"]   # stream-json in print mode needs it; it lists every tool call
    if tools:
        args += ["--allowedTools", canva_allowed_tools(tools)]
    else:
        args += ["--disallowedTools", "mcp__*"]
    if settings:
        args += ["--settings", settings]
    if system:
        args += ["--append-system-prompt", system]
    return args


def _final(result: dict | None, raw: str) -> dict:
    if result is None:
        _raise_if_offline(raw)
        raise ClaudeCodeError(f"Claude Code failed: {raw.strip()[:500]}")
    if result.get("is_error") or not result.get("structured_output"):
        _raise_if_offline(str(result.get("result")))
        raise ClaudeCodeError(f"Claude did not return a result ({result.get('subtype')}): {str(result.get('result'))[:300]}")
    return result["structured_output"]


def _call(args: list[str], content: str, timeout: int) -> subprocess.CompletedProcess:
    try:
        return _run(args, input=content, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ClaudeCodeError("Claude took too long; try again") from exc


def ask(prompt: str, content: str, schema: dict, *, model: str = "opus",
        system: str = "", max_turns: int = 40, timeout: int = 900) -> dict:
    """One headless Claude Code run that must return JSON matching `schema`. No tools at all: Canva
    work goes through ask_traced with one run's own tool list (see llm.Drafter.canva_cv)."""
    res = _call(_args(prompt, schema, model, system, max_turns, None), content, timeout)
    try:
        result = json.loads(res.stdout)
    except json.JSONDecodeError:
        result = None
    return _final(result, res.stderr or res.stdout)


def parse_stream(stdout: str) -> tuple[dict | None, list[dict]]:
    """A stream-json transcript -> (the final result, every tool call Claude made, in order, each
    {name, input, result, is_error}). The calls are what really ran, not what Claude says it did."""
    final, calls, by_id = None, [], {}
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        if kind == "result":
            final = event
            continue
        if kind not in ("assistant", "user"):
            continue
        for block in (event.get("message") or {}).get("content") or []:
            if not isinstance(block, dict):
                continue
            if kind == "assistant" and block.get("type") == "tool_use":
                call = {"name": str(block.get("name") or ""), "input": block.get("input") or {},
                        "result": "", "is_error": False}
                calls.append(call)
                by_id[block.get("id")] = call
            elif kind == "user" and block.get("type") == "tool_result" and block.get("tool_use_id") in by_id:
                body = block.get("content")
                text = body if isinstance(body, str) else " ".join(
                    str(x.get("text") or "") for x in body or [] if isinstance(x, dict))
                call = by_id[block.get("tool_use_id")]
                call["result"] += text
                call["is_error"] = call["is_error"] or bool(block.get("is_error"))
    return final, calls


def ask_traced(prompt: str, content: str, schema: dict, *, tools: tuple[str, ...], guard_design: str = "",
               model: str = "opus", system: str = "", max_turns: int = 40,
               timeout: int = 900) -> tuple[dict, list[dict]]:
    """Like ask(), with only `tools` allowed, and returns the tool calls that really ran. With
    `guard_design`, a hook blocks every Canva call that names another design."""
    settings = guard_settings(guard_design) if guard_design else ""
    res = _call(_args(prompt, schema, model, system, max_turns, tools, stream=True, settings=settings),
                content, timeout)
    final, calls = parse_stream(res.stdout)
    return _final(final, res.stderr or res.stdout), calls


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


# Locked down like every other call: no tools, no MCP tools, nothing that is not allowed
CONNECTION_CHECK_ARGS = ["-p", "Reply with the single word OK.", "--output-format", "json", "--tools", "",
                         "--permission-mode", "dontAsk", "--disallowedTools", "mcp__*",
                         "--max-turns", "1", "--no-session-persistence"]


def check_connection(timeout: int = 60) -> tuple[bool, str]:
    """One tiny request through Claude Code, as jobagent makes it, failing fast instead of retrying."""
    try:
        res = _run(CONNECTION_CHECK_ARGS,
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
