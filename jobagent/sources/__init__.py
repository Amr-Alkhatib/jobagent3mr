"""Job sources. Each collector returns a list of Job objects and never raises:
a broken source is logged and skipped so the morning run still finishes."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import httpx

log = logging.getLogger("jobagent.sources")

USER_AGENT = "job-application-agent/0.1 (personal job search; low volume)"
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def client() -> httpx.Client:
    return httpx.Client(timeout=30, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


def search_locations(search: dict) -> list[str]:
    """`locations: [..]` in config.yaml (older configs: a single `location`)."""
    locs = search.get("locations") or [search.get("location") or "Heilbronn"]
    return [l for l in locs if l]


def parse_date(value) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            # Lever uses milliseconds, Arbeitnow seconds
            return datetime.fromtimestamp(value / 1000 if value > 1e11 else value, tz=timezone.utc).replace(tzinfo=None)
        text = str(value).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
    except (ValueError, OSError, OverflowError):
        return None


def find_apply_email(text: str) -> str:
    """First plausible application address in the ad text (bewerbung@, jobs@, careers@ ...)."""
    emails = _EMAIL.findall(text or "")
    preferred = [e for e in emails if re.match(r"(bewerbung|jobs?|career|karriere|hr|personal|recruit)", e, re.I)]
    picked = (preferred or emails or [""])[0]
    return picked.rstrip(".")
