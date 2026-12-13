"""Is a posting still open? One quick request, before the job is shown or its form is opened.

Postings on these career sites often close before anyone gets to them. The signs below follow the
liveness checks of AIHawk (github.com/feder-cr/Jobs_Applier_AI_Agent, MIT licence); the code here is
our own. Each site gives its own clear sign:

- Lever: the posting's address answers 404.
- Ashby: 404 with the board's own page (title "Jobs").
- Greenhouse: a redirect to the board with error=true, or 404 from its public job API.
- Workable: a redirect to apply.workable.com/oops.
- Workday: the job's JSON (/wday/cxs/...) answers 403 with error code S22.
- SmartRecruiters: its public postings API answers 404.

Only a clear sign counts. Every other site, an error, a timeout, a 429 or a captcha means "unclear",
and the job stays as it is. Requests use this tool's own honest user agent.
"""
from __future__ import annotations

import json
import logging
import re
from urllib.parse import urlsplit

import httpx

from .sources import USER_AGENT
from .textutil import host_of, on_domain, web_url

log = logging.getLogger("jobagent.liveness")

OPEN, CLOSED, UNCLEAR = "open", "closed", "unclear"
TIMEOUT = 8.0
LOOKED_AT = 20000
GREENHOUSE_BOARDS = ("boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io")
_WORKDAY_PATH = re.compile(r"^/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)/job/(.+)$")
_WORKDAY_APPLY = re.compile(r"/(?:apply|applyManually)/?$")
_SR_PATH = re.compile(r"^/([^/]+)/(\d{6,})")


def _title(text: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", text, flags=re.S | re.I)
    return m.group(1).strip() if m else ""


def workday_api(url: str) -> str:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host.endswith(".myworkdayjobs.com"):
        return ""
    m = _WORKDAY_PATH.match(_WORKDAY_APPLY.sub("", parts.path))
    return f"https://{host}/wday/cxs/{host.split('.')[0]}/{m.group(1)}/job/{m.group(2)}" if m else ""


def greenhouse_api(url: str) -> str:
    parts = urlsplit(url)
    m = re.match(r"^/([^/]+)/jobs/(\d+)", parts.path)
    if not m or (parts.hostname or "").lower() not in GREENHOUSE_BOARDS:
        return ""
    return f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}"


def smartrecruiters_api(url: str) -> str:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != "jobs.smartrecruiters.com":
        return ""
    m = _SR_PATH.match(parts.path)
    return f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}" if m else ""


def plan(url: str) -> tuple[str, str] | None:
    """(which check, which address to ask) for a posting, or None where no sure sign exists."""
    if not web_url(url):
        return None
    host = host_of(url)
    if on_domain(host, "lever.co"):
        return "lever", url
    if on_domain(host, "ashbyhq.com"):
        return "ashby", url
    if on_domain(host, "greenhouse.io"):
        return "greenhouse", url
    if host == "apply.workable.com":
        return "workable", url
    if (api := workday_api(url)):
        return "workday", api
    if (api := smartrecruiters_api(url)):
        return "smartrecruiters", api
    return None


def classify(check: str, status: int, final_url: str, text: str = "") -> str:
    """What one answer says: CLOSED only on a clear sign, OPEN on a clear sign of the job, else UNCLEAR."""
    final = final_url.split("#")[0]
    path = urlsplit(final).path.rstrip("/")
    if check == "lever":
        return CLOSED if status == 404 else OPEN if status == 200 else UNCLEAR
    if check == "ashby":
        if status == 404:
            return CLOSED if _title(text) == "Jobs" else UNCLEAR
        return OPEN if status == 200 else UNCLEAR
    if check == "greenhouse":
        if "error=true" in final:
            return CLOSED
        return OPEN if status == 200 and "page_title" not in text else UNCLEAR
    if check in ("greenhouse_api", "smartrecruiters"):
        return CLOSED if status == 404 else OPEN if status == 200 else UNCLEAR
    if check == "workable":
        if urlsplit(final).hostname == "apply.workable.com" and path == "/oops":
            return CLOSED
        return OPEN if status == 200 else UNCLEAR
    if check == "workday":
        if status == 200 and "jobPostingInfo" in text:
            return OPEN
        try:
            code = str((json.loads(text) or {}).get("errorCode", ""))
        except (ValueError, AttributeError):
            code = ""
        return CLOSED if status == 403 and code == "S22" else UNCLEAR
    return UNCLEAR


def check(url: str, http: httpx.Client | None = None) -> str:
    """OPEN, CLOSED or UNCLEAR for one posting. Never raises: a failed check is UNCLEAR."""
    made = plan(url)
    if not made:
        return UNCLEAR
    own = http is None
    http = http or httpx.Client(timeout=TIMEOUT, follow_redirects=True, max_redirects=5,
                                headers={"User-Agent": USER_AGENT})
    try:
        kind, target = made
        resp = http.get(target, headers={"Accept": "text/html,application/json;q=0.9,*/*;q=0.5"}, timeout=TIMEOUT)
        verdict = classify(kind, resp.status_code, str(resp.url), resp.text[:LOOKED_AT])
        if kind == "greenhouse" and verdict == UNCLEAR and (api := greenhouse_api(url)):
            resp = http.get(api, timeout=TIMEOUT)
            verdict = classify("greenhouse_api", resp.status_code, str(resp.url), resp.text[:LOOKED_AT])
        return verdict
    except Exception as exc:  # noqa: BLE001  a failed check is no answer
        log.info("Open-check of %s failed: %s", host_of(url), type(exc).__name__)
        return UNCLEAR
    finally:
        if own:
            http.close()


def first_closed(urls: list[str], http: httpx.Client | None = None) -> str:
    """The first of a job's addresses that is clearly closed, or ''. A job counts as closed only when
    its company link (or the only link that can be checked) says so."""
    for url in urls:
        if plan(url) and check(url, http) == CLOSED:
            return url
    return ""


def sweep(store, data_dir=None, limit: int = 150, http: httpx.Client | None = None, workers: int = 8) -> tuple[int, int]:
    """Checks the jobs waiting in the digest (in parallel, each at most once a day) and marks the clearly
    closed ones 'closed', so they drop out of it. Returns (checked, closed)."""
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timedelta

    seen_file = (data_dir / "open_checks.json") if data_dir else None
    seen: dict[str, str] = {}
    if seen_file and seen_file.exists():
        try:
            seen = json.loads(seen_file.read_text(encoding="utf-8"))
        except ValueError:
            seen = {}
    recent = (datetime.now() - timedelta(hours=20)).isoformat()
    rows = [r for r in store.by_status("scored", "drafted", "approved")
            if seen.get(r["key"], "") < recent
            and any(plan(u) for u in [r.get("url") or "", *(r.get("extra_urls") or [])])][:limit]
    if not rows:
        return 0, 0
    own = http is None
    http = http or httpx.Client(timeout=TIMEOUT, follow_redirects=True, max_redirects=5,
                                headers={"User-Agent": USER_AGENT})
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            found = list(pool.map(lambda r: first_closed([r.get("url") or "", *(r.get("extra_urls") or [])], http), rows))
    finally:
        if own:
            http.close()
    closed = 0
    now = datetime.now().isoformat()
    for row, url in zip(rows, found):
        seen[row["key"]] = now
        if url:
            store.set_status(row["key"], "closed", f"posting closed ({host_of(url)})")
            closed += 1
    if seen_file:
        seen_file.parent.mkdir(parents=True, exist_ok=True)
        seen_file.write_text(json.dumps(seen), encoding="utf-8")
    return len(rows), closed
