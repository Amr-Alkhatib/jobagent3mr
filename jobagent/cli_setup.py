"""`jobagent login`, `jobagent doctor` and `jobagent secrets`: one-time setup and checks."""
from __future__ import annotations

import os

from . import vault

def cmd_login(s, args):
    if args.service == "claude":
        from . import claude_code

        backend = s.section("llm", "backend", default="claude_code")
        if backend == "api" or args.api_key:
            if not vault.ask_and_store("ANTHROPIC_API_KEY", "Claude API key (from platform.claude.com/keys)"):
                raise SystemExit("No key entered.")
            from .llm import make_client
            try:
                make_client().models.list(limit=1)
                print("Claude API key works.")
            except Exception as exc:
                print(f"Claude did not accept the key: {exc}")
        if args.token:
            claude_code.find()
            if not claude_code.setup_token():
                raise SystemExit("No token entered. Run `jobagent login claude --token` again.")
            print("Saved the one-year Claude token in the credential store; jobagent passes it to Claude Code.")
        if backend == "claude_code" or s.section("use_canva", default=True):
            claude_code.find()
            if not claude_code.signed_in():
                print("Signing in to Claude in your browser (once; Claude Code remembers it)...")
                claude_code.sign_in()
            if not claude_code.signed_in():
                raise SystemExit("Claude sign-in did not finish. Run `jobagent login claude` again.")
            print("Claude: signed in.")
            if s.section("use_canva", default=True):
                state = claude_code.connect_canva()
                print("Canva: connected." if state == "connected" else
                      f"Canva: {state}. Run `jobagent login claude` again, or `claude mcp login canva`.")
        return
    if args.service == "canva":
        from . import claude_code
        print(f"Canva: {claude_code.connect_canva()}")
    elif args.service == "mail":
        from . import mailbox
        host, port, user, _ = mailbox.settings()
        if args.reset or not user:
            prompt = "Mailbox username (for TUM: your TUM ID like ab12cde, not your email)"
            user = input(f"{prompt}{f' [{user}]' if user else ''}: ").strip() or user
            if "@" in user and host.endswith("mwn.de"):
                user = user.split("@")[0]
                print(f"Using {user!r}: TUM mail wants the TUM ID, not the address.")
            if user:
                vault.put("IMAP_USER", user)  # kept in Credential Manager, not in any file
        print(f"Mailbox {user or '?'} on {host}:{port}")
        if args.reset or not vault.get("IMAP_PASSWORD"):
            vault.ask_and_store("IMAP_PASSWORD", "Mailbox password (TUM password)")
        print("Testing the sign-in...")
        try:
            imap = mailbox.open_imap()
            folders = [f.decode(errors="replace") for f in (imap.list()[1] or [])]
            imap.logout()
        except mailbox.MailLoginError as exc:
            raise SystemExit(f"Mail sign-in failed: {exc}\nTry again with: jobagent login mail --reset")
        print(f"Mail sign-in works (as {vault.get('IMAP_USER')}). Saved in the Windows credential store.")
        drafts = os.environ.get("IMAP_DRAFTS_FOLDER", "Drafts")
        wire = mailbox.imap_utf7_encode(drafts)
        if folders and not any(f'"{wire}"' in f or f.endswith(f" {wire}") for f in folders):
            names = [mailbox.imap_utf7_decode(f.rsplit(' "/" ', 1)[-1].strip('"')) for f in folders]
            guess = next((n for n in names if n.lower() in ("entwürfe", "drafts")), None)
            print(f"Note: no folder named {drafts!r}. Your folders: {', '.join(names[:15])}"
                  + (f"\nSet IMAP_DRAFTS_FOLDER={guess} in .env" if guess else ""))
    elif args.service in ("adzuna", "jooble"):
        names = ["ADZUNA_APP_ID", "ADZUNA_APP_KEY"] if args.service == "adzuna" else ["JOOBLE_API_KEY"]
        for name in names:
            if vault.ask_and_store(name, vault.KNOWN[name]):
                print(f"Saved {name} to the credential store.")
        from .sources.boards import check_keys
        for ok, text in check_keys():
            if text.lower().startswith(args.service):
                print(f"[{'ok' if ok else '--'}] {text}")
    else:
        name = args.service.upper()
        if name not in vault.KNOWN:
            import difflib
            close = difflib.get_close_matches(name, list(vault.KNOWN) + ["ADZUNA", "JOOBLE", "CLAUDE", "MAIL"], n=1)
            raise SystemExit(f"Unknown name {args.service!r}." + (f" Did you mean: jobagent login {close[0].lower()}" if close else "")
                             + "\nKnown: claude, canva, mail, adzuna, jooble")
        vault.ask_and_store(name, vault.KNOWN.get(name, name))
        print(f"Saved {name} to the credential store.")


def cmd_doctor(s, args):
    """Checks every sign-in and setting without changing anything."""
    import shutil

    from . import claude_code

    def line(ok, text):
        print(f"[{'ok' if ok else '--'}] {text}")

    line(shutil.which("claude") is not None, "Claude Code installed")
    if shutil.which("claude"):
        line(claude_code.signed_in(), "Claude signed in")
        line(claude_code.has_token(), "One-year Claude token for the daily scheduled run" + (
            "" if claude_code.has_token() else ": not set (the normal sign-in must be renewed now and then; "
            "run `jobagent login claude --token`)"))
        hints = claude_code.network_report()
        line(not any("Likely the cause" in h for h in hints),
             "Proxy and ANTHROPIC_BASE_URL settings" + ("" if hints else ": none set"))
        for hint in hints:
            print(f"     {hint}")
        for ok, text in claude_code.reachability():
            line(ok, text)
        print("     Sending one tiny test message through Claude Code (up to 60 s) ...", flush=True)
        ok, said = claude_code.check_connection()
        line(ok, f"Claude answers: {said}" if ok else f"Claude Code cannot reach Claude: {said}")
        state = claude_code.canva_state()
        line(state == "connected", f"Canva MCP: {state} (use_canva: {s.section('use_canva', default=True)})")
    line(bool(vault.get("IMAP_PASSWORD")) and bool(vault.get("IMAP_USER")), "Mailbox sign-in (jobagent login mail)")
    from . import modes
    mode = modes.configured(s)
    line(True, f"Apply mode: {mode} (" + ("the agent fills forms and saves drafts; you submit and send"
                                          if mode == modes.ASSIST else
                                          "Apply for me and Send email submit or send one job when you press them") + ")")
    from .sources.boards import check_keys
    for ok, text in check_keys():
        line(ok, text)
    for name in ("ANTHROPIC_API_KEY", "IMAP_PASSWORD", "ADZUNA_APP_KEY", "JOOBLE_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        vault.get(name)   # notes secrets that sit in .env
    for name in sorted(vault.IGNORED_IN_DOTENV):
        line(False, f"{name} is in .env, where secrets are ignored. Store it with `jobagent login` "
                    "(it goes to the credential store) and delete the line from .env")
    from .config import DOTENV_IGNORED
    for n, text in DOTENV_IGNORED:
        what = ("It looks like a Claude token: remove it from .env and run `jobagent login claude --token`, "
                "which keeps it in the credential store" if text.startswith("sk-ant") else
                "Write it as NAME=value, or remove it")
        line(False, f".env line {n} has no NAME= in front, so it is ignored. {what}")
    line((s.root / s.section("apply", "cv_pdf", default="cv/CV.pdf")).exists(), "CV PDF present")
    todos = [k for k, v in s.profile.items() if isinstance(v, str) and "TODO" in v]
    todos += [f"{k}.{kk}" for k, v in s.profile.items() if isinstance(v, dict)
              for kk, vv in v.items() if isinstance(vv, str) and "TODO" in vv]
    line(not todos, "profile.yaml complete" + (f" (TODO: {', '.join(todos)})" if todos else ""))


def cmd_secrets(s, args):
    if args.action == "list":
        for name, hint in vault.KNOWN.items():
            print(f"{'set    ' if vault.get(name) else 'not set'}  {name:<18} {hint}")
        for name, hint in vault.LEGACY.items():
            if vault.get(name):
                print(f"old      {name:<18} {hint}")
        for d in vault.portal_domains():
            print(f"account  {d}")
    elif args.action == "forget":
        if args.name.startswith("portal:"):
            vault.delete_portal_account(args.name.split(":", 1)[1])
        else:
            vault.delete(args.name)
        print(f"Removed {args.name}.")
