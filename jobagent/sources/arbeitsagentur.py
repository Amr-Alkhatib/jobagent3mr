"""Bundesagentur für Arbeit job search.

There is no official public API. This uses the endpoint the jobboerse web app
uses, as documented by the bundesAPI project (github.com/bundesAPI/jobsuche-api).
Requests are kept modest: a few searches, a delay between calls, and job
details fetched only for jobs whose title already looks relevant.
"""
from __future__ import annotations

import base64
import logging
import time

import httpx

from ..models import Job
from ..textutil import contains_term, strip_html
from . import client, find_apply_email, parse_date, search_locations

log = logging.getLogger("jobagent.sources.arbeitsagentur")

BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
HEADERS = {"X-API-Key": "jobboerse-jobsuche"}


def _offers(payload: dict) -> list[dict]:
    # v6 returns "ergebnisliste"; v4 returned "stellenangebote"
    for key in ("ergebnisliste", "stellenangebote", "stellenangebot", "jobs", "results"):
        if isinstance(payload.get(key), list):
            return payload[key]
    if payload and not payload.get("maxErgebnisse"):
        log.info("Arbeitsagentur answer has no job list; keys: %s", ", ".join(list(payload)[:10]))
    return []


def _location(item: dict) -> str:
    # v6: stellenlokationen[].adresse ; v4: arbeitsort
    places = []
    for entry in item.get("stellenlokationen") or []:
        adr = (entry or {}).get("adresse") or {}
        if adr.get("ort") and adr["ort"] not in places:
            places.append(adr["ort"])
    if places:
        return " · ".join(places)
    ort = item.get("arbeitsort") or {}
    return ", ".join(x for x in (ort.get("ort"), ort.get("region")) if x)


def _to_job(item: dict) -> Job:
    refnr = item.get("referenznummer") or item.get("refnr") or ""
    title = item.get("stellenangebotsTitel") or item.get("titel") or item.get("beruf") or ""
    return Job(
        source="arbeitsagentur",
        source_id=refnr,
        title=title,
        company=item.get("firma") or item.get("arbeitgeber") or "",
        location=_location(item),
        url=item.get("externeURL") or item.get("externeUrl") or f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{refnr}",
        posted_at=parse_date(item.get("datumErsteVeroeffentlichung") or item.get("aktuelleVeroeffentlichungsdatum")
                             or item.get("eintrittsdatum")),
        remote=_full_remote(item),
        partial=True,
    )


def _full_remote(item: dict) -> bool:
    try:
        return float(item.get("homeofficeprozent") or 0) >= 100
    except (TypeError, ValueError):
        return False


# The jobboerse API has moved its search path before (v4 -> v6). We try the
# configured path first, then the known alternatives, and keep the first that works.
SEARCH_PATHS = ("/pc/v6/jobs", "/pc/v4/app/jobs", "/pc/v4/jobs")
# Gateway answers that mean "this path or key is wrong", not "no results"
FATAL_STATUS = {401, 403, 404, 410}


class SourceDown(Exception):
    """The API refuses every request: stop this source instead of retrying."""


def _search(http: httpx.Client, paths: list[str], params: dict) -> tuple[list[dict], str]:
    last = ""
    for path in list(paths):
        try:
            resp = http.get(BASE + path, params=params, headers=HEADERS)
        except httpx.HTTPError as exc:
            raise SourceDown(f"network error: {exc}") from exc
        if resp.status_code in FATAL_STATUS:
            last = f"{resp.status_code} on {path}: {resp.text[:80].strip()}"
            log.info("Arbeitsagentur %s", last)
            paths.remove(path)  # do not try this path again in this run
            continue
        resp.raise_for_status()
        return _offers(resp.json()), path
    raise SourceDown(last or "no search path left")


def collect(cfg: dict, search: dict, role_keywords: list[str], http: httpx.Client | None = None) -> list[Job]:
    http = http or client()
    delay = float(cfg.get("delay_seconds", 1.5))
    first = cfg.get("search_path") or SEARCH_PATHS[0]
    paths = [first] + [p for p in SEARCH_PATHS if p != first]
    details_path = cfg.get("details_path", "/pc/v4/jobdetails")
    max_errors = int(cfg.get("max_errors", 3))
    jobs: dict[str, Job] = {}

    # Near each city, plus jobs with home office anywhere in Germany. Werkstudent and
    # Praktikum ads are mostly listed as offer type 34 (Praktikum/Trainee), so ask for 1 and 34.
    offer_types = cfg.get("angebotsart", [1, 34])
    variants = [
        {"wo": city, "umkreis": search.get("radius_km", 25), "angebotsart": art}
        for city in search_locations(search) for art in offer_types
    ] + [{"homeoffice": "prozentual_0;nv_true", "angebotsart": art} for art in offer_types]
    errors = 0
    working = None
    for query in search.get("queries", []):
        for variant in variants:
            params = {
                "was": query, "page": 1, "size": int(cfg.get("page_size", 50)),
                "veroeffentlichtseit": search.get("max_age_days", 7), **variant,
            }
            try:
                offers, working = _search(http, paths, params)
                errors = 0
            except SourceDown as exc:
                log.warning("Arbeitsagentur is not answering (%s). Skipping it for this run. "
                            "If this keeps happening, set sources.arbeitsagentur.search_path in config.yaml.", exc)
                return list(jobs.values())
            except (httpx.HTTPError, ValueError) as exc:
                errors += 1
                log.warning("Arbeitsagentur search %r failed: %s", query, exc)
                if errors >= max_errors:
                    log.warning("Arbeitsagentur failed %d times in a row. Skipping it for this run.", errors)
                    return list(jobs.values())
                continue
            for item in offers:
                job = _to_job(item)
                if job.source_id:
                    jobs.setdefault(job.source_id, job)
            time.sleep(delay)
    if working:
        log.info("Arbeitsagentur search path in use: %s", working)

    # Details only for relevant-looking titles, capped
    budget = int(cfg.get("max_detail_requests", 30))
    errors = 0
    for job in jobs.values():
        if budget <= 0:
            break
        if not any(contains_term(job.title.lower(), k) for k in role_keywords):
            continue
        code = base64.b64encode(job.source_id.encode()).decode()
        try:
            resp = http.get(f"{BASE}{details_path}/{code}", headers=HEADERS)
            resp.raise_for_status()
            d = resp.json()
            job.description = strip_html(d.get("stellenangebotsBeschreibung") or d.get("stellenbeschreibung") or "")
            job.partial = not job.description
            job.apply_email = find_apply_email(job.description)
            job.remote = job.remote or _full_remote(d)
            errors = 0
        except (httpx.HTTPError, ValueError) as exc:
            errors += 1
            log.info("Arbeitsagentur details %s failed: %s", job.source_id, exc)
            if errors >= max_errors:
                log.warning("Arbeitsagentur job details keep failing; the jobs are kept with their title only.")
                break
        budget -= 1
        time.sleep(delay)
    return list(jobs.values())
