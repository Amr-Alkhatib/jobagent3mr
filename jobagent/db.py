"""SQLite store for jobs and the application tracker."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from .models import Job

# Status flow:
#   new -> filtered_out
#   new -> scored -> drafted -> approved -> draft_saved/opened -> applied
#        -> interview / rejected / offer / withdrawn ; skipped at review ; closed (posting gone)
#   not_confirmed: Apply for me submitted it but saw no confirmation page (you check, then mark applied)
STATUSES = [
    "new", "filtered_out", "scored", "drafted", "approved", "skipped",
    "draft_saved", "opened", "not_confirmed", "applied", "interview", "offer", "rejected", "withdrawn", "closed",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT,
    location TEXT,
    url TEXT,
    extra_urls TEXT DEFAULT '[]',
    description TEXT,
    remote INTEGER DEFAULT 0,
    partial INTEGER DEFAULT 0,
    apply_email TEXT,
    posted_at TEXT,
    first_seen TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'new',
    filter_reasons TEXT DEFAULT '[]',
    flags TEXT DEFAULT '[]',
    score INTEGER,
    score_breakdown TEXT DEFAULT '[]',
    explanation TEXT,
    draft TEXT,
    language TEXT,
    applied_at TEXT,
    follow_up_at TEXT,
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL,
    at TEXT NOT NULL,
    status TEXT NOT NULL,
    note TEXT
);
"""

JSON_COLUMNS = {"extra_urls", "filter_reasons", "flags", "score_breakdown", "draft"}


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


class Store:
    def __init__(self, path: Path | str):
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # ---------- jobs ----------
    def upsert(self, job: Job) -> bool:
        """Insert a new job; for a known one, merge URLs/longer text. Returns True if new."""
        key = job.dedupe_key
        row = self.conn.execute("SELECT * FROM jobs WHERE key=?", (key,)).fetchone()
        if row is None:
            self.conn.execute(
                """INSERT INTO jobs (key, source, source_id, title, company, location, url, extra_urls,
                   description, remote, partial, apply_email, posted_at, first_seen)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    key, job.source, job.source_id, job.title, job.company, job.location, job.url,
                    json.dumps(job.extra_urls), job.description, int(job.remote), int(job.partial),
                    job.apply_email, job.posted_at.isoformat() if job.posted_at else None, now_iso(),
                ),
            )
            self._event(key, "new", f"found on {job.source}")
            self.conn.commit()
            return True

        urls = json.loads(row["extra_urls"] or "[]")
        for u in [job.url, *job.extra_urls]:
            if u and u != row["url"] and u not in urls:
                urls.append(u)
        updates: dict[str, Any] = {"extra_urls": json.dumps(urls)}
        if len(job.description or "") > len(row["description"] or ""):
            updates["description"] = job.description
            updates["partial"] = int(job.partial)
        if job.apply_email and not row["apply_email"]:
            updates["apply_email"] = job.apply_email
        if job.remote and not row["remote"]:
            updates["remote"] = 1
        sets = ", ".join(f"{k}=?" for k in updates)
        self.conn.execute(f"UPDATE jobs SET {sets} WHERE key=?", (*updates.values(), key))
        self.conn.commit()
        return False

    def update(self, key: str, **fields: Any) -> None:
        for k in list(fields):
            if k in JSON_COLUMNS and not isinstance(fields[k], str) and fields[k] is not None:
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        sets = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE jobs SET {sets} WHERE key=?", (*fields.values(), key))
        self.conn.commit()

    def set_status(self, key: str, status: str, note: str = "") -> None:
        if status not in STATUSES:
            raise ValueError(f"Unknown status {status!r}; choose from {', '.join(STATUSES)}")
        fields: dict[str, Any] = {"status": status}
        if status == "applied":
            fields["applied_at"] = now_iso()
        self.update(key, **fields)
        self._event(key, status, note)
        self.conn.commit()

    def schedule_follow_up(self, key: str, days: int) -> None:
        when = (datetime.now() + timedelta(days=days)).date().isoformat()
        self.update(key, follow_up_at=when)

    def get(self, key: str) -> dict[str, Any] | None:
        rows = self.conn.execute("SELECT * FROM jobs WHERE key LIKE ?", (key + "%",)).fetchall()
        if len(rows) > 1:
            raise SystemExit(f"Id {key!r} is ambiguous; give more characters.")
        return _decode(rows[0]) if rows else None

    def by_status(self, *statuses: str) -> list[dict[str, Any]]:
        q = ",".join("?" for _ in statuses)
        rows = self.conn.execute(
            f"SELECT * FROM jobs WHERE status IN ({q}) ORDER BY score DESC NULLS LAST, first_seen DESC",
            statuses,
        ).fetchall()
        return [_decode(r) for r in rows]

    def due_follow_ups(self, today: str | None = None) -> list[dict[str, Any]]:
        today = today or datetime.now().date().isoformat()
        rows = self.conn.execute(
            "SELECT * FROM jobs WHERE status='applied' AND follow_up_at IS NOT NULL AND follow_up_at<=? "
            "ORDER BY follow_up_at",
            (today,),
        ).fetchall()
        return [_decode(r) for r in rows]

    def all(self) -> list[dict[str, Any]]:
        return [_decode(r) for r in self.conn.execute("SELECT * FROM jobs").fetchall()]

    def events(self, key: str) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM events WHERE key=? ORDER BY id", (key,)).fetchall()

    def log(self, key: str, kind: str, note: str) -> None:
        """A history line that is not a status change (e.g. "letter_fixed": a sentence before and after)."""
        self._event(key, kind, note)
        self.conn.commit()

    def _event(self, key: str, status: str, note: str = "") -> None:
        self.conn.execute(
            "INSERT INTO events (key, at, status, note) VALUES (?,?,?,?)", (key, now_iso(), status, note)
        )


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    for k in JSON_COLUMNS:
        if d.get(k):
            try:
                d[k] = json.loads(d[k])
            except (TypeError, json.JSONDecodeError):
                pass
    return d


def row_to_job(row: dict[str, Any]) -> Job:
    posted = row.get("posted_at")
    return Job(
        source=row["source"], source_id=row["source_id"], title=row["title"],
        company=row.get("company") or "", location=row.get("location") or "", url=row.get("url") or "",
        description=row.get("description") or "", remote=bool(row.get("remote")),
        posted_at=datetime.fromisoformat(posted) if posted else None,
        apply_email=row.get("apply_email") or "", partial=bool(row.get("partial")),
        extra_urls=list(row.get("extra_urls") or []),
    )


def iter_keys(rows: Iterable[dict[str, Any]]) -> list[str]:
    return [r["key"] for r in rows]
