"""Gaps in a letter ([TODO: ...] and [...]): cleared before Apply for me or Send email sends it.

Only in the apply_for_me mode (and later autopilot). Assist never changes your letter: it stops at a
gap and tells you. For each gap, in this order:

1. Fill from your data: the fact the gap names, when profile.yaml, its screening_facts or config.yaml
   has it (start date, hours, address, semester, graduation, languages, work permit, salary, ...).
2. Ask once: a fact the ad asks for that you have not given (salary expectation, earliest start date,
   ...) is asked once in the terminal. Your answer is saved to screening_facts in profile.yaml and used
   for every later letter. The same question is never asked twice: data/profile_gaps.json remembers it,
   also when you skip it (then the sentence is rewritten without it).
3. Rewrite: anything else (a fact that is not in your data and the ad does not ask for, or a gap the
   rules cannot name) goes to Claude, which fills it only with a fact from your profile or CV, or
   rewrites the sentence so it no longer needs it. It never makes a fact up.

Then the letter is checked again: no gap left, every number in it appears in your profile, CV or the
ad, and (when anything changed) Claude lists any statement about you that your profile, screening
facts or CV do not support. Each sentence that fails becomes a short question in the terminal: "Is it
true? [y/N]" (yes keeps it, and you can save it for every later letter; no has it rewritten without
that statement), or for a gap, what goes there. Then it goes on. Without a terminal (a background run)
it stops and shows the sentence; nothing is sent. Every changed sentence, before and after, and every
sentence you confirmed goes into the job's history.

`jobagent profile gaps` lists the facts letters have needed that you have not given, and asks for
them in one go.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import yaml

# ---------- finding gaps ----------

GAP_BRACKET = re.compile(r"\[\s*(?:todo|tbd|xxx)\b\s*:?\s*([^\]\n]*)\]?|\[\s*(?:\.\.\.|…)\s*\]?", re.I)
GAP_BARE = re.compile(r"\b(?:TODO|TBD)\b")   # upper case only: "a todo-list app" is not a gap


@dataclass
class Gap:
    start: int
    end: int
    hint: str          # the words after "TODO:", or "" for [...]


def find_gaps(text: str) -> list[Gap]:
    text = text or ""
    out = [Gap(m.start(), m.end(), (m.group(1) or "").strip()) for m in GAP_BRACKET.finditer(text)]
    for m in GAP_BARE.finditer(text):
        if not any(g.start <= m.start() < g.end for g in out):
            out.append(Gap(m.start(), m.end(), ""))
    return sorted(out, key=lambda g: g.start)


def has_gaps(text: str) -> bool:
    return bool(find_gaps(text))


_ABBREV = re.compile(r"(?:\b[A-Za-zÄÖÜäöü]\.|\b(?:z\.\s?B|d\.\s?h|u\.\s?a|bzw|ca|Dr|Prof|Nr|Str|evtl|ggf|inkl|vgl|"
                     r"B\.\s?Sc|M\.\s?Sc|B\.\s?A|M\.\s?A|e\.\s?g|i\.\s?e|etc|approx|Mio|Mrd|Jan|Feb|Mär|Apr|Jun|Jul|"
                     r"Aug|Sep|Sept|Okt|Oct|Nov|Dez|Dec)\.)$")


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of every sentence: blank lines and line breaks end one, so do . ! ? before a space
    (but not after an abbreviation such as "z. B." or "B.Sc.")."""
    spans = []
    for block in re.finditer(r"[^\n]+", text):
        start = block.start()
        for m in re.finditer(r"(?<=[.!?])\s+", block.group(0)):
            cut = block.start() + m.start()
            if _ABBREV.search(text[start:cut]):
                continue
            spans.append((start, cut))
            start = block.start() + m.end()
        spans.append((start, block.end()))
    return [(a, b) for a, b in spans if text[a:b].strip()]


def gap_sentences(text: str) -> list[str]:
    gaps = find_gaps(text)
    return [text[a:b] for a, b in sentence_spans(text) if any(a <= g.start < b for g in gaps)]


# ---------- your facts ----------

@dataclass(frozen=True)
class Fact:
    key: str                 # the screening_facts name your answer is saved under
    en: str
    de: str
    hint: str                # words in a gap (or right next to it) that name this fact
    ad: str | None           # words in a job ad that ask for it
    sources: tuple[str, ...]
    literal: bool = True     # False: a sentence of yours, not a value; Claude works it into the letter


FACTS = (
    Fact("start_date", "earliest start date", "frühester Eintrittstermin",
         r"start|beginn|eintritt|verfügbar ab|available from|earliest|frühest|ab wann",
         r"eintrittstermin|frühestmöglich\w*\s+(eintritt|start|beginn)|starttermin|earliest\s+(possible\s+)?start|"
         r"start(ing)?\s+date|when\s+can\s+you\s+start|ab\s+wann|wann\s+können\s+sie",
         ("sf.start_date", "sf.earliest_start", "profile.available_from")),
    Fact("hours_per_week", "weekly hours", "Wochenstunden",
         r"stunden|hours|arbeitszeit|working time|pensum",
         r"wochenstunden|stunden\s+(pro|die|in\s+der)\s+woche|stunden/woche|hours\s+(per|a)\s+week|weekly\s+hours|"
         r"wie\s+viele\s+stunden|how\s+many\s+hours",
         ("sf.hours_per_week", "sf.hours", "profile.hours_per_week", "config.filters.max_hours_per_week")),
    Fact("salary_expectation", "salary expectation", "Gehaltsvorstellung",
         r"gehalt|salary|vergütung|lohn|compensation|\bpay\b",
         r"gehaltsvorstellung|gehaltswunsch|vergütungsvorstellung|lohnvorstellung|salary\s+expectation|"
         r"expected\s+salary|desired\s+salary|salary\s+requirement",
         ("sf.salary_expectation", "sf.salary")),
    Fact("work_permit", "work permit", "Arbeitserlaubnis",
         r"arbeitserlaubnis|aufenthalt|visum|visa|work ?permit|right to work|work authori",
         r"arbeitserlaubnis|aufenthaltstitel|aufenthaltserlaubnis|work\s+permit|right\s+to\s+work|"
         r"work\s+authori[sz]ation|visa\s+sponsorship",
         ("sf.work_permit",)),
    Fact("expected_graduation", "expected graduation", "voraussichtlicher Studienabschluss",
         r"abschlussdatum|studienende|studienabschluss|graduat",
         r"voraussichtliche[nrs]?\s+(studien)?abschluss|expected\s+graduation|graduation\s+date",
         ("sf.expected_graduation", "profile.education.expected_graduation")),
    Fact("semester", "current semester", "aktuelles Fachsemester", r"semester",
         r"fachsemester|current\s+semester|in\s+welchem\s+semester",
         ("sf.semester", "profile.education.semester")),
    Fact("address", "postal address", "Anschrift", r"adresse|anschrift|address|straße|strasse", None,
         ("sf.address", "profile.address")),
    Fact("languages", "language levels", "Sprachkenntnisse",
         r"sprachkenntnis|sprachniveau|language|deutschkenntnis|englischkenntnis|cefr",
         r"sprachkenntnisse|language\s+(skills|level)|deutschkenntnisse|german\s+(skills|level)",
         ("sf.languages", "profile.languages")),
    Fact("gpa", "grade average", "Notendurchschnitt",
         r"notendurchschnitt|durchschnittsnote|\bnote\b|\bgpa\b|\bgrade\b",
         r"notendurchschnitt|\bgpa\b|grade\s+point\s+average|durchschnittsnote",
         ("sf.gpa", "profile.education.gpa")),
    Fact("university", "university", "Hochschule", r"universität|university|hochschule", None,
         ("profile.education.university",)),
    Fact("degree", "degree programme", "Studiengang", r"studiengang|studienfach|\bdegree\b|field of study", None,
         ("profile.education.degree",)),
    Fact("phone", "phone number", "Telefonnummer", r"telefon|phone|handy|mobil", None, ("profile.phone",)),
    Fact("email", "email address", "E-Mail-Adresse", r"e-?mail", None, ("profile.email",)),
    Fact("on_site", "on-site days and commute", "Präsenztage und Anfahrt",
         r"vor ort|on.?site|präsenz|in the office|im büro|office days|pendel|commut|anfahrt|hybrid|homeoffice|"
         r"home office|remote",
         r"präsenzpflicht|(?:vor\s*ort|on.?site|im\s+büro|in\s+(?:the|our)\s+office|präsenz)[^.\n]{0,80}?"
         r"(?:\b(?:\d|ein|zwei|drei|vier|one|two|three|four)\b\s*(?:tage?n?|days?)|zweimal|dreimal|twice|\b[23]x)|"
         r"(?:\b(?:\d|ein|zwei|drei|vier|one|two|three|four)\b\s*(?:tage?n?|days?)|zweimal|dreimal|twice|\b[23]x)"
         r"[^.\n]{0,80}?(?:vor\s*ort|on.?site|im\s+büro|in\s+(?:the|our)\s+office|präsenz)",
         ("sf.on_site", "sf.on_site_days", "sf.commute"), literal=False),
)
BY_KEY = {f.key: f for f in FACTS}

_LANG_DE = {"german": "Deutsch", "english": "Englisch", "french": "Französisch", "spanish": "Spanisch",
            "italian": "Italienisch", "arabic": "Arabisch", "turkish": "Türkisch", "russian": "Russisch",
            "chinese": "Chinesisch", "polish": "Polnisch", "portuguese": "Portugiesisch", "dutch": "Niederländisch"}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9äöüß]+", " ", (text or "").lower()).split())


def _lookup(settings, source: str):
    kind, _, path = source.partition(".")
    if kind == "sf":
        return (settings.profile.get("screening_facts") or {}).get(path)
    if kind == "config":
        return settings.section(*path.split("."))
    if path == "address":
        fd = settings.profile.get("form_data") or {}
        street, plz = fd.get("street"), fd.get("postal_code")
        city = settings.profile.get("city") or fd.get("city")
        return ", ".join(x for x in (street, " ".join(str(y) for y in (plz, city) if y)) if x) if street else None
    node = settings.profile
    for part in path.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def format_value(value, language: str) -> str:
    """A fact as it goes into a letter: dates in the letter's language, language levels as words."""
    from .documents import format_date

    if isinstance(value, dict):   # languages: {german: B2, english: C1}
        names = (lambda k: _LANG_DE.get(k.lower(), k.title())) if language == "de" else (lambda k: k.title())
        return ", ".join(f"{names(k)} ({v})" for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value)
    if isinstance(value, (date, datetime)):
        return format_date(value if isinstance(value, date) else value.date(), language)
    text = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            return format_date(date.fromisoformat(text), language)
        except ValueError:
            return text
    return text


def fact_value(settings, fact: Fact) -> str:
    """Your value for a fact ('' when you have not given it). Placeholders count as not given."""
    for source in fact.sources:
        value = _lookup(settings, source)
        if value in (None, "", [], {}) or "TODO" in str(value):
            continue
        return str(value) if not isinstance(value, (dict, list, tuple, date, datetime)) else value
    return ""


def fact_for(settings, hint: str, context: str = "") -> tuple[Fact | None, str]:
    """(fact, key) a gap needs: from its hint, else from the words right around it. An own
    screening_facts entry whose name is in the hint wins. Ambiguous or unknown: (None, '')."""
    words = _norm(hint)
    if words:
        for key in (settings.profile.get("screening_facts") or {}):
            if _norm(key.replace("_", " ")) and _norm(key.replace("_", " ")) in words:
                return BY_KEY.get(key) or Fact(key, key.replace("_", " "), key.replace("_", " "), "", None,
                                               (f"sf.{key}",)), key
    text = hint or context
    hits = [f for f in FACTS if re.search(f.hint, text, re.I)]
    return (hits[0], hits[0].key) if len(hits) == 1 else (None, "")


def ad_asks(fact: Fact, ad: str) -> bool:
    return bool(fact.ad and re.search(fact.ad, ad or "", re.I))


# ---------- what was asked before (data/profile_gaps.json) ----------

def _memory_path(settings) -> Path:
    return settings.data_dir / "profile_gaps.json"


def load_memory(settings) -> dict:
    try:
        mem = json.loads(_memory_path(settings).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        mem = {}
    mem.setdefault("asked", {})     # fact key -> "answered" | "skipped" (never asked again by Apply for me)
    mem.setdefault("needed", {})    # fact key or "?hint" -> job keys whose letters needed it
    return mem


def save_memory(settings, mem: dict) -> None:
    _memory_path(settings).write_text(json.dumps(mem, ensure_ascii=False, indent=2), encoding="utf-8")


def _needed(mem: dict, key: str, job: str) -> None:
    jobs = mem["needed"].setdefault(key, [])
    if job and job not in jobs:
        jobs.append(job)


# ---------- saving an answer to profile.yaml ----------

def save_screening_fact(settings, key: str, value: str) -> None:
    """Writes `key: "value"` under screening_facts in profile.yaml, keeping every comment and line
    order, and updates the loaded profile. Raises if the file would not read back the same."""
    path = settings.root / "profile.yaml"
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    entry = f"{key}: {json.dumps(value, ensure_ascii=False)}\n"
    head = next((i for i, line in enumerate(lines) if re.match(r"screening_facts:\s*(\{\s*\})?\s*(#.*)?$", line)), None)
    if head is None:
        new = text + ("" if text.endswith("\n") or not text else "\n") + "\nscreening_facts:\n  " + entry
    else:
        lines[head] = "screening_facts:\n"
        end, indent, found = head + 1, "  ", None
        for i in range(head + 1, len(lines)):
            line = lines[i]
            if line.strip() and not line[0].isspace() and not line.lstrip().startswith("#"):
                break
            if line.strip() and not line.lstrip().startswith("#"):
                indent = line[: len(line) - len(line.lstrip())]
                end = i + 1
                if re.match(rf"\s+{re.escape(key)}\s*:", line):
                    found = i
        if found is not None:
            lines[found] = indent + entry
        else:
            lines.insert(end, indent + entry)
        new = "".join(lines)
    data = yaml.safe_load(new) or {}
    if str((data.get("screening_facts") or {}).get(key)) != str(value):
        raise RuntimeError(f"Could not save {key} to profile.yaml safely; add it under screening_facts yourself.")
    path.write_text(new, encoding="utf-8")
    settings.profile.setdefault("screening_facts", {})
    if not isinstance(settings.profile["screening_facts"], dict):
        settings.profile["screening_facts"] = {}
    settings.profile["screening_facts"][key] = value


# ---------- the checks ----------

_NUMBER = re.compile(r"\d+(?:[.,:/]\d+)*")


def _number_forms(text: str) -> set[str]:
    out = set()
    for tok in _NUMBER.findall(text or ""):
        out.add(re.sub(r"[.,:/]", "", tok))
        out.update(g.lstrip("0") or "0" for g in re.split(r"[.,:/]", tok))
    return out


def unsupported_numbers(letter: str, data: str) -> list[tuple[str, str]]:
    """(number, sentence) for every number in the letter that is not in your data or the ad."""
    known = _number_forms(data)
    out = []
    for a, b in sentence_spans(letter):
        sentence = letter[a:b]
        for tok in _NUMBER.findall(sentence):
            whole = re.sub(r"[.,:/]", "", tok)
            parts = [g.lstrip("0") or "0" for g in re.split(r"[.,:/]", tok)]
            if whole not in known and not all(p in known for p in parts):
                out.append((tok, sentence.strip()))
    return out


def data_text(settings, cv_text: str, ad: str) -> str:
    """Everything a number in the letter may come from: your profile, CV, config limits and the ad."""
    return "\n".join([yaml.safe_dump(settings.profile, allow_unicode=True), cv_text or "", ad or "",
                      str(settings.section("filters", "max_hours_per_week", default="") or ""),
                      date.today().isoformat()])


class LetterStop(SystemExit):
    """Nothing is sent: the message names the sentence."""


@dataclass
class Fixed:
    text: str
    changes: list[dict] = field(default_factory=list)   # {"how", "before", "after"}


def _ask_once(ask, prompt: str) -> str | None:
    try:
        return ask(prompt)
    except EOFError:      # no terminal (a background run): it cannot ask now
        return None


def fix_letter(settings, row: dict, text: str, language: str, ask=input, drafter=None) -> Fixed:
    """Clears every gap in `text` (see the module text). Raises LetterStop when it cannot."""
    mem = load_memory(settings)
    ad = row.get("description") or ""
    spans = sentence_spans(text)
    gaps = find_gaps(text)
    if not gaps:
        return Fixed(text)
    new_sentences: dict[int, str] = {}         # span index -> new sentence
    how: dict[int, list[str]] = {}
    claude_items: list[dict] = []
    uses: dict[int, list[str]] = {}            # span index -> facts of yours Claude words into it
    for idx, (a, b) in enumerate(spans):
        inside = [g for g in gaps if a <= g.start < b]
        if not inside:
            continue
        pieces, pos, todo = [], a, []          # rebuild the sentence with the gaps we can fill
        for g in inside:
            pieces.append(text[pos:g.start])
            context = text[max(a, g.start - 40):min(b, g.end + 40)]
            fact, key = fact_for(settings, g.hint, context)
            value = fact_value(settings, fact) if fact else ""
            if fact and not value and ad_asks(fact, ad) and key not in mem["asked"]:
                answer = _ask_once(ask, f"The ad asks for your {fact.en}. What should the letter say? "
                                        "(saved for every later letter; [Enter] leaves it out): ")
                if answer is None:
                    raise LetterStop(f"The ad asks for your {fact.en} and there is no terminal to ask you. "
                                     "Run `jobagent profile gaps` once, then try again. Nothing was sent.")
                answer = answer.strip()
                mem["asked"][key] = "answered" if answer else "skipped"
                save_memory(settings, mem)
                if answer:
                    save_screening_fact(settings, key, answer)
                    value = answer
            if fact and value and fact.literal:
                pieces.append(format_value(value, language))
                how.setdefault(idx, []).append(f"filled from your {fact.en}")
            else:
                pieces.append(text[g.start:g.end])
                todo.append({"hint": g.hint, "fact": fact.en if fact else "", "known": bool(fact and value)})
                if key or g.hint:
                    _needed(mem, key or "?" + _norm(g.hint), row["key"])
            pos = g.end
        pieces.append(text[pos:b])
        filled = "".join(pieces)
        new_sentences[idx] = filled
        if todo:
            rewrite = all(t["fact"] and not t["known"] for t in todo)
            uses[idx] = [t["fact"] for t in todo if t["known"]]
            claude_items.append({"id": str(idx), "sentence": filled,
                                 "action": "rewrite" if rewrite else "fill_or_rewrite",
                                 "missing": [t["fact"] or t["hint"] or "unnamed" for t in todo]})
    save_memory(settings, mem)
    if claude_items:
        from .claude_code import ClaudeConnectionError
        from .llm import make_drafter
        try:
            drafter = drafter or make_drafter(settings)
            answers = {str(a.get("id")): a.get("sentence", "") for a in drafter.fix_gaps(claude_items, language)}
        except ClaudeConnectionError as exc:
            raise LetterStop(f"The letter has gaps and Claude could not be reached to rewrite them ({exc}). "
                             "Nothing was sent.") from exc
        for item in claude_items:
            idx = int(item["id"])
            if item["id"] not in answers:
                raise LetterStop(f"Claude did not rewrite this sentence, so nothing was sent:\n  {item['sentence'].strip()}")
            new_sentences[idx] = answers[item["id"]]
            if uses.get(idx):
                how.setdefault(idx, []).append("worded from your " + ", ".join(uses[idx]))
            else:
                how.setdefault(idx, []).append("rewritten without: " + ", ".join(item["missing"]))
    # Rebuild the letter, keeping every space and line break around the changed sentences
    out, pos, changes = [], 0, []
    for idx, (a, b) in enumerate(spans):
        if idx not in new_sentences:
            continue
        out.append(text[pos:a])
        after = new_sentences[idx].strip()
        out.append(after)
        changes.append({"how": "; ".join(how.get(idx, [])), "before": text[a:b].strip(), "after": after})
        pos = b
    out.append(text[pos:])
    new = re.sub(r"[ \t]{2,}", " ", "".join(out))
    new = re.sub(r" +([.,;:!?])", r"\1", new)
    new = re.sub(r"(?m)^[ \t]+|[ \t]+$", "", new)
    new = re.sub(r"\n{3,}", "\n\n", new)
    return Fixed(new, changes)


@dataclass
class Problem:
    kind: str          # "gap", "number" or "claim"
    sentence: str
    why: str           # for a number: the numbers; for a claim: what is not supported


_NO_TERMINAL = ("\nPress Apply for me on the job's card to answer this in a terminal window, or change the "
                "sentence with Edit letter.")


def _same(a: str, b: str) -> bool:
    return _norm(a) == _norm(b)


def stop_message(problems: list[Problem]) -> str:
    kind = problems[0].kind
    same = [p for p in problems if p.kind == kind][:5]
    if kind == "gap":
        return "The letter still has a gap, so nothing was sent:\n  " + "\n  ".join(p.sentence for p in same)
    if kind == "number":
        return ("This sentence has a number that is not in your profile, CV or the ad, so nothing was sent:\n"
                + "\n".join(f"  {p.sentence}  ({p.why})" for p in same))
    return ("These sentences say something about you that your profile, screening facts or CV do not support, "
            "so nothing was sent:\n" + "\n".join(f"  {p.sentence}  ({p.why})" for p in same))


def find_problems(settings, row: dict, text: str, cv_text: str, changed: bool, drafter=None,
                  confirmed: set | frozenset = frozenset()) -> list[Problem]:
    """What would stop the letter: gaps first; then numbers not in your data or the ad; then (when the
    letter was changed) statements Claude finds unsupported. Sentences you confirmed for this job pass."""
    left = gap_sentences(text)
    if left:
        return [Problem("gap", s.strip(), "") for s in left]
    ad = row.get("description") or ""
    out: list[Problem] = []
    for number, sentence in unsupported_numbers(text, data_text(settings, cv_text, ad)):
        if _norm(sentence) in confirmed:
            continue
        hit = next((p for p in out if p.sentence == sentence), None)
        if hit:
            hit.why += f", {number}"
        else:
            out.append(Problem("number", sentence, number))
    if not changed:
        return out
    from .claude_code import ClaudeConnectionError
    from .llm import make_drafter
    try:
        drafter = drafter or make_drafter(settings)
        found = drafter.check_claims(text, ad)
    except ClaudeConnectionError as exc:
        raise LetterStop(f"Claude could not be reached to check the changed letter ({exc}). Nothing was sent.") from exc
    for c in found:
        sentence = (c.get("sentence") or "").strip()
        if sentence and _norm(sentence) not in confirmed and not any(_same(p.sentence, sentence) for p in out):
            out.append(Problem("claim", sentence, (c.get("claim") or "").strip()))
    return out


def check_letter(settings, row: dict, text: str, cv_text: str, changed: bool, drafter=None) -> None:
    """No gap left, every number in your data or the ad, and (when the letter was changed) Claude finds
    no statement about you that your data does not support. Raises LetterStop with the sentence."""
    problems = find_problems(settings, row, text, cv_text, changed, drafter)
    if problems:
        raise LetterStop(stop_message(problems))


# ---------- asking you about a sentence ----------

def _locate(text: str, sentence: str) -> tuple[int, int] | None:
    """Where `sentence` is in the letter (Claude may quote it with other spaces or cut a little)."""
    at = text.find(sentence)
    if at >= 0:
        return at, at + len(sentence)
    want = _norm(sentence)
    for a, b in sentence_spans(text):
        have = _norm(text[a:b])
        if have == want or (len(want) > 20 and want in have):
            return a, b
    return None


def _tidy(text: str) -> str:
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r" +([.,;:!?])", r"\1", text)
    text = re.sub(r"(?m)^[ \t]+|[ \t]+$", "", text)
    return re.sub(r"\n{3,}", "\n\n", text)


def _yes(ask, prompt: str, default: bool = False, text_ok: bool = False):
    """A [y/n] question. Returns True / False, the typed text (text_ok), or None without a terminal."""
    hint = "[Y/n]" if default else "[y/N]"
    for _ in range(3):
        answer = _ask_once(ask, f"{prompt} {hint} ")
        if answer is None:
            return None
        a = answer.strip()
        if not a:
            return default
        if a.lower() in ("y", "yes", "j", "ja"):
            return True
        if a.lower() in ("n", "no", "nein"):
            return False
        if text_ok and len(a) > 3:
            return a
        print("  Please answer y or n.")
    return None


def confirmed_sentences(store, key: str) -> set:
    """Sentences you said are true for this job (they pass the checks from then on)."""
    try:
        return {_norm(e["note"]) for e in store.events(key) if e["status"] == "letter_confirmed"}
    except Exception:
        return set()


def _save_key(settings, sentence: str) -> str:
    """Where a sentence you confirmed is saved: the fact it is about, if you have not given that one yet,
    else note_1, note_2, ..."""
    fact, key = fact_for(settings, "", sentence)
    if fact and not fact_value(settings, fact):
        return key
    have = settings.profile.get("screening_facts") or {}
    n = 1
    while f"note_{n}" in have:
        n += 1
    return f"note_{n}"


def _rewrite(settings, sentence: str, action: str, missing: list[str], language: str, drafter=None) -> str:
    from .claude_code import ClaudeConnectionError
    from .llm import make_drafter
    try:
        drafter = drafter or make_drafter(settings)
        answers = drafter.fix_gaps([{"id": "0", "sentence": sentence, "action": action, "missing": missing}],
                                   language)
    except ClaudeConnectionError as exc:
        raise LetterStop(f"Claude could not be reached to rewrite the sentence ({exc}). Nothing was sent.") from exc
    answer = next((a for a in answers if str(a.get("id")) == "0"), None)
    if answer is None:
        raise LetterStop(f"Claude did not rewrite this sentence, so nothing was sent:\n  {sentence}")
    return (answer.get("sentence") or "").strip()


def review(settings, store, row: dict, text: str, problems: list[Problem], ask=input, drafter=None,
           confirmed: set | None = None, changes: list | None = None) -> tuple[str, bool]:
    """Asks you about each sentence that failed a check, in the terminal, and applies your answers.
    Returns (the letter, whether Claude should check it again). LetterStop without a terminal."""
    confirmed = set() if confirmed is None else confirmed
    changes = [] if changes is None else changes
    language = row.get("language") or "de"
    again = False
    print(f"\nBefore anything is sent: {len(problems)} sentence(s) in the letter need a quick answer "
          "(Ctrl+C stops; nothing is sent).")
    for p in problems:
        span = _locate(text, p.sentence)
        sentence = text[span[0]:span[1]].strip() if span else p.sentence
        if p.kind == "gap":
            print(f"\nThis sentence still has a gap:\n  {sentence}")
            new = sentence
            for g in reversed(find_gaps(sentence)):
                answer = _ask_once(ask, f"What goes in {sentence[g.start:g.end]}? "
                                        "([Enter] rewrites the sentence without it): ")
                if answer is None:
                    raise LetterStop(stop_message([p]) + _NO_TERMINAL)
                if not answer.strip():
                    new = None
                    break
                new = new[:g.start] + answer.strip() + new[g.end:]
                fact, key = fact_for(settings, g.hint, sentence)
                if fact and not fact_value(settings, fact) and _yes(ask, f"Save it as your {fact.en} for every "
                                                                         "later letter?") is True:
                    save_screening_fact(settings, key, answer.strip())
            if new is None:
                new = _rewrite(settings, sentence, "rewrite", [g.hint or "unnamed" for g in find_gaps(sentence)],
                               language, drafter)
                changes.append({"how": "rewritten without the gap (your choice)", "before": sentence, "after": new})
                again = True
            else:
                changes.append({"how": "gap filled with your answer", "before": sentence, "after": new})
        else:
            if p.kind == "number":
                print(f"\nThis sentence has a number that is not in your profile, CV or the ad ({p.why}):\n  {sentence}")
                true = _yes(ask, "Is it right?")
            else:
                print(f"\nThis sentence says something about you that your profile, screening facts and CV don't "
                      f"show:\n  {sentence}" + (f"\n  ({p.why})" if p.why else ""))
                true = _yes(ask, "Is it true?")
            if true is None:
                raise LetterStop(stop_message([p]) + _NO_TERMINAL)
            if true:
                confirmed.add(_norm(sentence))
                store.log(row["key"], "letter_confirmed", sentence)
                changes.append({"how": "kept: you said it is true", "before": sentence, "after": sentence})
                if p.kind == "claim":
                    keep = _yes(ask, "Use it for every later letter too (saved to your screening facts)? "
                                     "Or type a general version to save:", text_ok=True)
                    if keep:
                        key = _save_key(settings, sentence)
                        save_screening_fact(settings, key, sentence if keep is True else keep)
                        mem = load_memory(settings)
                        mem["asked"][key] = "answered"
                        save_memory(settings, mem)
                        print(f"  Saved to screening_facts in profile.yaml as {key}.")
                continue
            new = _rewrite(settings, sentence, "drop_claim",
                           [f"the number {p.why}" if p.kind == "number" else (p.why or sentence)], language, drafter)
            changes.append({"how": "rewritten without what you said is not true", "before": sentence, "after": new})
            again = True
        if span:
            text = _tidy(text[:span[0]] + new + text[span[1]:])
        print(f"  Now: {new}" if new else "  The sentence is left out.")
    return text, again


def prepare(settings, store, row: dict, ask=input, drafter=None) -> Fixed:
    """Apply for me / Send email: clears the letter's gaps, checks it, asks you about any sentence that
    fails a check, saves it and records every change in the job's history. Raises LetterStop (nothing
    sent) with the sentence when it cannot."""
    from .digest import letter_path
    from .llm import read_cv_text

    path = letter_path(settings.data_dir, row["key"])
    draft = row.get("draft") or {}
    text = path.read_text(encoding="utf-8") if path.exists() else draft.get("cover_letter", "")
    language = row.get("language") or "de"
    fixed = fix_letter(settings, row, text, language, ask=ask, drafter=drafter)
    # The company's address on the letter: a line with a gap is left out (it is not about you)
    address = [line for line in draft.get("recipient_address") or [] if has_gaps(line)]
    if address:
        draft["recipient_address"] = [line for line in draft["recipient_address"] if not has_gaps(line)]
        store.update(row["key"], draft=draft)
        fixed.changes += [{"how": "address line left out", "before": line, "after": ""} for line in address]
    if has_gaps(draft.get("subject", "")):
        raise LetterStop(f"The letter's subject has a gap, so nothing was sent:\n  {draft['subject']}")
    cv = read_cv_text(settings.root, settings.section("apply", "cv_pdf", default="cv/CV.pdf"))
    confirmed = confirmed_sentences(store, row["key"])
    current, check_claims = fixed.text, bool(fixed.changes)
    for _ in range(6):
        problems = find_problems(settings, row, current, cv, check_claims, drafter, confirmed)
        if not problems:
            break
        current, check_claims = review(settings, store, row, current, problems, ask, drafter, confirmed,
                                       fixed.changes)
    else:
        raise LetterStop("The letter still did not pass its checks after six rounds of questions, so nothing "
                         "was sent. Change it with Edit letter and try again.")
    fixed.text = current
    if fixed.text != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(fixed.text, encoding="utf-8")
    for c in fixed.changes:
        if c["before"] != c["after"]:
            store.log(row["key"], "letter_fixed", f'{c["how"]}: "{c["before"]}" -> "{c["after"]}"')
    edits = [c for c in fixed.changes if c["before"] != c["after"]]
    if edits:
        print(f"Fixed {len(edits)} sentence(s) in the letter (before and after: jobagent show {row['key'][:8]}).")
    return fixed


# ---------- jobagent profile gaps ----------

def _letter_of(settings, row: dict) -> str:
    from .digest import letter_path
    path = letter_path(settings.data_dir, row["key"])
    return path.read_text(encoding="utf-8") if path.exists() else (row.get("draft") or {}).get("cover_letter", "")


def profile_gaps(settings, store, ask=input) -> list[str]:
    """Lists the facts letters have needed that you have not given, asks for them in one go, and saves
    each answer to screening_facts. Returns the keys saved."""
    mem = load_memory(settings)
    needed: dict[str, set] = {k: set(v) for k, v in mem["needed"].items() if k}
    for row in store.all():
        if not row.get("draft"):
            continue
        text = _letter_of(settings, row)
        for g in find_gaps(text):
            fact, key = fact_for(settings, g.hint, text[max(0, g.start - 40):g.end + 40])
            if key or g.hint:
                needed.setdefault(key or "?" + _norm(g.hint), set()).add(row["key"])
        for item in (row.get("draft") or {}).get("missing_info") or []:
            fact, key = fact_for(settings, item)
            if key:
                needed.setdefault(key, set()).add(row["key"])
    facts = [(BY_KEY.get(k) or Fact(k, k.replace("_", " "), k.replace("_", " "), "", None, (f"sf.{k}",)), jobs)
             for k, jobs in needed.items() if not k.startswith("?")]
    missing = [(f, jobs) for f, jobs in facts if not fact_value(settings, f)]
    other = sorted(k[1:] for k in needed if k.startswith("?"))
    if not missing:
        print("Your letters have not needed any fact that your profile is missing.")
    else:
        print("Facts your letters needed that your profile does not have yet:")
        for f, jobs in missing:
            print(f"  - {f.en} (needed by {len(jobs)} letter{'s' if len(jobs) != 1 else ''})")
    if other:
        print("Other gaps letters had (about the company or the job; Apply for me rewrites those): "
              + ", ".join(other[:10]))
    saved = []
    for f, _ in missing:
        answer = _ask_once(ask, f"{f.en[0].upper() + f.en[1:]} ([Enter] to skip): ")
        if answer is None:
            break
        if answer.strip():
            save_screening_fact(settings, f.key, answer.strip())
            mem["asked"][f.key] = "answered"
            saved.append(f.key)
    save_memory(settings, mem)
    if saved:
        print("Saved to screening_facts in profile.yaml: " + ", ".join(saved))
    return saved
