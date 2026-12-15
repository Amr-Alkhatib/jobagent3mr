"""What the form filler checks on a page, in every apply mode (modes.py).

After a page is filled, these checks say what is still left:
- a CAPTCHA is showing (the agent never ticks, solves or skips one: you do);
- required fields are still empty (listed by their labels);
- the page is about a payment (the agent never pays);
- the page is in a language the agent's button and consent words do not cover (today anything but
  German and English), so it cannot tell a submit or newsletter box from anything else;
- the page looks like a confirmation, so the application went through.
Screenshots of each filled page are kept next to the job's letter.

In assist mode the filler only fills: you tick boxes and click submit yourself. In apply_for_me,
autoapply.py uses the same checks to decide when it must stop and ask you before it submits.
"""
from __future__ import annotations

import logging
import mimetypes
import re
import time
from pathlib import Path

from . import sites as sites_mod
from .deepdom import deep

log = logging.getLogger("jobagent.formcheck")

CAPTCHA_SELECTORS = (
    "iframe[src*='recaptcha']", "iframe[src*='hcaptcha']", "iframe[src*='challenges.cloudflare.com']",
    "iframe[title*='captcha' i]", ".g-recaptcha", ".h-captcha", ".cf-turnstile", ".frc-captcha",
    "[data-sitekey]", "#captcha", "[class*='captcha' i]",
)

_MISSING_JS = deep(r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const labelOf = el => {
    let t = '';
    if (el.id) { const l = labelFor(el); if (l) t = l.innerText; }
    if (!t) { const l = el.closest('label'); if (l) t = l.innerText; }
    return (t || el.getAttribute('aria-label') || el.placeholder || el.name || el.id || '').trim().slice(0, 60);
  };
  const out = [];
  const radios = new Set();
  for (const el of deepAll('input, select, textarea')) {
    const req = el.required || el.getAttribute('aria-required') === 'true';
    if (!req || el.disabled) continue;
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'checkbox'].includes(type)) continue;
    if (type === 'file') { if (!el.files.length && (vis(el) || el.closest('label'))) out.push(labelOf(el)); continue; }
    if (!vis(el)) continue;
    if (type === 'radio') {
      if (radios.has(el.name)) continue;
      radios.add(el.name);
      if (!deepAll(`input[type=radio][name="${CSS.escape(el.name)}"]`).some(r => r.checked)) out.push(labelOf(el));
      continue;
    }
    if (!(el.value || '').trim()) out.push(labelOf(el));
  }
  return out;
}
""")


def shoot(page, folder: Path | None, name: str, shots: list[Path] | None = None) -> Path | None:
    """A full-page screenshot of what the form shows right now, kept with the job's letter."""
    if folder is None:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.png"
    try:
        page.screenshot(path=str(path), full_page=True)
    except Exception as exc:  # a screenshot must never stop the application
        log.info("Screenshot failed: %s", exc)
        return None
    if shots is not None:
        shots.append(path)
    return path


# A captcha you have to do something about: shown, on the page, at a real size. Not the small
# reCAPTCHA v3 / invisible badge in the corner (it needs nothing from you), not a send button that
# only carries the site key, and not the hidden challenge frame that waits off-screen.
_CAPTCHA_JS = r"""
(sels) => {
  const shown = el => {
    const r = el.getBoundingClientRect();
    if (r.width <= 20 || r.height <= 20 || r.bottom + scrollY < 0 || r.right + scrollX < 0) return false;
    if (getComputedStyle(el).visibility === 'hidden') return false;
    for (let e = el; e; e = e.parentElement) if (getComputedStyle(e).opacity === '0') return false;
    return true;
  };
  for (const sel of sels) {
    for (const el of document.querySelectorAll(sel)) {
      if (el.matches('button, input, a, form, body, html, [data-size=invisible]')) continue;
      if (el.closest('.grecaptcha-badge')) continue;
      if (el.tagName === 'IFRAME' && /[?&]size=invisible/.test(el.src || '')) continue;
      if (shown(el)) return true;
    }
  }
  return false;
}
"""


def captcha_visible(page) -> bool:
    try:
        return bool(page.evaluate(_CAPTCHA_JS, list(CAPTCHA_SELECTORS)))
    except Exception:
        return False


def _frames(page) -> list:
    return [page.main_frame, *[f for f in page.frames if f != page.main_frame]]


def required_missing(page) -> list[str]:
    """Labels of required fields still empty, in the page and its frames (web components included)."""
    out: list[str] = []
    for frame in _frames(page):
        try:
            out += [m for m in frame.evaluate(_MISSING_JS) if m is not None]
        except Exception:
            continue
    return out


# How a site turns an automated browser away. Only read on a page without a form (see blocked_page).
BLOCKED = re.compile(
    r"temporar(il)?y\s+(restricted|blocked|unavailable\s+to\s+you)|access\s+(is\s+|has\s+been\s+)?"
    r"(temporarily\s+)?(restricted|denied|blocked)|you\s+have\s+been\s+blocked|request\s+(was\s+|has\s+been\s+)?blocked|"
    r"unusual\s+(traffic|activity)|automated\s+(access|requests|queries|traffic|browsing)|too\s+many\s+requests|"
    r"vorübergehend\s+(eingeschränkt|gesperrt|blockiert)|zugriff\s+(wurde\s+|ist\s+)?(verweigert|gesperrt|"
    r"eingeschränkt|blockiert)|ungewöhnliche[nr]?\s+(aktivität|datenverkehr|zugriffe)|automatisierte[nr]?\s+"
    r"(zugriff|zugriffe|anfragen)", re.I)


def blocked_page(page) -> str:
    """The line in which a site turns the agent's browser away ("Access temporarily restricted"), or ''.
    A page that shows a form is never read as a block, even if its text has such words."""
    try:
        if page.locator("input:visible, textarea:visible, select:visible").count() >= 2:
            return ""
    except Exception:
        return ""
    for frame in _frames(page):
        try:
            text = frame.inner_text("body", timeout=2000) or ""
        except Exception:
            continue
        for line in text.splitlines():
            if BLOCKED.search(line):
                return " ".join(line.split())[:160]
    return ""


def page_text(page) -> str:
    try:
        return (page.inner_text("body", timeout=3000) or "").lower()
    except Exception:
        return ""


def page_confirms(page, site=None) -> bool:
    """True when the page looks like a career site's "thank you, we received it" page."""
    url = (page.url or "").lower()
    if site and any(frag in url for frag in site.done_url):
        return True
    words = sites_mod.DONE_TEXT + (site.done_text if site else ())
    if any(t in page_text(page) for t in words):
        return True
    for frame in _frames(page)[1:]:          # some career sites show the form, and its answer, in a frame
        try:
            text = (frame.inner_text("body", timeout=2000) or "").lower()
        except Exception:
            continue
        if any(t in text for t in words):
            return True
    return False


def todo_after_fill(page) -> list[str]:
    """Lines telling you what is left on this page after the agent filled it."""
    out = []
    blocked = blocked_page(page)
    if blocked:
        out.append(f"This site turns the agent's browser away (\"{blocked}\"). The agent does not try to get "
                   "around that: close this window and apply in your own browser (Apply for me does that for you).")
    if captcha_visible(page):
        out.append("A captcha is showing: tick or solve it yourself.")
    missing = required_missing(page)
    if missing:
        out.append("Required fields still empty: " + "; ".join(missing[:8]))
    return out


# ---------- language, payment, file types ----------

# Languages the button and consent words (autoapply.py, browser.py) are written for. On a page in
# any other language the agent cannot tell "submit" or "newsletter" from anything else.
GUARD_LANGUAGES = ("de", "en")
_GUARD_WORDS = {
    "und", "der", "die", "das", "den", "dem", "des", "wir", "sie", "ihr", "ihre", "mit", "für", "ist", "bei", "ein",
    "eine", "zu", "im", "in", "von", "oder", "nicht", "auch", "als", "an", "es", "ich", "mein", "meine", "bitte", "sind",
    "and", "the", "we", "you", "with", "for", "is", "at", "a", "an", "your", "our", "will", "to", "of", "or", "are",
    "on", "by", "be", "this", "that", "please", "if", "my", "not", "it", "as", "from",
}

_LANG_JS = r"""
() => {
  const m = document.querySelector('meta[http-equiv="content-language" i]');
  return document.documentElement.getAttribute('lang') || (document.body && document.body.getAttribute('lang'))
         || (m && m.getAttribute('content')) || '';
}
"""


def language_of(lang_attr: str, text: str) -> str:
    """Pure rule: the page's language code from its lang attribute, else 'other' when a page with
    plenty of text has almost no German or English words, else '' (looks German or English)."""
    code = (lang_attr or "").strip().lower().replace("_", "-").split("-")[0]
    if code and code not in ("x", "und", "mul", "zxx"):
        return code
    words = re.findall(r"[a-zäöüßàâçéèêëîïôûùüÿñæœáíóúãõąćęłńśźżčďěňřšťůž]+", (text or "").lower())
    if len(words) >= 60 and sum(w in _GUARD_WORDS for w in words) / len(words) < 0.02:
        return "other"
    return ""


def page_language(page) -> str:
    try:
        attr = page.evaluate(_LANG_JS) or ""
    except Exception:
        attr = ""
    return language_of(attr, page_text(page) if not attr else "")


def language_unguarded(page) -> str:
    """The page's language when it is one the agent has no guard words for, else ''."""
    lang = page_language(page)
    return lang if lang and lang not in GUARD_LANGUAGES else ""


# Buttons and fields that are about paying. The agent never clicks or fills them, and stops there.
PAYMENT_BUTTON = re.compile(r"\bpay\b|pay\s+now|bezahlen|zahlungspflichtig|kostenpflichtig|checkout|zur\s+kasse|"
                            r"\bkaufen\b|\bbuy\b|bestellen|place\s+order|order\s+now|zahlung|payment", re.I)
PAYMENT_FIELD = re.compile(r"kreditkarte|credit\s*card|card\s*number|kartennummer|\bcvc\b|\bcvv\b|\biban\b|"
                           r"kontonummer|bankverbindung|payment|zahlungs", re.I)

_PAYMENT_JS = deep(r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const buttons = [], fields = [];
  for (const el of deepAll('button, input[type=submit], input[type=button], [role=button]')) {
    if (!vis(el)) continue;
    const t = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
    if (t && t.length <= 80) buttons.push(t);
  }
  for (const el of deepAll('input, select, textarea')) {
    if (!vis(el)) continue;
    let t = '';
    if (el.id) { const l = labelFor(el); if (l) t = l.innerText; }
    if (!t) { const l = el.closest('label'); if (l) t = l.innerText; }
    t = [t, el.getAttribute('aria-label'), el.placeholder, el.name, el.getAttribute('autocomplete')].filter(Boolean).join(' ');
    if (t) fields.push(t.trim().slice(0, 120));
  }
  return {buttons, fields};
}
""")


def payment_asked(page) -> str:
    """The button or field that makes this page about a payment, else ''."""
    try:
        found = page.evaluate(_PAYMENT_JS)
    except Exception:
        return ""
    for text in found.get("buttons", []):
        if PAYMENT_BUTTON.search(text):
            return text
    for text in found.get("fields", []):
        if PAYMENT_FIELD.search(text) or re.search(r"\bcc-(number|csc|exp)", text):
            return text
    return ""


def file_accepts(accept: str, path: Path) -> bool:
    """Pure rule: does a file input's accept="..." take this file? Empty accept takes anything."""
    tokens = [t.strip().lower() for t in (accept or "").split(",") if t.strip()]
    if not tokens:
        return True
    suffix = path.suffix.lower()
    mime = (mimetypes.guess_type(path.name)[0] or "").lower()
    for t in tokens:
        if t in ("*", "*/*") or (t.startswith(".") and t == suffix) or (mime and t == mime):
            return True
        if t.endswith("/*") and mime.startswith(t[:-1]):
            return True
    return False


_VALUES_JS = deep(r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const labelOf = el => {
    let t = '';
    if (el.id) { const l = labelFor(el); if (l) t = l.innerText; }
    if (!t) { const l = el.closest('label'); if (l) t = l.innerText; }
    return (t || el.getAttribute('aria-label') || el.placeholder || el.name || el.id || '').trim().replace(/\s+/g, ' ').slice(0, 120);
  };
  const out = [];
  for (const el of deepAll('input, select, textarea')) {
    const type = (el.type || '').toLowerCase();
    if (['password', 'hidden', 'submit', 'button', 'image', 'reset'].includes(type)) continue;
    if (type === 'file') {
      if (el.files && el.files.length) out.push({label: labelOf(el), value: [...el.files].map(f => f.name).join(', ')});
      continue;
    }
    if (!vis(el)) continue;
    if (type === 'checkbox' || type === 'radio') {
      if (el.checked) out.push({label: labelOf(el), value: type === 'radio' ? (el.value || 'chosen') : 'ticked'});
      continue;
    }
    const value = el.tagName === 'SELECT' ? (el.selectedOptions[0] ? el.selectedOptions[0].text : '') : (el.value || '');
    if (value.trim()) out.push({label: labelOf(el), value: value.slice(0, 4000)});
  }
  return out;
}
""")


def field_values(page) -> list[dict]:
    """Every filled field on the page as {"label", "value"}: what goes out with the submit, whoever
    typed it (the agent or you). Password fields are never read."""
    out = []
    for frame in _frames(page):
        try:
            out += frame.evaluate(_VALUES_JS)
        except Exception:
            continue
    return out
