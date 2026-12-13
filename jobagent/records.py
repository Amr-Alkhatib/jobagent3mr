"""What the agent sent for you: one record per application, kept in the job's folder.

A record (applications/<job>/records/<time>-form.json or -email.json) holds:
- the time, the apply mode and the page addresses;
- every field label with the value the agent typed, and every filled field on the page when submit
  was clicked, whoever typed it (password fields are never filled or read, so no password is ever
  in a record);
- the files uploaded and the letter text, with every sentence the gap fixer changed (before and after);
- every consent text that was ticked;
- the screenshots right before and after the submit (and of every filled page);
- for an email, the full message as sent (<time>-email.eml next to it).
`jobagent show <id>` prints it and the job's card on the page shows it.
"""
from __future__ import annotations

import json
from datetime import datetime
from html import escape
from pathlib import Path


def folder(data_dir: Path, key: str) -> Path:
    return data_dir / "applications" / key / "records"


def save(data_dir: Path, key: str, record: dict, eml: bytes | None = None) -> Path:
    """Writes the record (and the .eml) and returns the record's path."""
    out = folder(data_dir, key)
    out.mkdir(parents=True, exist_ok=True)
    when = datetime.now()
    record = {"time": when.isoformat(timespec="seconds"), **record}
    stem = f"{when.strftime('%Y%m%d-%H%M%S')}-{record.get('kind', 'form')}"
    path = out / f"{stem}.json"
    n = 1
    while path.exists():   # two in the same second
        n += 1
        path = out / f"{stem}-{n}.json"
    if eml is not None:
        eml_path = path.with_suffix(".eml")
        eml_path.write_bytes(eml)
        record["eml"] = eml_path.name
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load(data_dir: Path, key: str) -> list[dict]:
    """Every record of this job, oldest first."""
    out = []
    base = folder(data_dir, key)
    if not base.exists():
        return out
    for path in sorted(base.glob("*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rec["_path"] = str(path)
        out.append(rec)
    return out


MODE_NAMES = {"assist": "Assist", "apply_for_me": "Apply for me", "autopilot": "Autopilot"}
STATUS_NAMES = {"submitted": "submitted, the page confirmed it", "unconfirmed": "not confirmed: check it",
                "stopped": "stopped, nothing was sent", "sent": "email sent"}


def _head(rec: dict) -> str:
    return (f"{rec.get('time', '')[:16].replace('T', ' ')} · {MODE_NAMES.get(rec.get('mode'), rec.get('mode', ''))}"
            f" · {STATUS_NAMES.get(rec.get('status'), rec.get('status', ''))}")


def lines(rec: dict) -> list[str]:
    """The record as text, for `jobagent show`."""
    out = [_head(rec)]
    if rec.get("detail"):
        out.append(f"  {rec['detail']}")
    if rec.get("to"):
        out.append(f"  To: {rec['to']}   Subject: {rec.get('subject', '')}")
    for url in rec.get("urls") or []:
        out.append(f"  Page: {url}")
    for f in rec.get("fields") or []:
        value = " ".join(str(f.get("value", "")).split())
        out.append(f"  Typed: {f.get('label', '')} = {value[:160]}{'...' if len(value) > 160 else ''}")
    for f in rec.get("on_submit") or []:
        value = " ".join(str(f.get("value", "")).split())
        out.append(f"  On the page at submit: {f.get('label', '')} = {value[:160]}{'...' if len(value) > 160 else ''}")
    for name in rec.get("files") or []:
        out.append(f"  File: {name}")
    for text in rec.get("consents") or []:
        out.append(f"  Ticked: {text}")
    shots = rec.get("screenshots") or {}
    for label in ("before_submit", "after_submit"):
        for p in shots.get(label) or []:
            out.append(f"  Screenshot {label.replace('_', ' ')}: {p}")
    if rec.get("eml"):
        out.append(f"  Message as sent: {Path(rec.get('_path', '')).with_name(rec['eml'])}")
    for c in rec.get("letter_changes") or []:
        if c.get("before") == c.get("after"):
            out.append(f"  Letter sentence kept ({c.get('how', '')}): \"{c.get('before', '')}\"")
        else:
            out.append(f"  Letter changed ({c.get('how', '')}): \"{c.get('before', '')}\" -> \"{c.get('after', '')}\"")
    if rec.get("letter"):
        out.append("  Letter:")
        out += [f"    {line}" for line in rec["letter"].splitlines()]
    return out


def html(rec: dict) -> str:
    """The record on the job's card (everything escaped)."""
    rows = "".join(f"<tr><td>{escape(str(f.get('label', '')))}</td><td>{escape(str(f.get('value', ''))[:300])}</td></tr>"
                   for f in rec.get("fields") or [])
    parts = [f"<details class='record'><summary>Sent by the agent: {escape(_head(rec))}</summary>"]
    if rec.get("detail"):
        parts.append(f"<p>{escape(rec['detail'])}</p>")
    if rec.get("to"):
        parts.append(f"<p>To {escape(rec['to'])}: {escape(rec.get('subject', ''))}</p>")
    if rec.get("urls"):
        parts.append("<p>Pages: " + " · ".join(escape(u) for u in rec["urls"]) + "</p>")
    if rows:
        parts.append(f"<p>Typed by the agent:</p><table>{rows}</table>")
    sent = "".join(f"<tr><td>{escape(str(f.get('label', '')))}</td><td>{escape(str(f.get('value', ''))[:300])}</td></tr>"
                   for f in rec.get("on_submit") or [])
    if sent:
        parts.append(f"<details><summary>Every field on the page at submit</summary><table>{sent}</table></details>")
    if rec.get("files"):
        parts.append("<p>Files: " + escape(", ".join(rec["files"])) + "</p>")
    if rec.get("consents"):
        parts.append("<p>Ticked:</p><ul>" + "".join(f"<li>{escape(t)}</li>" for t in rec["consents"]) + "</ul>")
    shots = rec.get("screenshots") or {}
    named = [*(shots.get("before_submit") or []), *(shots.get("after_submit") or [])]
    if named:
        parts.append("<p>Screenshots: " + escape(", ".join(named)) + "</p>")
    if rec.get("eml"):
        parts.append(f"<p>Message as sent: {escape(rec['eml'])}</p>")
    if rec.get("letter_changes"):
        parts.append("<p>Letter sentences changed or confirmed before sending:</p><ul>" + "".join(
            f"<li>{escape(c.get('how', ''))}: {escape(c.get('before', ''))}</li>" if c.get("before") == c.get("after")
            else f"<li>{escape(c.get('how', ''))}: <s>{escape(c.get('before', ''))}</s> → {escape(c.get('after', ''))}</li>"
            for c in rec["letter_changes"]) + "</ul>")
    if rec.get("letter"):
        parts.append(f"<details><summary>Letter as sent</summary><pre>{escape(rec['letter'])}</pre></details>")
    parts.append("</details>")
    return "".join(parts)
