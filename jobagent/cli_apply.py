"""`jobagent apply`: an email draft, the form filled for you, or (Apply for me) the whole application sent.

Submitting a form (--submit) and sending an email (--send) happen only in the apply_for_me mode
(modes.py); in assist mode they are refused here, whoever asks. Each one is refused for a job you
already applied to (the same job, or the same company and title within 6 months) unless you pass
--again, clears the letter's [TODO] gaps first (gaps.py: from your data, by asking you once, or by a
rewrite without the fact), and leaves a record of everything sent in the job's folder (records.py).
Saving an email draft or filling a form never changes the letter: with a gap in it, they stop and
show you the sentence.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from . import apply as applying
from . import modes, records
from .cli_common import _job, _letter_files, _store
from .db import now_iso
from .digest import letter_path
from .textutil import host_of, normalize, web_url

# Statuses that mean you already applied (or the agent submitted it without a clear confirmation)
APPLIED = ("applied", "not_confirmed", "interview", "offer", "rejected", "withdrawn")
AGAIN_DAYS = 183   # the same company and title counts as a duplicate for 6 months


def already_applied(store, r) -> str:
    """Why this job counts as already applied to, or ''. Pure apart from reading the database."""
    if r["status"] in APPLIED or r.get("applied_at"):
        when = f" on {r['applied_at'][:10]}" if r.get("applied_at") else ""
        return f"You already applied to this job{when} (status: {r['status']})."
    company, title = normalize(r.get("company") or ""), normalize(r.get("title") or "")
    if not company or not title:
        return ""
    since = (datetime.now() - timedelta(days=AGAIN_DAYS)).isoformat()
    for other in store.by_status(*APPLIED):
        if other["key"] == r["key"]:
            continue
        if normalize(other.get("company") or "") != company or normalize(other.get("title") or "") != title:
            continue
        when = other.get("applied_at") or ""
        if not when or when >= since:
            return (f"You applied to {other['title']} at {other.get('company')}"
                    f"{' on ' + when[:10] if when else ''} (job {other['key'][:8]}) within the last 6 months.")
    return ""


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


def _mark_applied(s, store, r, note: str, status: str = "applied") -> None:
    store.set_status(r["key"], status, note)
    if status != "applied":
        store.update(r["key"], applied_at=now_iso())   # when it was submitted, for the follow-up and duplicates
    days = int(s.section("apply", "follow_up_days", default=7))
    store.schedule_follow_up(r["key"], days)
    print(f"Marked {status.replace('_', ' ')}. Follow-up reminder in {days} days.")


def _rel(path: Path, base: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return str(path)


def _stop_at_gaps(s, r) -> None:
    """Drafts and filled forms use your letter as it is: a gap stops them and shows the sentence."""
    from .gaps import gap_sentences
    path = letter_path(s.data_dir, r["key"])
    text = path.read_text(encoding="utf-8") if path.exists() else (r.get("draft") or {}).get("cover_letter", "")
    left = gap_sentences(text)
    if left:
        raise SystemExit("The letter still has a [TODO] or [...] gap:\n  " + "\n  ".join(x.strip() for x in left[:5])
                         + "\nFill it with Edit letter first; nothing was saved or filled. (Apply for me clears "
                           "gaps itself in the apply_for_me mode.)")


def _form_record(s, r, mode: str, result, letter: str, changes: list | None = None) -> Path:
    base = s.data_dir / "applications" / r["key"]
    named = set(result.before) | set(result.after)
    return records.save(s.data_dir, r["key"], {
        "mode": mode, "kind": "form", "status": result.status, "detail": result.detail, "urls": result.urls,
        "fields": result.fields, "on_submit": result.sent_fields, "files": result.files, "letter": letter,
        "letter_changes": changes or [], "consents": result.ticked,
        "screenshots": {"before_submit": [_rel(p, base) for p in result.before],
                        "after_submit": [_rel(p, base) for p in result.after],
                        "pages": [_rel(p, base) for p in result.shots if p not in named]},
    })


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
    mode = modes.effective(s)
    if sending:
        modes.upgrade_config(s, ask=input)   # an old `auto_submit:` line: offers to update it (y/n)
    if sending and mode == modes.ASSIST:
        raise SystemExit(modes.ASSIST_REFUSAL)
    if sending and not getattr(args, "again", False):
        why = already_applied(store, r)
        if why:
            raise SystemExit(f"{why} Nothing was sent. To apply again anyway: jobagent apply {r['key'][:8]} "
                             f"{'--submit' if args.submit else '--send'} --again")
    if r["status"] not in ("approved", "opened", "draft_saved") and not (sending and r["status"] in APPLIED):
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
    changes: list = []
    if sending:
        from . import gaps
        r = _ensure_letter(s, store, r)
        changes = gaps.prepare(s, store, r, ask=input).changes   # stops (nothing sent) when it cannot
        r = store.get(r["key"])
    elif args.assist or (r.get("apply_email") and not args.open):
        _stop_at_gaps(s, r)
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
            rec = records.save(s.data_dir, r["key"], {
                "mode": mode, "kind": "email", "status": "sent", "detail": f"Sent via {host}; a copy is in Sent.",
                "to": r["apply_email"], "subject": subject, "files": [p.name for p in attach], "letter": text,
                "letter_changes": changes, "consents": [], "urls": [], "fields": []}, eml=msg.as_bytes())
            print(f"Sent your application to {r['apply_email']} with {len(attach)} attachment(s).\n"
                  f"Record with the message as sent: {rec.parent}")
            _mark_applied(s, store, r, f"Send email: sent to {r['apply_email']} (record {rec.name})")
            return
        folder = applying.save_draft(msg)
        store.set_status(r["key"], "draft_saved", f"email draft to {r['apply_email']} in {folder}")
        print(f"Saved an email draft to {r['apply_email']} in '{folder}' with your CV and letter attached.\n"
              f"Open your mail app, check it and press send yourself. Then: jobagent mark {r['key'][:8]} applied")
        return
    if args.send:
        raise SystemExit("This job has no email address to send to; use Apply for me instead.")

    if args.assist or args.submit:
        from . import handoff
        from .browser import assist
        from .sites import form_url

        target, kind = applying.apply_target(r)
        if kind == "company":
            target = form_url(target)
        site = handoff.by_hand(s.data_dir, target) if kind == "company" else ""
        if site:   # this site turned the agent's browser away before: yours, in your own browser
            handoff.hand_off(s, store, r, target, files, letter_pdf,
                             f"{site} turns the agent's browser away, so the agent does not open it there.")
            return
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
                        values_extra={"cover_letter_text": text}, shots=shots, submit=args.submit, letter=text)
        if result is not None and result.status == "blocked":
            where = result.urls[-1] if result.urls else target
            known = handoff.by_hand(s.data_dir, where)
            site = known or handoff.remember(s.data_dir, where, result.detail)
            if args.submit and not known:
                _form_record(s, r, mode, result, text, changes)
            why = result.detail if known else (
                f"{result.detail} The agent does not try to get around that; from now on it hands {site} "
                f"applications to you (jobagent sites retry {site} lets it try again).")
            handoff.hand_off(s, store, r, target if kind == "company" else where, files, letter_pdf, why)
            return
        if args.submit and result is not None:
            rec = _form_record(s, r, mode, result, text, changes)
            print(f"{result.detail}\nRecord of what was typed, uploaded and ticked: {rec}")
            if result.status == "submitted":
                _mark_applied(s, store, r, f"Apply for me: submitted, the page confirmed it (record {rec.name})")
                return
            if result.status == "unconfirmed":
                _mark_applied(s, store, r, f"Apply for me: submitted, not confirmed (record {rec.name})",
                              status="not_confirmed")
                print(f"Check the screenshots in {shots}. If it went through: jobagent mark {r['key'][:8]} applied")
                return
            store.set_status(r["key"], "opened", f"Apply for me stopped: {result.detail} (record {rec.name})")
            return
        print(f"Screenshots of what was filled: {shots}")
    else:
        try:
            applying.open_link(r["url"], s.section("browser", "yours", default="") or "")
        except ValueError as exc:
            raise SystemExit(str(exc)) from exc
        print(f"Your letter (PDF + text) and screening answers are in {letter_path(s.data_dir, r['key']).parent}")
    store.set_status(r["key"], "opened", "application page opened")
    print(f"After you submit it yourself: jobagent mark {r['key'][:8]} applied")
