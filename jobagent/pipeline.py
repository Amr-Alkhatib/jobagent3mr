"""Morning run: collect -> dedupe -> filter -> score -> draft the top N."""
from __future__ import annotations

from collections import Counter

import logging

from .config import Settings
from .db import Store, row_to_job
from . import referral
from .filters import apply_filters
from .models import Job
from .scoring import score_job
from .sources import arbeitsagentur, boards, careers, client, email_alerts

log = logging.getLogger("jobagent.pipeline")


def collect_all(settings: Settings) -> list[Job]:
    src = settings.section("sources", default={}) or {}
    search = settings.section("search", default={}) or {}
    role_keywords = settings.section("filters", "role_keywords", default=[]) or []
    jobs: list[Job] = []

    def run(name: str, fn):
        cfg = src.get(name)
        if not isinstance(cfg, dict) or not cfg.get("enabled", True):
            return
        try:
            found = fn()
            log.info("%-15s %4d jobs", name, len(found))
            print(f"  {name:<15} {len(found):>4} jobs")
            jobs.extend(found)
        except KeyboardInterrupt:  # Ctrl+C skips the slow source, not the whole run
            print(f"  {name:<15} skipped (Ctrl+C). Press Ctrl+C again quickly to stop everything.")
            import time
            time.sleep(1.5)
        except Exception as exc:  # one broken source must not stop the run
            log.exception("%s failed: %s", name, exc)

    with client() as http:
        run("arbeitsagentur", lambda: arbeitsagentur.collect(src["arbeitsagentur"], search, role_keywords, http))
        run("arbeitnow", lambda: boards.arbeitnow(src["arbeitnow"], http))
        run("adzuna", lambda: boards.adzuna(search, http))
        run("jooble", lambda: boards.jooble(search, http))
        for name, fn in (("greenhouse", careers.greenhouse), ("lever", careers.lever), ("personio", careers.personio)):
            ids = src.get(name) or []
            if ids:
                try:
                    found = fn(ids, http)
                    log.info("%-15s %4d jobs", name, len(found))
                    jobs.extend(found)
                except Exception as exc:
                    log.exception("%s failed: %s", name, exc)
        run("smartrecruiters", lambda: careers.smartrecruiters(src["smartrecruiters"], http, keep=_worth_details(settings)))
        run("pinpoint", lambda: careers.pinpoint(src["pinpoint"].get("sites") or [], http))
        run("email_alerts", lambda: email_alerts.collect(src["email_alerts"]))
    return jobs


def _worth_details(settings: Settings):
    """Only fetch full ads for student jobs in your area, remote, or at a referral company:
    fewer requests, same result."""
    from . import geo
    from .textutil import contains_term
    rules = settings.section("filters", default={}) or {}
    centers = [rules.get("home_city", "Heilbronn")] + list(rules.get("onsite_cities", []))
    radius = max(float(rules.get("home_radius_km", 30)), float(rules.get("onsite_radius_km", 25)))
    words = list(rules.get("role_keywords", [])) + (
        list(rules.get("internship_keywords", [])) if rules.get("include_internships") else [])
    refs = referral.load(settings.config)

    def keep(job: Job) -> bool:
        title = job.title.lower()
        if words and not any(contains_term(title, w) for w in words):
            return False
        return job.remote or bool(refs.match(job.company)) or bool(geo.nearest(job.location, centers, radius))
    return keep


def store_jobs(store: Store, jobs: list[Job]) -> int:
    return sum(store.upsert(j) for j in jobs)


def _reason_kind(reason: str) -> str:
    """Group reasons like "Location 'Berlin' is not..." under one heading."""
    if reason.startswith("Location"):
        return "Location not accepted and not remote"
    if reason.startswith("Title contains"):
        return "Title has an excluded word (senior, full-time, ...)"
    if reason.startswith("About") and "h/week" in reason:
        return "More hours per week than your limit"
    return reason


def filter_and_score(settings: Settings, store: Store, summary: Counter | None = None,
                     statuses: tuple[str, ...] = ("new",)) -> tuple[int, int]:
    """Filter and score new jobs. If summary is given, it counts the reasons for dropping
    (each dropped job counted once per distinct kind of reason)."""
    rules = settings.section("filters", default={}) or {}
    refs = referral.load(settings.config)
    kept = dropped = 0
    for row in store.by_status(*statuses):
        job = row_to_job(row)
        fr = apply_filters(job, rules, settings.profile, refs)
        if not fr.passed:
            store.update(row["key"], filter_reasons=fr.reasons, flags=fr.flags)
            store.set_status(row["key"], "filtered_out", "; ".join(fr.reasons))
            if summary is not None:
                summary.update({_reason_kind(r) for r in fr.reasons})
                summary[f"source:{job.source}"] += 1
            dropped += 1
            continue
        sc = score_job(job, fr, settings.profile)
        store.update(row["key"], flags=fr.flags, score=sc.total, score_breakdown=sc.breakdown, language=sc.language)
        store.set_status(row["key"], "scored", f"score {sc.total}")
        kept += 1
    return kept, dropped


def auto_letters(settings: Settings) -> int:
    """How many letters are written without asking (scoring.auto_letters; 0 = only on request)."""
    scoring = settings.section("scoring", default={}) or {}
    return int(scoring.get("auto_letters", 0) or 0)


def draft_candidates(settings: Settings, store: Store, limit: int | None = None) -> list[dict]:
    """The best scored jobs without a letter yet, at or above min_score_for_draft."""
    limit = auto_letters(settings) if limit is None else limit
    if limit <= 0:
        return []
    min_score = int(settings.section("scoring", "min_score_for_draft", default=40))
    return [r for r in store.by_status("scored") if (r["score"] or 0) >= min_score][:limit]


def draft_one(settings: Settings, store: Store, drafter, refs, row: dict) -> None:
    """Claude writes the letter, projects and screening answers for one job. Raises on failure."""
    from .documents import letter_text
    from .scoring import Score

    forced = (settings.section("llm", default={}) or {}).get("letter_language", "auto")
    job = row_to_job(row)
    language = (row["language"] or "de") if forced == "auto" else forced
    sc = Score(total=row["score"] or 0, breakdown=row["score_breakdown"] or [], language=language)
    draft = drafter.draft(job, sc, language, partner=refs.match(job.company))
    draft["cover_letter"] = letter_text(settings.profile, draft, language)
    store.update(row["key"], draft=draft, explanation=draft.get("explanation", ""))
    if row["status"] == "scored":
        store.set_status(row["key"], "drafted")


def draft_top(settings: Settings, store: Store, limit: int | None = None, keys: list[str] | None = None) -> int:
    """Draft letters for the best jobs, or for the jobs given by id. Stops at a connection error."""
    from .claude_code import ClaudeConnectionError
    from .llm import make_drafter

    if keys:
        candidates = [r for r in (store.get(k) for k in keys) if r]
    else:
        candidates = draft_candidates(settings, store, limit)
    if not candidates:
        return 0
    drafter = make_drafter(settings)
    refs = referral.load(settings.config)
    done = 0
    for row in candidates:
        try:
            draft_one(settings, store, drafter, refs, row)
            done += 1
        except ClaudeConnectionError as exc:
            # Every further job would fail the same way: stop and say why once
            print(f"Stopped drafting after {done} of {len(candidates)}: {exc}")
            break
        except Exception as exc:
            log.warning("Drafting %s failed: %s", row["key"], exc)
    return done
