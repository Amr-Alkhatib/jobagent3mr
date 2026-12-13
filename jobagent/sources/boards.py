"""Job boards with real APIs: Arbeitnow (no key), Adzuna and Jooble (free keys)."""
from __future__ import annotations

import logging
import time

import httpx

from ..config import secret
from ..models import Job
from ..textutil import strip_html
from . import client, find_apply_email, parse_date, search_locations

log = logging.getLogger("jobagent.sources.boards")


def arbeitnow(cfg: dict, http: httpx.Client | None = None) -> list[Job]:
    http = http or client()
    jobs = []
    for page in range(1, int(cfg.get("pages", 3)) + 1):
        try:
            resp = http.get("https://www.arbeitnow.com/api/job-board-api", params={"page": page})
            resp.raise_for_status()
            data = resp.json().get("data", [])
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Arbeitnow page %d failed: %s", page, exc)
            break
        for item in data:
            desc = strip_html(item.get("description", ""))
            types = " ".join(item.get("job_types") or [])
            jobs.append(Job(
                source="arbeitnow", source_id=item.get("slug", ""), title=item.get("title", ""),
                company=item.get("company_name", ""), location=item.get("location", ""),
                url=item.get("url", ""), description=f"{desc}\n{types}".strip(),
                remote=bool(item.get("remote")), posted_at=parse_date(item.get("created_at")),
                apply_email=find_apply_email(desc),
            ))
        if not data:
            break
        time.sleep(1)
    return jobs


RETRY_AFTER_MAX = 30   # seconds: a longer wait than this is a used-up quota, not a short burst


def _retry_after(resp: httpx.Response) -> float:
    """How long the service asks us to wait (Retry-After in seconds), at most RETRY_AFTER_MAX."""
    try:
        return max(1.0, min(float(resp.headers.get("Retry-After", "")), RETRY_AFTER_MAX))
    except ValueError:
        return 10.0


def _send(request) -> httpx.Response:
    """One request; on HTTP 429 (too many requests) it waits as the service asks and tries once more."""
    resp = request()
    if resp.status_code == 429:
        time.sleep(_retry_after(resp))
        resp = request()
    resp.raise_for_status()
    return resp


def _rate_limited(exc: Exception) -> bool:
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429


def _stop_note(name: str, done: int, total: int) -> None:
    log.warning("%s: too many requests (HTTP 429), so its other %d of %d searches were skipped this run. "
                "%s limits how often one key may search; the next run tries again.", name, total - done, total, name)


def _safe_error(exc: Exception) -> str:
    """The error without the request URL: Adzuna and Jooble put the key in the URL."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        return type(exc).__name__
    return str(exc)[:200]


def adzuna(search: dict, http: httpx.Client | None = None) -> list[Job]:
    from ..vault import find

    (app_id, id_from), (app_key, key_from) = find("ADZUNA_APP_ID"), find("ADZUNA_APP_KEY")
    if not (app_id and app_key):
        missing = " and ".join(n for n, v in (("ADZUNA_APP_ID", app_id), ("ADZUNA_APP_KEY", app_key)) if not v)
        log.info("Adzuna skipped: %s not found in .env, environment variables or the credential store. "
                 "Run: jobagent login adzuna", missing)
        return []
    log.info("Adzuna: app id from %s, app key from %s", id_from, key_from)
    http = http or client()
    jobs = []
    pairs = [(q, c) for q in search.get("queries", []) for c in search_locations(search)]
    for done, (query, city) in enumerate(pairs):
        params = {
            "app_id": app_id, "app_key": app_key, "what": query,
            "where": city, "distance": search.get("radius_km", 25),
            "max_days_old": search.get("max_age_days", 7), "results_per_page": 50,
            "content-type": "application/json",
        }
        try:
            resp = _send(lambda: http.get("https://api.adzuna.com/v1/api/jobs/de/search/1", params=params))
            results = resp.json().get("results", [])
        except (httpx.HTTPError, ValueError) as exc:
            if _rate_limited(exc):
                _stop_note("Adzuna", done, len(pairs))
                break
            log.warning("Adzuna %r failed: %s", query, _safe_error(exc))
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403):
                break   # wrong keys: every other search fails the same way
            continue
        for item in results:
            jobs.append(Job(
                source="adzuna", source_id=str(item.get("id", "")), title=strip_html(item.get("title", "")),
                company=(item.get("company") or {}).get("display_name", ""),
                location=(item.get("location") or {}).get("display_name", ""),
                url=item.get("redirect_url", ""), description=strip_html(item.get("description", "")),
                posted_at=parse_date(item.get("created")), partial=True,
            ))
        time.sleep(1)
    return jobs


def jooble(search: dict, http: httpx.Client | None = None) -> list[Job]:
    key = secret("JOOBLE_API_KEY")
    if not key:
        log.info("Jooble skipped: JOOBLE_API_KEY not found in .env, environment variables or the "
                 "credential store. Run: jobagent login jooble")
        return []
    http = http or client()
    jobs = []
    pairs = [(q, c) for q in search.get("queries", []) for c in search_locations(search)]
    for done, (query, city) in enumerate(pairs):
        body = {"keywords": query, "location": city,
                "radius": str(search.get("radius_km", 25)), "page": "1"}
        try:
            resp = _send(lambda: http.post(f"https://jooble.org/api/{key}", json=body))
            results = resp.json().get("jobs", [])
        except (httpx.HTTPError, ValueError) as exc:
            if _rate_limited(exc):
                _stop_note("Jooble", done, len(pairs))
                break
            log.warning("Jooble %r failed: %s", query, _safe_error(exc))
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403):
                break
            continue
        for item in results:
            jobs.append(Job(
                source="jooble", source_id=str(item.get("id", "")), title=strip_html(item.get("title", "")),
                company=item.get("company", ""), location=item.get("location", ""),
                url=item.get("link", ""), description=strip_html(item.get("snippet", "")),
                posted_at=parse_date(item.get("updated")), partial=True,
            ))
        time.sleep(1)
    return jobs


def check_keys(http: httpx.Client | None = None) -> list[tuple[bool, str]]:
    """For `jobagent doctor`: are the Adzuna and Jooble keys there, and do the services accept them?
    One tiny request each. Never prints a key."""
    from ..vault import find

    http = http or client()
    out = []
    (app_id, id_from), (app_key, key_from) = find("ADZUNA_APP_ID"), find("ADZUNA_APP_KEY")
    if not (app_id and app_key):
        missing = " and ".join(n for n, v in (("ADZUNA_APP_ID", app_id), ("ADZUNA_APP_KEY", app_key)) if not v)
        out.append((False, f"Adzuna: {missing} not found (run `jobagent login adzuna`)"))
    else:
        try:
            r = http.get("https://api.adzuna.com/v1/api/jobs/de/search/1",
                         params={"app_id": app_id, "app_key": app_key, "what": "werkstudent", "results_per_page": 1})
            ok = r.status_code == 200
            out.append((ok, f"Adzuna keys ({'work' if ok else f'refused, HTTP {r.status_code}'}); "
                            f"id from {id_from}, key from {key_from}"))
        except httpx.HTTPError as exc:
            out.append((False, f"Adzuna could not be reached: {_safe_error(exc)}"))
    key, key_from = find("JOOBLE_API_KEY")
    if not key:
        out.append((False, "Jooble: JOOBLE_API_KEY not found (run `jobagent login jooble`)"))
    else:
        try:
            r = http.post(f"https://jooble.org/api/{key}", json={"keywords": "werkstudent", "location": "Heilbronn"})
            ok = r.status_code == 200
            out.append((ok, f"Jooble key ({'works' if ok else f'refused, HTTP {r.status_code}'}); from {key_from}"))
        except httpx.HTTPError as exc:
            out.append((False, f"Jooble could not be reached: {_safe_error(exc)}"))
    return out
