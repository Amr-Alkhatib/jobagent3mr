"""'Apply for me': the agent fills the company's form and sends it, after you chose the job.

Only after you press "Apply for me" on a job (or run `jobagent apply <id> --submit`), and only when
`applying.auto_submit: true` is set in config.yaml. Then, step by step:

1. Fill every field it can from profile.yaml, the letter and your files.
2. Captchas: the agent never ticks or solves them. It stops, brings the window up and waits until
   you have done it, then goes on.
3. Required privacy/terms boxes are ticked (when `accept_required_consent` is on); optional ones
   (newsletter, talent pool, other positions) never are. Every ticked box is written to the log.
4. A required field it cannot fill stops it: you fill it in the window and press Enter.
5. Screenshots of each filled page, right before the send and after it, go to the job's folder.
6. It clicks the send button only when nothing required is empty, then reads the page: a
   confirmation means "submitted", anything else is reported to you as "not confirmed".

It never pays, never touches LinkedIn/Indeed/StepStone/XING, and never sends a letter that still has
a [TODO] in it.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import sites as sites_mod
from .apply import is_board_link

log = logging.getLogger("jobagent.autoapply")

CAPTCHA_SELECTORS = (
    "iframe[src*='recaptcha']", "iframe[src*='hcaptcha']", "iframe[src*='challenges.cloudflare.com']",
    "iframe[title*='captcha' i]", ".g-recaptcha", ".h-captcha", ".cf-turnstile", ".frc-captcha",
    "[data-sitekey]", "#captcha", "[class*='captcha' i]",
)
# Never clicked in any mode
PAY = re.compile(r"bestell|kauf|\bbuy\b|\border\b|\bpay|zahl|checkout|abonn|subscribe", re.I)
SUBMIT_TEXT = re.compile(
    r"^(bewerbung\s+(jetzt\s+)?(absenden|senden|abschicken|einreichen|übermitteln)|jetzt\s+(bewerben|absenden)|"
    r"absenden|abschicken|senden|einreichen|submit(\s+(my\s+|your\s+)?application)?|send(\s+application)?|"
    r"apply|apply\s+now|bewerben|application\s+absenden|finish|fertigstellen|abschließen|complete\s+application)$",
    re.I,
)
NEXT_TEXT = re.compile(r"^(weiter|next|continue|fortfahren|nächster\s+schritt|next\s+step|save\s+and\s+continue|"
                       r"speichern\s+und\s+(fortfahren|weiter)|weiter\s+zum\s+nächsten\s+schritt)$", re.I)
OPEN_TEXT = re.compile(r"^(jetzt\s+bewerben|bewerben|apply|apply\s+now|apply\s+for\s+this\s+(job|position)|"
                       r"zur\s+bewerbung|online\s+bewerben|i'?m\s+interested|ich\s+bin\s+interessiert)$", re.I)
CONSENT = re.compile(r"datenschutz|privacy|data\s+protection|dsgvo|gdpr|einwillig|consent|verarbeitung|processing|"
                     r"\bagb\b|terms|nutzungsbedingungen|bedingungen|zustimm|akzeptier|accept|agree|"
                     r"einverstanden|bestätige|confirm\s+that|wahrheitsgemäß|truthful|correct\s+and\s+complete", re.I)
NOT_CONSENT = re.compile(r"newsletter|talent\s*-?\s*pool|talentpool|future\s+(positions|opportunities|roles|jobs)|"
                         r"weitere[nr]?\s+(stellen|positionen|vakanzen)|zukünftig|other\s+(positions|jobs|roles)|"
                         r"marketing|werbung|\bjob\s*alerts?\b|stellenalarm|keep\s+me\s+(informed|updated)|"
                         r"informiert\s+(werden|halten)|aufbewahr\w*\s+.{0,40}(länger|monate)|longer\s+than", re.I)

_CHECKBOXES_JS = r"""
() => {
  const out = [];
  let i = 0;
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  document.querySelectorAll('[data-jobagent-cb]').forEach(e => e.removeAttribute('data-jobagent-cb'));
  for (const el of document.querySelectorAll('input[type=checkbox], [role=checkbox]')) {
    const native = el.tagName === 'INPUT';
    const box = native ? el : el;
    let label = '';
    if (native && el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label = l.innerText; }
    if (!label) { const l = el.closest('label'); if (l) label = l.innerText; }
    if (!label && el.getAttribute('aria-labelledby')) label = el.getAttribute('aria-labelledby').split(' ')
        .map(id => (document.getElementById(id) || {}).innerText || '').join(' ');
    if (!label) label = el.getAttribute('aria-label') || (el.parentElement ? el.parentElement.innerText : '');
    const shown = vis(box) || (label && el.closest('label') && vis(el.closest('label')));
    if (!shown) continue;
    const checked = native ? el.checked : el.getAttribute('aria-checked') === 'true';
    const required = (native && el.required) || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test((label || '').trim());
    const idx = 'cb' + (i++);
    el.setAttribute('data-jobagent-cb', idx);
    out.push({idx, label: (label || '').trim().slice(0, 300), checked, required, native});
  }
  return out;
}
"""

_MISSING_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const labelOf = el => {
    let t = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) t = l.innerText; }
    if (!t) { const l = el.closest('label'); if (l) t = l.innerText; }
    return (t || el.getAttribute('aria-label') || el.placeholder || el.name || el.id || '').trim().slice(0, 60);
  };
  const out = [];
  const radios = new Set();
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const req = el.required || el.getAttribute('aria-required') === 'true';
    if (!req || el.disabled) continue;
    const type = (el.type || '').toLowerCase();
    if (['hidden', 'submit', 'button', 'checkbox'].includes(type)) continue;
    if (type === 'file') { if (!el.files.length && (vis(el) || el.closest('label'))) out.push(labelOf(el)); continue; }
    if (!vis(el)) continue;
    if (type === 'radio') {
      if (radios.has(el.name)) continue;
      radios.add(el.name);
      if (!document.querySelector(`input[type=radio][name="${CSS.escape(el.name)}"]:checked`)) out.push(labelOf(el));
      continue;
    }
    if (!(el.value || '').trim()) out.push(labelOf(el));
  }
  return out;
}
"""

_BUTTONS_JS = r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const filled = document.querySelectorAll('[data-jobagent]').length;
  const out = [];
  let i = 0;
  document.querySelectorAll('[data-jobagent-bt]').forEach(e => e.removeAttribute('data-jobagent-bt'));
  for (const el of document.querySelectorAll('button, input[type=submit], a[role=button], a')) {
    if (!vis(el)) continue;
    const text = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
    if (!text || text.length > 60) continue;
    const form = el.closest('form');
    const idx = 'bt' + (i++);
    el.setAttribute('data-jobagent-bt', idx);
    out.push({idx, text, tag: el.tagName.toLowerCase(), type: (el.type || '').toLowerCase(),
              disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
              inForm: !!form, formFields: form ? form.querySelectorAll('[data-jobagent]').length : 0, pageFields: filled});
  }
  return out;
}
"""


@dataclass
class Result:
    status: str = "stopped"          # submitted | unconfirmed | stopped | closed
    detail: str = ""
    ticked: list[str] = field(default_factory=list)
    shots: list[Path] = field(default_factory=list)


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


def wait_for_captcha(page, ask) -> bool:
    """If a captcha is showing, you solve it. Returns False if you chose to stop."""
    if not captcha_visible(page):
        return True
    try:
        page.bring_to_front()
    except Exception:
        pass
    print("\a")  # terminal bell
    answer = ask("A captcha is showing in the browser window. Tick or solve it yourself there, "
                 "then press [Enter] here so the agent goes on ([q] to stop): ").strip().lower()
    return answer != "q"


def consent_to_tick(label: str, required: bool) -> bool:
    """Pure rule: tick a box only when it is required and is about privacy/terms/truthfulness,
    never when it is about newsletters, talent pools or other positions."""
    return bool(required and CONSENT.search(label or "") and not NOT_CONSENT.search(label or ""))


def tick_required_consent(page) -> list[str]:
    ticked = []
    try:
        boxes = page.evaluate(_CHECKBOXES_JS)
    except Exception:
        return ticked
    for b in boxes:
        if b["checked"] or not consent_to_tick(b["label"], b["required"]):
            continue
        loc = page.locator(f'[data-jobagent-cb="{b["idx"]}"]')
        try:
            if b["native"]:
                loc.check(timeout=3000)
            else:
                loc.click(timeout=3000)
        except Exception:
            try:  # custom boxes hide the input: click its label instead
                loc.locator("xpath=ancestor::label[1]").click(timeout=3000)
            except Exception as exc:
                log.info("Could not tick %r: %s", b["label"][:60], exc)
                continue
        ticked.append(" ".join(b["label"].split())[:200])
    return ticked


def required_missing(page) -> list[str]:
    try:
        return [m for m in page.evaluate(_MISSING_JS) if m is not None]
    except Exception:
        return []


def _buttons(page) -> list[dict]:
    try:
        return page.evaluate(_BUTTONS_JS)
    except Exception:
        return []


def _site_button(page, selector: str):
    if not selector:
        return None
    try:
        for loc in page.locator(selector).all()[:5]:
            if loc.is_visible() and loc.is_enabled():
                return loc
    except Exception:
        return None
    return None


def find_submit(page, site):
    """The control that sends the form: the site's own, else a send-worded button in the filled form."""
    loc = _site_button(page, site.submit if site else "")
    if loc is not None:
        text = (loc.inner_text(timeout=1000) or loc.get_attribute("value") or "").strip()
        if not PAY.search(text):
            return loc
    for b in _buttons(page):
        if b["disabled"] or PAY.search(b["text"]) or not SUBMIT_TEXT.match(b["text"]):
            continue
        if (b["inForm"] and b["formFields"] >= 2) or (not b["inForm"] and b["pageFields"] >= 3 and b["tag"] != "a"):
            return page.locator(f'[data-jobagent-bt="{b["idx"]}"]')
    return None


def find_next(page, site):
    loc = _site_button(page, site.next_button if site else "")
    if loc is not None:
        text = (loc.inner_text(timeout=1000) or "").strip()
        if not SUBMIT_TEXT.match(text) and not PAY.search(text):
            return loc
    for b in _buttons(page):
        if not b["disabled"] and NEXT_TEXT.match(b["text"]) and not PAY.search(b["text"]):
            return page.locator(f'[data-jobagent-bt="{b["idx"]}"]')
    return None


def open_form(page, site) -> bool:
    """On an ad page without a form, click its own 'Apply' button to reach the form."""
    loc = _site_button(page, site.open_form if site else "")
    if loc is None:
        if page.locator("input:visible, textarea:visible, select:visible").count() >= 3:
            return False  # the form is already here
        for b in _buttons(page):
            if not b["disabled"] and OPEN_TEXT.match(b["text"]) and not PAY.search(b["text"]):
                loc = page.locator(f'[data-jobagent-bt="{b["idx"]}"]')
                break
    if loc is None:
        return False
    try:
        loc.click(timeout=5000)
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(1500)
        return True
    except Exception:
        return False


def page_text(page) -> str:
    try:
        return (page.inner_text("body", timeout=3000) or "").lower()
    except Exception:
        return ""


def _error_showing(page) -> str:
    try:
        return page.evaluate(r"""() => {
          const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
          const bad = [...document.querySelectorAll('[aria-invalid=true]')].filter(vis);
          if (bad.length) return 'invalid: ' + (bad[0].name || bad[0].id || 'a field');
          const alerts = [...document.querySelectorAll('[role=alert], .error, .errors, .invalid-feedback, .field-error')]
            .filter(el => vis(el) && (el.innerText || '').trim().length > 2);
          return alerts.length ? (alerts[0].innerText || '').trim().slice(0, 160) : '';
        }""")
    except Exception:
        return ""


def outcome(page, site, timeout: float = 30.0, captcha_before: bool = False) -> str:
    """'submitted' when the page confirms it, 'error' / 'captcha' when it asks for something, else 'unknown'.
    A captcha that was already showing before the click (you ticked it) does not count as a new one."""
    deadline = time.time() + timeout
    done_text = sites_mod.DONE_TEXT + (site.done_text if site else ())
    done_url = site.done_url if site else ()
    while time.time() < deadline:
        url = (page.url or "").lower()
        if any(frag in url for frag in done_url):
            return "submitted"
        text = page_text(page)
        if any(t in text for t in done_text):
            return "submitted"
        if _error_showing(page):
            return "error"
        if not captcha_before and captcha_visible(page):
            return "captcha"
        page.wait_for_timeout(1000)
    return "unknown"


def run(page, context, settings, files: dict, values: dict, folder: Path | None, ask=input,
        max_steps: int = 12) -> Result:
    """Fills and sends the form that is open in `page`. See the module text for every rule."""
    from .browser import fill_page, handle_auth, ClickRefused

    res = Result()
    cfg = settings.section("applying", default={}) or {}
    consent_ok = bool(cfg.get("accept_required_consent", True))
    uploaded: set = set()
    for step in range(1, max_steps + 1):
        if is_board_link(page.url):
            res.detail = "This page is on LinkedIn, Indeed, StepStone or XING: the agent never fills or sends there."
            return res
        site = sites_mod.for_url(page.url)
        if step == 1 or not page.locator("input:visible, textarea:visible, select:visible").count():
            open_form(page, site)
        try:
            handle_auth(page, context, settings.profile, ask)
        except ClickRefused as exc:
            print(exc)
        # A captcha in front of the form (a check page) is yours before anything else; one inside the
        # form is left for the end of the page, so its answer has not expired by the time it is sent.
        if not page.locator("input:visible, textarea:visible, select:visible").count():
            if not wait_for_captcha(page, ask):
                res.detail = "You stopped at the captcha."
                return res
        filled = fill_page(page, values, files, uploaded, site=site)
        if filled:
            print(f"Step {step}: filled {len(filled)} field(s)" + "".join(f"\n  {f}" for f in filled))
        if consent_ok:
            for label in tick_required_consent(page):
                res.ticked.append(label)
                print(f"  ticked (required): {label[:110]}")
        missing = required_missing(page)
        while missing:
            shoot(page, folder, f"step{step}-missing", res.shots)
            answer = ask("These required fields are still empty: " + "; ".join(missing[:8]) +
                         "\nFill them in the browser window, then press [Enter] ([q] to stop): ").strip().lower()
            if answer == "q":
                res.detail = "Stopped: required fields left empty."
                return res
            missing = required_missing(page)
        shoot(page, folder, f"step{step}-filled", res.shots)
        send = find_submit(page, site)
        if send is not None:
            if not wait_for_captcha(page, ask):
                res.detail = "You stopped at the captcha."
                return res
            shoot(page, folder, "before-send", res.shots)
            print("Sending the application...")
            had_captcha = captcha_visible(page)
            send.click(timeout=10000)
            result = outcome(page, site, captcha_before=had_captcha)
            rounds = 0
            while result in ("captcha", "error") and rounds < 3:
                rounds += 1
                shoot(page, folder, f"after-send-{result}", res.shots)
                prompt = ("A captcha appeared after sending. Solve it yourself in the window" if result == "captcha"
                          else f"The page shows a problem: {_error_showing(page) or 'see the window'}. Fix it there")
                answer = ask(prompt + ", then press [Enter] ([s] if you sent it yourself, [q] to stop): ").strip().lower()
                if answer == "q":
                    res.detail = "Stopped after a problem on the send step."
                    return res
                if answer == "s":
                    res.status, res.detail = "unconfirmed", "You sent it yourself."
                    shoot(page, folder, "after-send", res.shots)
                    return res
                # A solved captcha often sends the form by itself: look first, click again only if not.
                result = outcome(page, site, timeout=8, captcha_before=True)
                if result == "submitted":
                    break
                again = find_submit(page, site)
                if again is not None:
                    had_captcha = captcha_visible(page)
                    again.click(timeout=10000)
                    result = outcome(page, site, captcha_before=had_captcha)
            shoot(page, folder, "after-send", res.shots)
            if result == "submitted":
                res.status, res.detail = "submitted", "The page confirmed the application."
            else:
                res.status, res.detail = "unconfirmed", "Sent, but the page showed no clear confirmation."
            return res
        nxt = find_next(page, site)
        if nxt is not None:
            if not wait_for_captcha(page, ask):
                res.detail = "You stopped at the captcha."
                return res
            nxt.click(timeout=10000)
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(1500)
            continue
        answer = ask("I can't find the next or send button on this page. Go on to the next step yourself "
                     "and press [Enter], [s] if you sent it yourself, or [q] to stop: ").strip().lower()
        if answer == "q":
            res.detail = "Stopped: no send button found."
            return res
        if answer == "s":
            res.status, res.detail = "unconfirmed", "You sent it yourself."
            return res
        if context.pages:
            page = context.pages[-1]
    res.detail = f"Stopped after {max_steps} steps without a send button."
    return res
