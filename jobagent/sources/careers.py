"""Public career-page feeds that companies publish on purpose:
Greenhouse job board API, Lever postings API, Personio XML feed, SmartRecruiters postings API
and Pinpoint career sites (postings.json)."""
from __future__ import annotations

import logging

import httpx
from defusedxml import ElementTree as ET

from ..models import Job
from ..textutil import strip_html
from . import client, find_apply_email, parse_date

log = logging.getLogger("jobagent.sources.careers")

REMOTE_WORDS = ("remote", "home office", "homeoffice", "mobile work", "mobiles arbeiten")


def _is_remote(*texts: str) -> bool:
    joined = " ".join(t or "" for t in texts).lower()
    return any(w in joined for w in REMOTE_WORDS)


def greenhouse(boards: list[str], http: httpx.Client | None = None) -> list[Job]:
    http = http or client()
    jobs = []
    for board in boards:
        try:
            resp = http.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs", params={"content": "true"})
            resp.raise_for_status()
            items = resp.json().get("jobs", [])
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Greenhouse board %s failed: %s", board, exc)
            continue
        for item in items:
            loc = (item.get("location") or {}).get("name", "")
            desc = strip_html(item.get("content", ""))
            jobs.append(Job(
                source="greenhouse", source_id=str(item.get("id")), title=item.get("title", ""),
                company=item.get("company_name") or board, location=loc, url=item.get("absolute_url", ""),
                description=desc, remote=_is_remote(loc), posted_at=parse_date(item.get("updated_at")),
                apply_email=find_apply_email(desc),
            ))
    return jobs


def lever(companies: list[str], http: httpx.Client | None = None) -> list[Job]:
    http = http or client()
    jobs = []
    for company in companies:
        try:
            resp = http.get(f"https://api.lever.co/v0/postings/{company}", params={"mode": "json"})
            resp.raise_for_status()
            items = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.warning("Lever company %s failed: %s", company, exc)
            continue
        for item in items:
            cats = item.get("categories") or {}
            desc = "\n".join(filter(None, [
                item.get("descriptionPlain", ""),
                *(f"{l.get('text', '')}\n{strip_html(l.get('content', ''))}" for l in item.get("lists") or []),
                item.get("additionalPlain", ""),
                cats.get("commitment", ""),
            ]))
            loc = cats.get("location", "")
            jobs.append(Job(
                source="lever", source_id=item.get("id", ""), title=item.get("text", ""),
                company=company, location=loc, url=item.get("hostedUrl", ""), description=desc,
                remote=item.get("workplaceType") == "remote" or _is_remote(loc),
                posted_at=parse_date(item.get("createdAt")), apply_email=find_apply_email(desc),
            ))
    return jobs


def personio(companies: list[str], http: httpx.Client | None = None) -> list[Job]:
    http = http or client()
    jobs = []
    for company in companies:
        try:
            resp = http.get(f"https://{company}.jobs.personio.de/xml", params={"language": "de"})
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
        except (httpx.HTTPError, ET.ParseError) as exc:
            log.warning("Personio company %s failed: %s", company, exc)
            continue
        company_name = company
        for pos in root.iter("position"):
            def text(tag: str) -> str:
                el = pos.find(tag)
                return (el.text or "").strip() if el is not None and el.text else ""
            parts = []
            for jd in pos.iter("jobDescription"):
                name = jd.findtext("name") or ""
                value = strip_html(jd.findtext("value") or "")
                parts.append(f"{name}\n{value}")
            meta = ", ".join(filter(None, [text("employmentType"), text("schedule"), text("seniority")]))
            desc = "\n".join(parts + [meta])
            office = text("office")
            pid = text("id")
            company_name = text("subcompany") or company_name
            jobs.append(Job(
                source="personio", source_id=pid, title=text("name"), company=company_name,
                location=office, url=f"https://{company}.jobs.personio.de/job/{pid}", description=desc,
                remote=_is_remote(office, meta), posted_at=parse_date(text("createdAt")),
                apply_email=find_apply_email(desc),
            ))
    return jobs


SR_API = "https://api.smartrecruiters.com/v1/companies"


def smartrecruiters(cfg: dict, http: httpx.Client | None = None, keep=None) -> list[Job]:
    """SmartRecruiters public postings API (Bosch and many other large employers).

    cfg: {"companies": ["BoschGroup"], "queries": ["werkstudent", ...], "max_details": 40}
    keep(job) decides which postings are worth a second request for the full text.
    """
    http = http or client()
    jobs: dict[str, Job] = {}
    for company in cfg.get("companies") or []:
        for query in cfg.get("queries") or ["werkstudent", "working student"]:
            for offset in range(0, 300, 100):
                try:
                    resp = http.get(f"{SR_API}/{company}/postings",
                                    params={"q": query, "country": "de", "limit": 100, "offset": offset})
                    resp.raise_for_status()
                    data = resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    log.warning("SmartRecruiters %s %r failed: %s", company, query, exc)
                    break
                for item in data.get("content", []):
                    loc = item.get("location") or {}
                    kind = (item.get("typeOfEmployment") or {}).get("label", "")
                    position = next((f.get("valueLabel", "") for f in item.get("customField") or []
                                     if f.get("fieldLabel") == "Position type"), "")
                    pid = str(item.get("id"))
                    workplace = ("Workplace: Remote" if loc.get("remote") else
                                 "Workplace: Hybrid" if loc.get("hybrid") else "")
                    jobs.setdefault(pid, Job(
                        source="smartrecruiters", source_id=pid, title=(item.get("name") or "").strip(),
                        company=(item.get("company") or {}).get("name") or company,
                        location=loc.get("fullLocation") or loc.get("city") or "",
                        url=f"https://jobs.smartrecruiters.com/{company}/{pid}",
                        description="\n".join(x for x in (workplace, kind, position) if x),
                        remote=bool(loc.get("remote")), posted_at=parse_date(item.get("releasedDate")),
                        partial=True, extra_urls=[item.get("ref", "")],
                    ))
                if offset + 100 >= int(data.get("totalFound") or 0):
                    break
    budget = int(cfg.get("max_details", 40))
    for job in jobs.values():
        if budget <= 0:
            break
        if keep and not keep(job):
            continue
        budget -= 1
        try:
            resp = http.get(job.extra_urls[0] or f"{SR_API}/{job.url.split('/')[-2]}/postings/{job.source_id}")
            resp.raise_for_status()
            sections = ((resp.json().get("jobAd") or {}).get("sections") or {})
            text = "\n".join(strip_html((sections.get(k) or {}).get("text", ""))
                             for k in ("jobDescription", "qualifications", "additionalInformation"))
            if text.strip():
                job.description = f"{job.description}\n{text}".strip()
                job.partial = False
                job.apply_email = find_apply_email(text)
        except (httpx.HTTPError, ValueError) as exc:
            log.info("SmartRecruiters details %s failed: %s", job.source_id, exc)
    for job in jobs.values():
        job.extra_urls = []
    return list(jobs.values())


_WORKPLACE = {"remote": "Remote", "hybrid": "Hybrid", "onsite": "Onsite", "on_site": "Onsite"}


def _pinpoint_board(entry) -> tuple[str, str]:
    """'careers.osapiens.com' or {host: ..., company: ...} -> (host, company name)."""
    if isinstance(entry, dict):
        host = str(entry.get("host") or "").strip()
        company = str(entry.get("company") or "")
    else:
        host, company = str(entry).strip(), ""
    host = host.removeprefix("https://").removeprefix("http://").split("/")[0]
    if not company:
        parts = host.split(".")
        company = parts[1] if parts[0] in ("careers", "jobs", "karriere") and len(parts) > 2 else parts[0]
    return host, company


def pinpoint(boards: list, http: httpx.Client | None = None) -> list[Job]:
    """Pinpoint career sites publish all open jobs at https://<host>/postings.json (osapiens and others)."""
    http = http or client()
    jobs = []
    for entry in boards:
        host, company = _pinpoint_board(entry)
        if not host:
            continue
        try:
            resp = http.get(f"https://{host}/postings.json")
            resp.raise_for_status()
            items = resp.json().get("data", [])
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            log.warning("Pinpoint site %s failed: %s", host, exc)
            continue
        for item in items:
            loc = item.get("location") or {}
            city = loc.get("city") or loc.get("name") or ""
            kind = (item.get("workplace_type") or "").lower()
            workplace = _WORKPLACE.get(kind, item.get("workplace_type_text") or "")
            sections = [
                f"Workplace: {workplace}" if workplace else "",
                item.get("employment_type_text") or "",
                strip_html(item.get("description") or ""),
            ]
            for name in ("key_responsibilities", "skills_knowledge_expertise"):
                if item.get(name):
                    sections.append(f"{item.get(name + '_header') or ''}\n{strip_html(item[name])}".strip())
            desc = "\n".join(x for x in sections if x)
            location = ", ".join(x for x in (city, loc.get("province") or "") if x)
            jobs.append(Job(
                source="pinpoint", source_id=str(item.get("id") or item.get("path") or ""),
                title=(item.get("title") or "").strip(), company=company, location=location,
                url=item.get("url") or f"https://{host}{item.get('path', '')}", description=desc,
                remote=kind == "remote", posted_at=parse_date(item.get("published_at") or item.get("created_at")),
                apply_email=find_apply_email(desc),
            ))
    return jobs
