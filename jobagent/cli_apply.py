"""`jobagent apply`: an email draft, the form filled for you, or (Apply for me) the whole application sent."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import apply as applying
from .cli_common import _job, _letter_files, _store
from .digest import letter_path
from .textutil import host_of, web_url


def auto_submit_on(s) -> bool:
    return bool((s.section("applying", default={}) or {}).get("auto_submit", False))


def _files(s, r, letter_pdf: Path | None) -> dict[str, Path]:
    cv = s.root / s.section("apply", "cv_pdf", default="cv/CV.pdf")
    tailored = s.data_dir / "applications" / r["key"] / "CV_tailored.pdf"
    files = {"cv_file": tailored if tailored.exists() else cv}
    if letter_pdf:
        files["cover_letter_file"] = letter_pdf
    enrollment = s.root / s.section("apply", "enrollment_pdf", default="cv/Enrollment_Certificate.pdf")
    if enrollment.exists():
        files["enrollment_file"] = enrollment  # uploaded only into a field that asks for it
    return files


def _ensure_letter(s, store, r) -> dict:
    """Sending needs a letter: write one now if the job has none yet (about a minute)."""
    if (r.get("draft") or {}).get("paragraphs") or letter_path(s.data_dir, r["key"]).exists():
        return r
    from .pipeline import draft_top
    print("This job has no motivation letter yet; writing one now (about a minute)...")
    if not draft_top(s, store, keys=[r["key"]]):
        raise SystemExit("Could not write the letter, so nothing was sent. Try again, or use Open and fill form.")
    return store.get(r["key"])


def _log(s, r, lines: list[str]) -> Path:
    path = s.data_dir / "applications" / r["key"] / "application_log.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"\n== {datetime.now().isoformat(timespec='seconds')}\n" + "\n".join(lines) + "\n")
    return path


def _mark_applied(s, store, r, note: str) -> None:
    store.set_status(r["key"], "applied", note)
    days = int(s.section("apply", "follow_up_days", default=7))
    store.schedule_follow_up(r["key"], days)
    print(f"Marked applied. Follow-up reminder in {days} days.")


def _stop_if_closed(store, r) -> None:
    """One quick look at the company's site before anything else (no letter, no browser) is spent on it."""
    from . import liveness
    target, kind = applying.apply_target(r)
    if kind == "company" and liveness.check(target) == liveness.CLOSED:
        store.set_status(r["key"], "closed", "posting closed (checked before applying)")
        raise SystemExit("This posting has closed on the company's site, so nothing was opened or sent. "
                         "It is removed from your digest.")


def cmd_apply(s, args):
    store = _store(s)
    r = _job(store, args.id)
    sending = args.submit or args.send
    if sending and not auto_submit_on(s):
        raise SystemExit("Sending for you is off. Set `auto_submit: true` under `applying:` in config.yaml "
                         "to use Apply for me / Send email.")
    if r["status"] not in ("approved", "opened", "draft_saved"):
        if (args.approve or sending) and r["status"] in ("scored", "drafted"):
            # Pressing an apply button on the page is your approval
            store.set_status(r["key"], "approved", "approved by you (apply button)")
        else:
            raise SystemExit(f"Approve it first after reviewing: jobagent approve {r['key'][:8]}")
    from .referral import is_referral_flag
    for flag in r.get("flags") or []:
        if is_referral_flag(flag):
            print(f"Reminder: {flag}.")

    if args.assist or args.submit:
        _stop_if_closed(store, r)
    if sending:
        r = _ensure_letter(s, store, r)
    draft = r.get("draft") or {}
    text, letter_pdf = _letter_files(s, r)
    if sending and applying.has_placeholders(text):
        raise SystemExit("The letter still has a [TODO] or [...] gap. Fill it with Edit letter first; nothing was sent.")
    files = _files(s, r, letter_pdf)

    if r.get("apply_email") and not (args.open or args.assist or args.submit):
        subject = draft.get("subject") or f"Bewerbung: {r['title']}"
        attach = [files["cv_file"]] + ([letter_pdf] if letter_pdf else [])
        if "enrollment_file" in files and applying.wants_enrollment(r.get("description") or ""):
            attach.append(files["enrollment_file"])  # only when the ad asks for it
        msg = applying.build_email(s.profile, r, text, subject, attach)
        if args.send:
            host = applying.send_email(msg)
            _log(s, r, [f"Email sent to {r['apply_email']} via {host}", f"Subject: {subject}",
                        "Attachments: " + ", ".join(p.name for p in attach)])
            print(f"Sent your application to {r['apply_email']} with {len(attach)} attachment(s).")
            _mark_applied(s, store, r, f"email sent to {r['apply_email']} by the agent")
            return
        folder = applying.save_draft(msg)
        store.set_status(r["key"], "draft_saved", f"email draft to {r['apply_email']} in {folder}")
        print(f"Saved an email draft to {r['apply_email']} in '{folder}' with your CV and letter attached.\n"
              f"Open your mail app, check it and press send yourself. Then: jobagent mark {r['key'][:8]} applied")
        return
    if args.send:
        raise SystemExit("This job has no email address to send to; use Apply for me instead.")

    if args.assist or args.submit:
        from .browser import assist
        from .sites import form_url

        target, kind = applying.apply_target(r)
        if kind == "company":
            target = form_url(target)
        if kind == "search":
            board = host_of(web_url(r.get("url") or "")).removeprefix("www.") or "a job board"
            print(f"This job is only known from {board}, "
                  "where the agent never fills forms.\nThe agent's browser opens a web search for it instead: "
                  f"click {r.get('company') or 'the company'}'s own job ad and its Apply button.")
        elif kind == "ad":
            print("The agent's browser opens the job ad: click through to the company's application form.")
        else:
            print("The agent's browser opens the company's application page.")
        shots = s.data_dir / "applications" / r["key"] / "screens"
        result = assist(target, s, files, wait_first=kind != "company",
                        values_extra={"cover_letter_text": text}, shots=shots, submit=args.submit)
        if args.submit and result is not None:
            lines = [f"Apply for me: {result.status}. {result.detail}", f"Page: {target}"]
            lines += [f"Ticked (required): {t}" for t in result.ticked]
            lines += [f"Screenshot: {p}" for p in result.shots]
            log = _log(s, r, lines)
            print(f"{result.detail}\nRecord with screenshots: {log}")
            if result.status == "submitted":
                _mark_applied(s, store, r, "submitted by the agent; the page confirmed it")
                return
            store.set_status(r["key"], "opened", f"Apply for me: {result.status}")
            print(f"If it did go through: jobagent mark {r['key'][:8]} applied")
            return
        print(f"Screenshots of what was filled: {shots}")
    else:
        try:
            applying.open_link(r["url"])
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Your letter (PDF + text) and screening answers are in {letter_path(s.data_dir, r['key']).parent}")
    store.set_status(r["key"], "opened", "application page opened")
    print(f"After you submit it yourself: jobagent mark {r['key'][:8]} applied")
