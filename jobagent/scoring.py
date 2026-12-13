"""Rule-based match score (0-100) against your profile.

Same idea as Wanderly: fixed, reproducible rules compute the number and keep
a per-factor breakdown; the LLM later only explains it, never changes it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .filters import CEFR, FilterResult
from .models import Job
from .textutil import contains_term, detect_language

MAX_SKILL_POINTS = 45


@dataclass
class Score:
    total: int
    breakdown: list[dict] = field(default_factory=list)  # {"factor", "points", "detail"}
    matched_skills: list[str] = field(default_factory=list)
    language: str = "de"

    def add(self, factor: str, points: int, detail: str) -> None:
        self.breakdown.append({"factor": factor, "points": points, "detail": detail})


def score_job(job: Job, fr: FilterResult, profile: dict, now: datetime | None = None) -> Score:
    now = now or datetime.now()
    title = job.title.lower()
    text = job.text.lower()
    lang = detect_language(job.description or job.title)
    s = Score(total=0, language=lang)

    # Skills (max 45): weight x2 in the title, x1 in the text, scaled to the max
    skills: dict = profile.get("skills", {}) or {}
    possible = sum(int(w) for w in skills.values()) or 1
    raw = 0
    for skill, weight in skills.items():
        weight = int(weight)
        if contains_term(title, skill):
            raw += weight * 2
            s.matched_skills.append(skill)
        elif contains_term(text, skill):
            raw += weight
            s.matched_skills.append(skill)
    # A typical ad names a third of your skills; reaching that gives full points
    skill_pts = min(MAX_SKILL_POINTS, round(raw / max(possible / 3, 1) * MAX_SKILL_POINTS))
    s.add("Skills", skill_pts,
          f"Matches {', '.join(s.matched_skills)}" if s.matched_skills else "None of your listed skills appear")

    # Role type (15)
    if fr.is_internship:
        s.add("Role type", 8, "Internship (working-student or tutoring roles score higher)")
    else:
        s.add("Role type", 15 if "Not a working-student or tutoring role" not in fr.reasons else 0,
              "Working-student or tutoring role")

    # Location (15)
    if fr.is_local:
        s.add("Location", 15, f"In the Heilbronn area ({job.location}{', ' + fr.distance if fr.distance else ''})")
    elif fr.is_onsite_city:
        s.add("Location", 10, f"Onsite in {job.location}{' (' + fr.distance + ')' if fr.distance else ''}, a city you accept")
    elif fr.is_remote:
        s.add("Location", 12, "Remote")
    elif fr.is_hybrid:
        s.add("Location", 6, f"Hybrid, based in {job.location}: some office days there")
    else:
        s.add("Location", 0, "Location unclear")

    # Hours (5)
    if fr.hours is not None:
        s.add("Hours", 5, f"About {fr.hours} h/week")

    # Language fit (10, or -15)
    own_de = CEFR.get(str(profile.get("languages", {}).get("german", "")).lower(), 0)
    own_en = CEFR.get(str(profile.get("languages", {}).get("english", "")).lower(), 0)
    if fr.needs_fluent_german and own_de < CEFR["c1"]:
        s.add("Language", -15, "Asks for fluent German, above your level")
    elif not (job.description or "").strip():
        # Only the title is known (alert emails, ads not read in full): no language bonus either way
        s.add("Language", 0, f"Only the title is known; it looks {'English' if lang == 'en' else 'German'}")
    elif lang == "en" and own_en >= CEFR["b2"]:
        s.add("Language", 10, "Ad is in English")
    elif lang == "de" and own_de >= CEFR["b1"]:
        s.add("Language", 6, "German ad without a fluency demand")
    else:
        s.add("Language", 0, "")

    # Field of study (5)
    study = [k for k in profile.get("study_keywords", []) if contains_term(text, k)]
    if study:
        s.add("Field of study", 5, f"Mentions {', '.join(study[:3])}")

    # Freshness (5)
    if job.posted_at:
        age = (now - job.posted_at).days
        if age <= 3:
            s.add("Freshness", 5, f"Posted {max(age, 0)} days ago")
        elif age <= 7:
            s.add("Freshness", 3, f"Posted {age} days ago")

    # Referral company (config.yaml -> referral_companies)
    if fr.referral:
        s.add("Referral", fr.referral_boost, f"{fr.referral}: you can ask for a referral")

    # Topics you want to avoid (-10 each)
    for word in profile.get("avoid_keywords", []):
        if contains_term(text, word):
            s.add("Avoid", -10, f"Mentions '{word}'")

    if job.partial and not job.description:
        s.add("Info", 0, "Scored on title only; the full ad may score differently")

    s.total = max(0, min(100, sum(b["points"] for b in s.breakdown)))
    return s
