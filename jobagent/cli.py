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
from .cli_common import _job, _letter_files, _store
from .cli_cv import cmd_canva, cmd_cv
from .cli_setup import cmd_doctor, cmd_login, cmd_secrets
from .config import load_settings
from .db import STATUSES
from .digest import build_digest, letter_path, write_letter_files
from .pipeline import collect_all, draft_candidates, draft_top, filter_and_score, store_jobs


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

# Commands that live in their own modules; main() finds every cmd_* by name
__all__ = ["main", "cmd_canva", "cmd_cv", "cmd_doctor", "cmd_login", "cmd_secrets"]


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


def editor_command(editor: str, path: Path) -> list[str]:
    """EDITOR may carry arguments ("code --wait"). A plain path with spaces
    (C:\\Program Files\\...\\notepad++.exe) stays one piece."""
    import shlex

    plain = editor.strip().strip('"')
    if Path(plain).is_file():
        return [plain, str(path)]
    parts = shlex.split(editor, posix=os.name != "nt")
    return [part.strip('"') for part in parts] + [str(path)]


def cmd_edit(s, args):
    store = _store(s)
    r = _job(store, args.id)
    path = write_letter_files(s.data_dir, r) or letter_path(s.data_dir, r["key"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    editor = os.environ.get("EDITOR")
    if editor:
        subprocess.call(editor_command(editor, path))
    elif sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.call(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
    print(f"Editing {path}. Your saved version is what gets used when you apply.")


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
        try:
            applying.open_link(r["url"])
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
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
