"""Command line: `jobagent run` every morning, then review and apply by hand."""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import webbrowser
from collections import Counter
from pathlib import Path

from . import apply as applying
from . import vault
from .config import load_settings
from .db import STATUSES, Store
from .digest import build_digest, letter_path, write_letter_files
from .pipeline import collect_all, draft_candidates, draft_top, filter_and_score, store_jobs


def _store(settings) -> Store:
    return Store(settings.db_path)


def _job(store: Store, short: str) -> dict:
    row = store.get(short)
    if not row:
        raise SystemExit(f"No job with id {short!r}. See `jobagent list`.")
    return row


def cmd_run(s, args):
    store = _store(s)
    jobs = collect_all(s)
    new = store_jobs(store, jobs)
    summary = Counter()
    kept, dropped = filter_and_score(s, store, summary)
    print(f"Collected {len(jobs)} postings, {new} new after dedupe; {kept} passed the filters, {dropped} filtered out.")
    _print_summary(summary)
    from .server import can_serve, serve

    if not args.no_open and can_serve():
        # Open the page now. Letters: on request (Generate motivation letter), plus the best
        # scoring.auto_letters jobs in the background if you set that above 0.
        build_digest(store, s.data_dir)
        serve(s, draft_keys=[] if args.no_drafts else [r["key"] for r in draft_candidates(s, store)])
        return
    if not args.no_drafts:
        drafted = draft_top(s, store)
        print(f"Drafted applications for {drafted} jobs.")
    cmd_digest(s, args)


def cmd_collect(s, args):
    store = _store(s)
    jobs = collect_all(s)
    print(f"Collected {len(jobs)} postings, {store_jobs(store, jobs)} new.")


def _print_summary(summary: Counter) -> None:
    reasons = [(k, n) for k, n in summary.most_common() if not k.startswith("source:")]
    if not reasons:
        return
    print("Why jobs were filtered out (a job can have several reasons):")
    for k, n in reasons:
        print(f"  {n:>5}  {k}")
    sources = ", ".join(f"{k[7:]} {n}" for k, n in summary.most_common() if k.startswith("source:"))
    print(f"  Dropped per source: {sources}")
    print("  See them with: jobagent list --status filtered_out")


def cmd_score(s, args):
    summary = Counter()
    statuses = ("new", "filtered_out", "scored") if args.again else ("new",)
    kept, dropped = filter_and_score(s, _store(s), summary, statuses)
    print(f"{kept} passed the filters, {dropped} filtered out.")
    _print_summary(summary)


def cmd_draft(s, args):
    if not args.id and args.limit is None and not draft_candidates(s, _store(s)):
        print("Letters are written when you ask: press Generate motivation letter on the page, or use "
              "`jobagent draft --id <id>` or `jobagent draft --limit 5` (best 5 jobs).")
        return
    print(f"Drafted {draft_top(s, _store(s), args.limit, keys=args.id or None)} applications.")


def cmd_digest(s, args):
    from .server import can_serve, serve

    path = build_digest(_store(s), s.data_dir)
    print(f"Digest: {path}")
    if getattr(args, "no_open", False):
        return
    if can_serve() and not getattr(args, "static", False):
        # clickable page; stays until Ctrl+C. Letters still missing for the best jobs are written meanwhile.
        serve(s, draft_keys=[r["key"] for r in draft_candidates(s, _store(s))])
    else:
        webbrowser.open(path.resolve().as_uri())


def cmd_serve(s, args):
    from .server import serve

    serve(s, port=args.port, open_browser=not args.no_open,
          draft_keys=[r["key"] for r in draft_candidates(s, _store(s))])


def cmd_list(s, args):
    store = _store(s)
    rows = store.by_status(*(args.status or ["drafted", "scored", "approved"]))
    for r in rows[: args.limit]:
        print(f"{r['key'][:8]}  {r['score'] if r['score'] is not None else '-':>3}  {r['status']:<12} "
              f"{r['title'][:55]:<55}  {(r.get('company') or '')[:25]}")
        if r["status"] == "filtered_out":
            reasons = r.get("filter_reasons") or []
            if isinstance(reasons, str):
                reasons = json.loads(reasons or "[]")
            print(f"{'':10}{(r.get('location') or '?')[:30]} · {'; '.join(reasons)[:110]}")
    if not rows:
        print("Nothing here.")


def cmd_show(s, args):
    store = _store(s)
    r = _job(store, args.id)
    print(f"{r['title']} · {r.get('company')} · {r.get('location')}\n{r['url']}\nStatus: {r['status']}  Score: {r['score']}")
    for b in r.get("score_breakdown") or []:
        print(f"  {b['points']:+4d}  {b['factor']}: {b['detail']}")
    for f in r.get("flags") or []:
        print(f"  ! {f}")
    for f in r.get("filter_reasons") or []:
        print(f"  x {f}")
    if r.get("explanation"):
        print(f"\n{r['explanation']}")
    print("\nHistory:")
    for e in store.events(r["key"]):
        print(f"  {e['at']}  {e['status']}  {e['note'] or ''}")


def cmd_approve(s, args):
    store = _store(s)
    r = _job(store, args.id)
    if not r.get("draft"):
        print("Note: no draft yet. Run `jobagent draft` or write cover_letter.txt yourself.")
    store.set_status(r["key"], "approved", "approved by you")
    print(f"Approved. Next: jobagent apply {r['key'][:8]}")


def cmd_skip(s, args):
    store = _store(s)
    r = _job(store, args.id)
    store.set_status(r["key"], "skipped", args.note or "")
    print("Skipped.")


def cmd_edit(s, args):
    store = _store(s)
    r = _job(store, args.id)
    path = write_letter_files(s.data_dir, r) or letter_path(s.data_dir, r["key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    editor = os.environ.get("EDITOR")
    if editor:
        subprocess.call([editor, str(path)])
    elif sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.call(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
    print(f"Editing {path}. Your saved version is what gets used when you apply.")


def _letter_files(s, r) -> tuple[str, Path | None]:
    """Current letter text (your edits win) and a fresh PDF in your template."""
    from .documents import html_to_pdf, letter_from_text, letter_html

    draft = r.get("draft") or {}
    lp = letter_path(s.data_dir, r["key"])
    text = lp.read_text(encoding="utf-8") if lp.exists() else draft.get("cover_letter", "")
    if not draft.get("paragraphs") and not text:
        return text, None
    language = r.get("language") or "de"
    letter = letter_from_text(text, draft) if text else draft
    name = (s.profile.get("name") or "Applicant").replace(" ", "_")
    company = "".join(c for c in (r.get("company") or "Company") if c.isalnum() or c in " -_").strip().replace(" ", "_")
    out = s.data_dir / "applications" / r["key"] / f"{company}_Cover_Letter_{name}.pdf"
    try:
        html_to_pdf(letter_html(s.profile, letter, language), out, s.section("browser", "channel", default="msedge"))
    except Exception as exc:
        print(f"Could not render the letter PDF ({exc}); the text version is still used.")
        return text, None
    return text, out


def cmd_apply(s, args):
    store = _store(s)
    r = _job(store, args.id)
    if r["status"] not in ("approved", "opened", "draft_saved"):
        if args.approve and r["status"] in ("scored", "drafted"):
            # Pressing an apply button on the page is your approval
            store.set_status(r["key"], "approved", "approved by you (apply button)")
        else:
            raise SystemExit(f"Approve it first after reviewing: jobagent approve {r['key'][:8]}")
    from .referral import is_referral_flag
    for flag in r.get("flags") or []:
        if is_referral_flag(flag):
            print(f"Reminder: {flag}.")
    draft = r.get("draft") or {}
    text, letter_pdf = _letter_files(s, r)
    cv = s.root / s.section("apply", "cv_pdf", default="cv/CV.pdf")
    tailored = s.data_dir / "applications" / r["key"] / "CV_tailored.pdf"
    cv_to_send = tailored if tailored.exists() else cv

    enrollment = s.root / s.section("apply", "enrollment_pdf", default="cv/Enrollment_Certificate.pdf")

    if r.get("apply_email") and not (args.open or args.assist):
        subject = draft.get("subject") or f"Bewerbung: {r['title']}"
        files = [cv_to_send] + ([letter_pdf] if letter_pdf else [])
        if enrollment.exists() and applying.wants_enrollment(r.get("description") or ""):
            files.append(enrollment)  # only when the ad asks for it
        msg = applying.build_email(s.profile, r, text, subject, files)
        folder = applying.save_draft(msg)
        store.set_status(r["key"], "draft_saved", f"email draft to {r['apply_email']} in {folder}")
        print(f"Saved an email draft to {r['apply_email']} in '{folder}' with your CV and letter attached.\n"
              f"Open your mail app, check it and press send yourself. Then: jobagent mark {r['key'][:8]} applied")
        return

    if args.assist:
        from .browser import assist

        target, kind = applying.apply_target(r)
        files = {"cv_file": cv_to_send}
        if letter_pdf:
            files["cover_letter_file"] = letter_pdf
        if enrollment.exists():
            files["enrollment_file"] = enrollment  # uploaded only into a field that asks for it
        if kind == "search":
            print(f"This job is only known from {r['url'].split('/')[2] if '//' in r['url'] else 'a job board'}, "
                  "where the agent never fills forms.\nThe agent's browser opens a web search for it instead: "
                  f"click {r.get('company') or 'the company'}'s own job ad and its Apply button.")
        elif kind == "ad":
            print("The agent's browser opens the job ad: click through to the company's application form.")
        else:
            print("The agent's browser opens the company's job page. If it shows the ad, click Apply; "
                  "then press Enter here to fill the next page.")
        assist(target, s, files, wait_first=kind != "company")
    else:
        applying.open_link(r["url"])
        print(f"Your letter (PDF + text) and screening answers are in {letter_path(s.data_dir, r['key']).parent}")
    store.set_status(r["key"], "opened", "application page opened")
    print(f"After you submit it yourself: jobagent mark {r['key'][:8]} applied")


def cmd_letter(s, args):
    r = _job(_store(s), args.id)
    _, pdf = _letter_files(s, r)
    if pdf:
        print(f"Letter: {pdf}")
        webbrowser.open(pdf.resolve().as_uri())
    else:
        print("No draft for this job yet. Run `jobagent draft` first.")


def _drafter(s):
    from .llm import make_drafter

    return make_drafter(s)


def decide_canva(s, prompt: str | None, ask=input) -> bool:
    """use_canva true -> Canva. False -> only if the request mentions Canva, then offer to switch it on."""
    from .config import set_config_value

    if bool(s.section("use_canva", default=True)):
        return True
    if prompt and "canva" in prompt.lower():
        print("use_canva is false, but your request mentions Canva, so this run uses Canva.")
        if ask("Set use_canva back to true for next time? [y/N] ").strip().lower() == "y":
            set_config_value(s.root, "use_canva", "true")
            print("use_canva is now true in config.yaml.")
        return True
    return False


def _download(url: str, out: Path) -> Path | None:
    import httpx

    if not url.startswith("https://"):
        return None
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        with httpx.Client(timeout=60, follow_redirects=True) as http:
            resp = http.get(url)
            resp.raise_for_status()
        out.write_bytes(resp.content)
        return out
    except httpx.HTTPError as exc:
        print(f"Could not download the PDF ({exc}); open the design link instead.")
        return None


def _report_canva(res: dict, pdf: Path | None) -> None:
    print(f"Canva: worked on a copy of '{res['source_design']}' -> '{res['new_design_title']}'")
    if res.get("new_design_url"):
        print(f"Open it: {res['new_design_url']}")
    if pdf:
        print(f"PDF: {pdf}")
    for c in res.get("changes", []):
        print(f"  changed: {c}")
    for c in res.get("suggestions_not_applied", []):
        print(f"  idea: {c}")
    for c in res.get("problems", []):
        print(f"  problem: {c}")


def cmd_cv(s, args):
    from datetime import date

    from .db import row_to_job
    from .documents import cv_html, html_to_pdf

    out_dir = s.data_dir / "cv"
    out_dir.mkdir(parents=True, exist_ok=True)
    use_canva = decide_canva(s, args.prompt)
    design = s.section("canva_cv_design", default="") or ""
    row = None
    if args.action == "tailor":
        if not args.id:
            raise SystemExit("Usage: jobagent cv tailor <job id>")
        row = _job(_store(s), args.id)

    if use_canva:
        job = row_to_job(row) if row else None
        res = _drafter(s).canva_cv(args.action, design, args.prompt or "", job)
        target = (s.data_dir / "applications" / row["key"] / "CV_tailored.pdf" if row
                  else out_dir / f"CV_polished_{date.today().isoformat()}.pdf")
        pdf = _download(res.get("export_pdf_url", ""), target)
        (target.with_suffix(".txt")).write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        _report_canva(res, pdf)
        if row and pdf:
            print("`jobagent apply` uses this tailored CV for that job. Delete the PDF to go back to your normal CV.")
        return

    if args.action == "polish":
        res = _drafter(s).polish_cv()
        lines = [f"# CV review, {date.today().isoformat()}", "", res["overall"], "", "## Suggestions"]
        for x in res["suggestions"]:
            lines += [f"### {x['section']}", f"- **Now:** {x['current']}", f"- **Better:** {x['suggested']}",
                      f"- **Why:** {x['why']}", ""]
        lines += ["## Issues", *[f"- {i}" for i in res["issues"]]]
        out = out_dir / f"cv_review_{date.today().isoformat()}.md"
        out.write_text("\n".join(lines), encoding="utf-8")
        print(f"CV review: {out}")
        return
    cv = _drafter(s).tailor_cv(row_to_job(row))
    out = s.data_dir / "applications" / row["key"] / "CV_tailored.pdf"
    html_to_pdf(cv_html(cv), out, s.section("browser", "channel", default="msedge"))
    (out.parent / "CV_tailored_changes.txt").write_text("\n".join(cv["changes"]), encoding="utf-8")
    print(f"Tailored CV: {out}\nWhat changed: {out.parent / 'CV_tailored_changes.txt'}\n"
          "Check it; `jobagent apply` uses it instead of your normal CV while it exists.")


def cmd_canva(s, args):
    r = _job(_store(s), args.id)
    text, _ = _letter_files(s, r)
    prompt = (
        "Using the Canva connector, create a one-page A4 cover letter design (clean, professional, "
        "Times-like serif, black text, no photos) and fill it with exactly this content. Do not change the wording.\n\n"
        f"Sender: {s.profile.get('name')}, {s.profile.get('city')}, {s.profile.get('email')} · {s.profile.get('phone')}\n"
        f"Recipient: {(r.get('draft') or {}).get('company_name') or r.get('company')}\n"
        f"Subject: {(r.get('draft') or {}).get('subject', '')}\n\n{text}\n\nThen export it as PDF."
    )
    out = s.data_dir / "applications" / r["key"] / "canva_prompt.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(prompt, encoding="utf-8")
    print(f"Canva prompt saved to {out}.\nPaste it into Claude (Desktop or claude.ai) with the Canva connector on. "
          "That keeps your Canva sign-in inside Claude instead of in this tool.")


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
        if folders and not any(f'"{drafts}"' in f or f.endswith(f" {drafts}") for f in folders):
            names = [f.rsplit(' "/" ', 1)[-1].strip('"') for f in folders]
            guess = next((n for n in names if n.lower() in ("entwürfe", "drafts", "entw&apw-rfe")), None)
            print(f"Note: no folder named {drafts!r}. Your folders: {', '.join(names[:15])}"
                  + (f"\nSet IMAP_DRAFTS_FOLDER={guess} in .env" if guess else ""))
    elif args.service == "tum":
        if not os.environ.get("TUM_ID"):
            print("Also put TUM_ID=<your TUM ID, e.g. ab12cde> in .env")
        vault.ask_and_store("TUM_PASSWORD")
        print("Saved to the credential store.")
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
            close = difflib.get_close_matches(name, list(vault.KNOWN) + ["ADZUNA", "JOOBLE", "CLAUDE", "MAIL", "TUM"], n=1)
            raise SystemExit(f"Unknown name {args.service!r}." + (f" Did you mean: jobagent login {close[0].lower()}" if close else "")
                             + "\nKnown: claude, canva, mail, tum, adzuna, jooble")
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
    from .sources.boards import check_keys
    for ok, text in check_keys():
        line(ok, text)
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
        for d in vault.portal_domains():
            print(f"account  {d}")
    elif args.action == "forget":
        if args.name.startswith("portal:"):
            vault.delete_portal_account(args.name.split(":", 1)[1])
        else:
            vault.delete(args.name)
        print(f"Removed {args.name}.")


def cmd_mark(s, args):
    store = _store(s)
    r = _job(store, args.id)
    store.set_status(r["key"], args.status, args.note or "")
    if args.status == "applied":
        days = int(s.section("apply", "follow_up_days", default=7))
        store.schedule_follow_up(r["key"], days)
        print(f"Marked applied. Follow-up reminder in {days} days.")
    else:
        if args.status in ("interview", "offer", "rejected", "withdrawn"):
            store.update(r["key"], follow_up_at=None)
        print(f"Marked {args.status}.")


def cmd_followups(s, args):
    rows = _store(s).due_follow_ups()
    for r in rows:
        print(f"{r['key'][:8]}  applied {r['applied_at'][:10]}  {r['title'][:50]}  {(r.get('company') or '')[:25]}")
    print(f"{len(rows)} follow-ups due." if rows else "No follow-ups due.")


def cmd_followup(s, args):
    store = _store(s)
    r = _job(store, args.id)
    subject, body = applying.follow_up_text(s.profile, r, r.get("language") or "de")
    if r.get("apply_email"):
        msg = applying.build_email(s.profile, r, body, subject, None)
        folder = applying.save_draft(msg)
        print(f"Follow-up draft saved in '{folder}'. Send it yourself when it looks right.")
    else:
        print(f"Subject: {subject}\n\n{body}")
    days = int(s.section("apply", "follow_up_days", default=7))
    store.schedule_follow_up(r["key"], days)
    store._event(r["key"], "applied", "follow-up prepared")
    store.conn.commit()


def cmd_status(s, args):
    rows = _store(s).all()
    counts = Counter(r["status"] for r in rows)
    for st in STATUSES:
        if counts.get(st):
            print(f"{st:<13} {counts[st]}")
    print(f"{'total':<13} {len(rows)}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="jobagent", description="Human-in-the-loop job search and application assistant")
    p.add_argument("--home", type=Path, help="Project folder with config.yaml, profile.yaml and .env (default: current folder)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("run", help="Morning run: collect, filter, score, draft top jobs, build digest")
    sp.add_argument("--no-drafts", action="store_true", help="Skip Claude drafting")
    sp.add_argument("--no-open", action="store_true", help="Do not open the digest")
    sub.add_parser("collect", help="Only collect and dedupe")
    sp = sub.add_parser("score", help="Only filter and score new jobs")
    sp.add_argument("--again", action="store_true",
                    help="Also re-check jobs already filtered or scored (after you change filters)")
    sp = sub.add_parser("draft", help="Draft letters for the best scored jobs")
    sp.add_argument("--limit", type=int)
    sp.add_argument("--id", nargs="*", help="Write letters for these job ids (any score)")
    sp = sub.add_parser("digest", help="Build today's digest and open it with buttons")
    sp.add_argument("--no-open", action="store_true")
    sp.add_argument("--static", action="store_true", help="Open the plain page without buttons")
    sp = sub.add_parser("serve", help="Open the digest with clickable buttons (local only, until Ctrl+C)")
    sp.add_argument("--port", type=int, default=0, help="Port on 127.0.0.1 (default: a free one)")
    sp.add_argument("--no-open", action="store_true", help="Print the address instead of opening it")
    sp = sub.add_parser("list", help="List jobs")
    sp.add_argument("--status", nargs="*", choices=STATUSES)
    sp.add_argument("--limit", type=int, default=30)
    for name, help_ in (("show", "Show a job"), ("approve", "Approve after review"), ("edit", "Edit the cover letter")):
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("id")
    sp = sub.add_parser("skip", help="Skip a job")
    sp.add_argument("id")
    sp.add_argument("--note")
    sp = sub.add_parser("apply", help="Save email draft, or open the page (never submits)")
    sp.add_argument("id")
    sp.add_argument("--assist", "--prefill", dest="assist", action="store_true",
                    help="Browser assistant: log in/sign up and fill the portal form (you submit)")
    sp.add_argument("--open", action="store_true", help="Open the link even if there is an email address")
    sp.add_argument("--approve", action="store_true", help="Approve it now if you have not yet (the page's apply buttons do this)")
    sp = sub.add_parser("mark", help="Record what happened")
    sp.add_argument("id")
    sp.add_argument("status", choices=["applied", "interview", "offer", "rejected", "withdrawn", "skipped"])
    sp.add_argument("--note")
    sub.add_parser("followups", help="List follow-ups that are due")
    sp = sub.add_parser("followup", help="Prepare a follow-up for one application")
    sp.add_argument("id")
    sub.add_parser("status", help="Counts per status")
    sp = sub.add_parser("letter", help="Render the motivation letter PDF in your template")
    sp.add_argument("id")
    sp = sub.add_parser("cv", help="Polish or tailor your CV (in Canva when use_canva is true)")
    sp.add_argument("action", choices=["polish", "tailor"])
    sp.add_argument("id", nargs="?")
    sp.add_argument("--prompt", help="Extra instructions, e.g. \"shorter, more data focus, use canva\"")
    sub.add_parser("doctor", help="Check sign-ins and settings")
    sp = sub.add_parser("canva", help="Prompt for a Canva-designed letter via Claude's Canva connector")
    sp.add_argument("id")
    sp = sub.add_parser("login", help="Sign in once: claude (also connects Canva), canva, mail, tum, adzuna (id and key), jooble")
    sp.add_argument("service")
    sp.add_argument("--api-key", action="store_true", help="Use an API key even if the ant CLI is installed")
    sp.add_argument("--reset", action="store_true", help="mail: ask for the username and password again")
    sp.add_argument("--token", action="store_true",
                    help="claude: create a one-year sign-in token (claude setup-token) for the daily scheduled run")
    sp = sub.add_parser("secrets", help="See or remove what is stored in the credential store")
    sp.add_argument("action", choices=["list", "forget"])
    sp.add_argument("name", nargs="?")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose or args.cmd == "run" else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    if args.cmd == "secrets" and args.action == "forget" and not args.name:
        raise SystemExit("Usage: jobagent secrets forget NAME (or portal:<domain>)")
    if not args.verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is noise
    settings = load_settings(args.home)
    try:
        globals()[f"cmd_{args.cmd}"](settings, args)
    except KeyboardInterrupt:
        raise SystemExit("\nStopped. Nothing was sent or submitted.") from None


if __name__ == "__main__":
    main()
