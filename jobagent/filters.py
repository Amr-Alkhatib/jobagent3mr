"""Fixed rule filters. No AI here: every decision has a readable reason."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import geo
from . import referral as referral_mod
from .models import Job
from .textutil import contains_term

CEFR = {"a1": 1, "a2": 2, "b1": 3, "b2": 4, "c1": 5, "c2": 6, "native": 7, "muttersprache": 7}

REMOTE_PATTERNS = [
    r"\bremote\b", r"home[\s-]?office", r"\bmobiles arbeiten\b", r"\bortsunabhängig\b",
    r"work from home", r"\bwfh\b", r"\bvon zu hause\b",
]

FLUENT_GERMAN_PATTERNS = [
    r"(fließend\w*|fliessend\w*|verhandlungssicher\w*|sehr gut\w*|exzellent\w*|hervorragend\w*)\s+(\w+\s+){0,3}deutsch",
    r"deutsch\w*\s+(\w+\s+){0,3}(fließend|fliessend|verhandlungssicher|muttersprach\w*|c1|c2)\b",
    r"(sehr gute|exzellente|hervorragende|verhandlungssichere)\s+(\w+\s+){0,3}deutschkenntnisse",
    r"(fluent|fluently|native|business[- ]level|excellent|proficient|proficiency)\s+(\w+\s+){0,3}german",
    r"german\s+(\w+\s+){0,3}(fluent|fluency|native|c1|c2)\b",
    r"\b(c1|c2)\s*(level)?\s*(in\s+)?(german|deutsch)",
]
# "... ist nicht erforderlich", "no German needed", "German is a plus": not a requirement
_NOT_REQUIRED = re.compile(
    r"nicht\s+(zwingend\s+)?(erforderlich|notwendig|nötig|vorausgesetzt|verpflichtend|benötigt|gefordert)|"
    r"kein(e|en)?\s+(muss|voraussetzung|pflicht)|von vorteil|wünschenswert|wuenschenswert|ein plus|"
    r"not\s+(required|necessary|needed|mandatory|a must|essential)|no need|optional|nice[- ]to[- ]have|"
    r"\ba plus\b|an advantage|is a bonus|beneficial|preferred but"
)
_NEGATED_BEFORE = re.compile(r"(\bkein\w*|\bohne|\bno|\bnot|\bwithout)\s+(\w+\s+){0,2}$")

# Some office days, some home office. "Workplace: ..." is written by the career-feed sources.
HYBRID_PATTERNS = [
    r"\bhybrid", r"home[\s-]?office", r"\bmobile?s?\s+arbeit", r"\bremote\b", r"work from home",
    r"\bvon zu hause\b", r"flexible?\s+(work|arbeits)",
]

# Location words that mean the job is outside Germany
FOREIGN = (
    "spain", "spanien", "españa", "austria", "österreich", "switzerland", "schweiz", "france", "frankreich",
    "netherlands", "niederlande", "poland", "polen", "portugal", "italy", "italien", "czech", "tschechien",
    "united kingdom", "uk", "ireland", "usa", "united states", "india", "indien", "new york", "madrid",
    "barcelona", "vienna", "wien", "zurich", "zürich", "london", "paris", "amsterdam", "prague", "prag",
)

# "bis zu 20 Stunden", "15-20 h/Woche", "20 hours per week", "max. 20 Std."
_HOURS = re.compile(
    r"(?<![\d.,])(?:(\d{1,2})\s*(?:-|–|bis|to)\s*)?(\d{1,2})(?:[.,]\d)?\s*"
    r"(?:std\.?|stunden|h\b|hrs?\b|hours?|wochenstunden)(?![-–]\w)"
    r"(?:\s*(?:/|pro|per|in der|a|je)\s*(?:woche|week|wo\.?))?",
    re.I,
)
_WEEKLY = re.compile(r"woche|week|wöchentl|woechentl|wochenstunden|/\s*wo\b|monat|month", re.I)
_NOT_WEEKLY_AFTER = re.compile(r"^\W{0,3}(\w+\W+){0,2}?(tag|tägl|taegl|day|daily|pause|break|schicht|shift|vorher|"
                               r"vorlauf|im voraus|notice|frist|service|support|erreichbar|lieferung|delivery)", re.I)
_NOT_WEEKLY_BEFORE = re.compile(r"(nach|after|within|innerhalb( von)?|binnen|alle|every|rund um die|around the|"
                                r"erreichbar\w*|available|reachable)\s+$", re.I)
# Earlier in the same part of the sentence: "Support-Hotline 8h", "Schichten von 6 Stunden"
_NOT_WEEKLY_CONTEXT = re.compile(r"hotline|rufbereitschaft|bereitschaft|schicht|\bshifts?\b|pause|\bbreaks?\b|"
                                 r"reaktionszeit|response time|lieferzeit|öffnungszeit|opening hours|erreichbar", re.I)
_PART_BREAK = re.compile(r"[;,\n•|]|\.\s")

@dataclass
class FilterResult:
    passed: bool
    reasons: list[str] = field(default_factory=list)   # why it was dropped
    flags: list[str] = field(default_factory=list)     # kept, but you should know
    hours: int | None = None
    is_local: bool = False         # Heilbronn area
    is_onsite_city: bool = False   # another city you accept for onsite work
    is_remote: bool = False
    needs_fluent_german: bool = False
    is_internship: bool = False
    distance: str = ""             # e.g. "12 km from Heilbronn"
    is_hybrid: bool = False        # passed because it is hybrid at a referral company
    referral: str = ""             # name of the referral company, if the employer is one
    referral_boost: int = 0


def hours_per_week(text: str) -> int | None:
    """Weekly hours the ad states. Numbers that say "per week" win; daily hours, breaks,
    "24h service", "after 6 hours" and anything above 45 are ignored. Of what is left, the
    smallest upper bound counts ("20 h/week, 40 in the semester break" -> 20)."""
    text = text or ""
    weekly, other = [], []
    for m in _HOURS.finditer(text):
        upper = int(m.group(2))
        if not 4 <= upper <= 45:
            continue
        # Only the same part of the sentence counts: "6 Stunden, 20h/Woche" are two statements
        after = _PART_BREAK.split(text[m.end(): m.end() + 25])[0]
        before = _PART_BREAK.split(text[max(0, m.start() - 30): m.start()])[-1]
        stated_weekly = bool(_WEEKLY.search(m.group(0)) or _WEEKLY.search(after[:15]))
        if _NOT_WEEKLY_AFTER.search(after) or _NOT_WEEKLY_BEFORE.search(before):
            continue
        if not stated_weekly and _NOT_WEEKLY_CONTEXT.search(before):
            continue
        (weekly if stated_weekly else other).append(upper)
    bounds = weekly or other
    return min(bounds) if bounds else None


# A sentence lists several things; "optional" only counts for the part about German:
# "Sehr gute Deutsch- und Englischkenntnisse, SQL von Vorteil" still demands German.
_CLAUSE_SPLIT = re.compile(r",|\s(?:but|aber|jedoch|sowie|while|whereas|however|während)\s")
# The next part still talks about German: "Fließendes Deutsch, wäre von Vorteil", ", which is a plus"
_REFERS_BACK = re.compile(r"(ist|sind|wäre|wären|is|are|would be|which|that|was|wird|werden)\b")


def _clause(text: str) -> str:
    return " ".join(re.sub(r"[:()\[\]/–-]", " ", text).split()) + " "


def _optional_part(part: str) -> bool:
    part = part.strip()
    return bool(part) and bool(_REFERS_BACK.match(part) or _NOT_REQUIRED.match(part)) and bool(_NOT_REQUIRED.search(part))


def needs_fluent_german(text: str) -> bool:
    """True when the ad asks for fluent / C1+ German, unless the part of the sentence about German
    says it is optional (another skill marked "a plus" in the same sentence does not count)."""
    for sentence in re.split(r"[.!?;\n•]+", (text or "").lower()):
        parts = [_clause(p) for p in _CLAUSE_SPLIT.split(sentence)]
        for i, part in enumerate(parts):
            following = parts[i + 1] if i + 1 < len(parts) else ""
            for pattern in FLUENT_GERMAN_PATTERNS:
                for m in re.finditer(pattern, part):
                    if _NEGATED_BEFORE.search(part[: m.start()]):
                        continue
                    if _NOT_REQUIRED.search(part) or _optional_part(following):
                        continue
                    return True
    return False


def is_remote(job: Job) -> bool:
    if job.remote:
        return True
    head = f"{job.title} {job.location}".lower()
    if any(re.search(p, head) for p in REMOTE_PATTERNS):
        return True
    # In the body only strong statements count; "partly remote" for an office job does not
    strong = r"(100\s*%|fully|vollständig|komplett|full|rein)\s*(remote|home[\s-]?office|mobil)"
    return re.search(strong, job.description.lower()) is not None


def is_hybrid(job: Job) -> bool:
    """Mixed office and home work (or remote). Generous on purpose: used only for referral companies."""
    body = job.description.lower()
    if re.search(r"workplace:\s*onsite", body):
        return False
    if re.search(r"\bhybrid", f"{job.title} {job.location}".lower()):
        return True
    return any(re.search(p, body) for p in HYBRID_PATTERNS)


def in_germany(job: Job) -> bool:
    where = (job.location or job.description[:300]).lower()
    if any(contains_term(where, w) for w in FOREIGN):
        return False
    if "germany" in where or "deutschland" in where:
        return True
    return bool(geo.places_in(job.location or ""))


def apply_filters(job: Job, rules: dict, profile: dict,
                  referrals: "referral_mod.Settings | None" = None) -> FilterResult:
    res = FilterResult(passed=True)
    ref = referrals.match(job.company) if referrals else None
    if ref:
        res.referral = ref.name
        res.referral_boost = referrals.boost
        res.flags.append(referral_mod.flag_text(ref))
    title = job.title.lower()
    text = job.text.lower()

    # 1. Role type: working student / tutoring (and internships, if you allow them)
    role_words = rules.get("role_keywords", [])
    intern_words = rules.get("internship_keywords", []) if rules.get("include_internships", False) else []
    if any(contains_term(title, k) for k in role_words):
        pass
    elif any(contains_term(title, k) for k in intern_words):
        res.is_internship = True
        res.flags.append("Internship: often full-time for some months; check that it fits your semester")
    elif any(contains_term(text[:1500], k) for k in role_words):
        res.flags.append("Role type mentioned only in the text, not the title")
    else:
        res.reasons.append("Not a working-student or tutoring role")

    for word in rules.get("exclude_title_keywords", []):
        if contains_term(title, word):
            res.reasons.append(f"Title contains '{word}'")

    # 2. Location: Heilbronn area, an accepted onsite city (with radius), or remote
    places = [p.lower() for p in rules.get("local_places", ["heilbronn"])]
    loc = job.location.lower()
    where = job.location or job.description[:600]
    home = rules.get("home_city", "Heilbronn")
    near_home = geo.nearest(where, [home], float(rules.get("home_radius_km", 30)))
    res.is_local = bool(near_home) or any(contains_term(loc, p) for p in places) or (
        not loc and any(contains_term(text[:600], p) for p in places)
    )
    cities = rules.get("onsite_cities", [])
    near_city = None if res.is_local else geo.nearest(where, cities, float(rules.get("onsite_radius_km", 25)))
    res.is_onsite_city = not res.is_local and (bool(near_city) or any(contains_term(loc, c.lower()) for c in cities) or (
        not loc and any(contains_term(text[:600], c.lower()) for c in cities)))
    hit = near_home or near_city
    if hit:
        res.distance = f"{hit[1]:g} km from {hit[0]}"
    res.is_remote = is_remote(job)
    accepted = res.is_local or res.is_onsite_city or (rules.get("allow_remote", True) and res.is_remote)
    if not accepted and ref and referrals.anywhere_in_germany and in_germany(job) and (
            res.is_remote or is_hybrid(job)):
        # Referral companies: remote or hybrid jobs count wherever in Germany they are based
        accepted = True
        if not res.is_remote:
            res.is_hybrid = True
            res.flags.append(f"Hybrid, based in {job.location or 'another city'}: ask how many office days "
                             "they expect and whether you can work mostly remotely")
    if not accepted:
        if not loc and job.partial:
            res.flags.append("Location unknown, check the ad")
        else:
            res.reasons.append(f"Location '{job.location or 'unknown'}' is not in your accepted cities and not remote")

    # 3. Hours
    res.hours = hours_per_week(job.description)
    limit = int(rules.get("max_hours_per_week", 20))
    if res.hours is not None and res.hours > limit:
        res.reasons.append(f"About {res.hours} h/week, above your {limit} h limit")
    elif res.hours is None:
        res.flags.append("Weekly hours not stated")

    # 4. Fluent German
    res.needs_fluent_german = needs_fluent_german(job.description)
    if res.needs_fluent_german:
        own = CEFR.get(str(profile.get("languages", {}).get("german", "")).lower(), 0)
        if own < CEFR["c1"]:
            if rules.get("fluent_german", "flag") == "reject":
                res.reasons.append("Requires fluent German")
            else:
                res.flags.append("Requires fluent German (above your level)")

    if job.partial and not job.description:
        res.flags.append("Only the alert teaser is available; open the ad for details")

    res.passed = not res.reasons
    return res
