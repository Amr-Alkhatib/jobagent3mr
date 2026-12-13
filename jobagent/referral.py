"""Companies where you can ask someone for a referral (config.yaml -> referral_companies).

Jobs there get extra points, a reminder in the digest to ask for the referral before applying,
and (if you allow it) remote or hybrid jobs there pass the location filter anywhere in Germany.
Cover letters never mention a university partnership, and name a referrer only once you add one.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .textutil import contains_term, normalize

FLAG_PREFIX = "Referral possible"


@dataclass
class Company:
    name: str
    match: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    referrer: str = ""      # who referred you, once someone has; the letter names them only then


@dataclass
class Settings:
    companies: list[Company] = field(default_factory=list)
    boost: int = 10
    anywhere_in_germany: bool = True   # remote or hybrid jobs pass the location filter anywhere in DE

    def match(self, company: str) -> Company | None:
        """The referral company a job's employer name belongs to, if any."""
        name = normalize(company)
        if not name:
            return None
        for c in self.companies:
            if any(contains_term(name, normalize(x)) for x in c.exclude if x):
                continue
            if any(contains_term(name, normalize(x)) for x in (c.match or [c.name]) if x):
                return c
        return None


def load(config: dict) -> Settings:
    """Read the referral_companies section. Accepts a plain list of names too."""
    raw = (config or {}).get("referral_companies") or {}
    if isinstance(raw, list):
        raw = {"companies": raw}
    companies = []
    for entry in raw.get("companies") or []:
        if isinstance(entry, str):
            entry = {"name": entry}
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        companies.append(Company(
            name=str(entry["name"]),
            match=[str(x) for x in entry.get("match") or [entry["name"]]],
            exclude=[str(x) for x in entry.get("exclude") or []],
            referrer=str(entry.get("referrer") or ""),
        ))
    return Settings(companies=companies, boost=int(raw.get("boost", 10)),
                    anywhere_in_germany=bool(raw.get("remote_or_hybrid_anywhere_in_germany", True)))


def flag_text(c: Company) -> str:
    if c.referrer:
        return f"{FLAG_PREFIX} at {c.name}: tell {c.referrer} before you apply, so they can refer you"
    return f"{FLAG_PREFIX} at {c.name}: ask your contact there for a referral before you apply"


def is_referral_flag(flag: str) -> bool:
    return flag.startswith(FLAG_PREFIX)


def letter_note(c: Company | None) -> str:
    """Instructions for the cover letter. Never a partnership; a referral only if you named the referrer."""
    lines = ["Do not mention any partnership or cooperation between the company and the student's university."]
    if c is not None and c.referrer:
        lines.append(f"{c.referrer} referred the student. Mention that in paragraph 1 in one short clause.")
    else:
        lines.append("Do not claim a referral and do not name any contact at the company.")
    return "\n".join(lines)
