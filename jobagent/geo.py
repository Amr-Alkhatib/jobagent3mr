"""Turn a job's location text into places with coordinates, and measure distances.

This lets the filter accept "Neuenstadt am Kocher" or "Walldorf" because they are close to
Heilbronn or Mannheim, without you listing every town by hand. Offline: the place list ships
with the code (jobagent/data/places_de.txt, from GeoNames, CC BY 4.0).
"""
from __future__ import annotations

import math
import re
from functools import lru_cache
from importlib import resources

Place = tuple[str, float, float]  # name, lat, lon

# Words that are not a place (work mode, country, state, LinkedIn region words)
_NOISE = re.compile(
    r"\b(on-?site|vor ort|hybrid|remote|home[\s-]?office|germany|deutschland|de|"
    r"baden-w(ü|ue)rttemberg|bw|bayern|bavaria|hessen|hesse|rheinland-pfalz|nordrhein-westfalen|"
    r"greater|area|region|metropolregion|metropolitan|und umgebung|umgebung|area of|eu|europe|"
    r"european economic area|deutschlandweit|bundesweit)\b",
    re.I,
)
_SPLIT = re.compile(r"\s*(?:[,;/|·•()\[\]]|\s-\s|\s–\s|\bund\b|\band\b|\boder\b|\bor\b)\s*", re.I)


def _key(name: str) -> str:
    s = name.lower().replace("ß", "ss").replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    s = s.replace("st.", "sankt").replace("-", " ")
    return " ".join(s.split())


@lru_cache(maxsize=1)
def _index() -> dict[str, tuple[float, float, int, str]]:
    idx: dict[str, tuple[float, float, int, str]] = {}
    text = resources.files("jobagent.data").joinpath("places_de.txt").read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, lat, lon, pop, alias = (line.split("|") + [""] * 5)[:5]
        entry = (float(lat), float(lon), int(pop or 0), name)
        for n in filter(None, (name, alias)):
            k = _key(n)
            if k not in idx or entry[2] > idx[k][2]:  # same name twice: keep the bigger town
                idx[k] = entry
    return idx


def lookup(name: str) -> Place | None:
    hit = _index().get(_key(name))
    return (hit[3], hit[0], hit[1]) if hit else None


def places_in(text: str) -> list[Place]:
    """All known places named in a location string like 'Walldorf, BW (Hybrid) · Germany'."""
    found: list[Place] = []
    for part in _SPLIT.split(text or ""):
        part = _NOISE.sub(" ", part)
        part = re.sub(r"\d{5}", " ", part)  # postal codes
        words = part.replace("-", " ").split()
        if not words:
            continue
        # Longest match first: "Frankfurt am Main", then "Stuttgart" from "Stuttgart Vaihingen"
        for n in range(len(words), 0, -1):
            hit = lookup(" ".join(words[:n]))
            if hit:
                if hit not in found:
                    found.append(hit)
                break
    return found


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def nearest(text: str, centers: list[str], radius_km: float) -> tuple[str, float] | None:
    """(center, km) for the closest center within radius of any place in text, else None."""
    best = None
    spots = places_in(text)
    for c in centers:
        cp = lookup(c)
        if not cp:
            continue
        for p in spots:
            d = distance_km((p[1], p[2]), (cp[1], cp[2]))
            if d <= radius_km and (best is None or d < best[1]):
                best = (cp[0], round(d, 1))
    return best
