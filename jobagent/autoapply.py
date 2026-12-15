"""'Apply for me': the agent fills the company's form and submits it, on one job you chose.

Only in the apply_for_me mode (modes.py: `applying.mode` in config.yaml), after you pressed "Apply for
me" on a job (or ran `jobagent apply <id> --submit`). In assist mode it refuses to run. Step by step:

1. It opens the form (the ad's own Apply button), signs in, or creates the portal account without
   asking (the generated password is saved in the credential store first) and reads the
   verification code from the portal's own sender.
2. It fills every field it can from profile.yaml, the letter and your files.
3. Required privacy/terms boxes are ticked (when `accept_required_consent` is on); optional ones
   (newsletter, talent pool, other positions, longer data retention) never are.
4. A "my answers are true / complete" box is ticked only when every required field on the page was
   filled from your profile, CV, letter or screening facts, or by you (in the terminal or the
   window). If the agent guessed anything on that page, it stops and asks.
5. A required question your profile has no answer for is asked in the terminal (answers.py): you
   type the answer or pick a choice, it goes into the form, and you can keep it for later forms.
   It stops and asks (the window stays open: fix it there and press Enter, or skip the job) at:
   a captcha (you solve it, then it goes on), a required field you left for the window, a file the form
   wants that you do not have, anything about payment, a page it does not understand, an error after
   submitting, a page in a language it has no guard words for (today anything but German and English).
6. Screenshots of each filled page, right before the submit and after it, go to the job's folder.
7. It clicks the submit button only when nothing required is empty, then reads the page: a
   confirmation means "submitted", anything else is "not confirmed" for you to check.

It never pays, never touches LinkedIn/Indeed/StepStone/XING, and never sends a letter that still has
a [TODO] in it. A site that turns the agent's browser away ("access temporarily restricted", often
right after a captcha) ends the run with status "blocked": the agent never tries to get around such a
block, and handoff.py gives that application to you instead. Everything it typed, uploaded and ticked comes back in the Result for the record
(records.py). The page checks it shares with "Open and fill form" come from formcheck.py.
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import answers, modes
from .deepdom import deep
from . import sites as sites_mod
from .apply import has_placeholders, is_board_link
# What the page shows (captcha, empty required fields, payment, language, confirmation) and the
# screenshots are the same checks "Open and fill form" uses; they live in formcheck.py
from .formcheck import (blocked_page, captcha_visible, field_values, language_unguarded,  # noqa: F401
                        page_confirms, payment_asked, required_missing, shoot)

log = logging.getLogger("jobagent.autoapply")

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
# "My answers are true / complete": ticked only when nothing on the page was skipped or guessed
TRUTH = re.compile(r"wahrheitsgemäß|wahrheitsgetreu|truthful|true\s+and\s+(complete|correct|accurate)|"
                   r"(correct|accurate)\s+and\s+complete|vollständig\s+und\s+(richtig|korrekt|wahr)|"
                   r"(richtig|korrekt)\s+und\s+vollständig|nach\s+bestem\s+wissen|best\s+of\s+my\s+knowledge|"
                   r"answers?\s+(are|is)\s+(true|correct|accurate)|angaben\s+(sind\s+)?(korrekt|richtig|wahr)", re.I)
NOT_CONSENT = re.compile(r"newsletter|talent\s*-?\s*pool|talentpool|future\s+(positions|opportunities|roles|jobs)|"
                         r"weitere[nr]?\s+(stellen|positionen|vakanzen)|zukünftig|other\s+(positions|jobs|roles)|"
                         r"marketing|werbung|\bjob\s*alerts?\b|stellenalarm|keep\s+me\s+(informed|updated)|"
                         r"informiert\s+(werden|halten)|aufbewahr\w*\s+.{0,40}(länger|monate)|longer\s+than", re.I)

_CHECKBOXES_JS = deep(r"""
() => {
  const out = [];
  let i = 0;
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  deepAll('[data-jobagent-cb]').forEach(e => e.removeAttribute('data-jobagent-cb'));
  for (const el of deepAll('input[type=checkbox], [role=checkbox]')) {
    const native = el.tagName === 'INPUT';
    const box = native ? el : el;
    let label = '';
    if (native && el.id) { const l = labelFor(el); if (l) label = l.innerText; }
    if (!label) { const l = el.closest('label'); if (l) label = l.innerText; }
    if (!label && el.getAttribute('aria-labelledby')) label = el.getAttribute('aria-labelledby').split(' ')
        .map(id => (byId(el, id) || {}).innerText || '').join(' ');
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
""")

_BUTTONS_JS = deep(r"""
() => {
  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden'; };
  const marked = deepAll('[data-jobagent]');
  const filled = marked.length;
  const inside = (el, form) => {   // in the form, also from inside a web component's shadow root
    for (let e = el; e; e = e.getRootNode().host) if (form.contains(e)) return true;
    return false;
  };
  const out = [];
  let i = 0;
  deepAll('[data-jobagent-bt]').forEach(e => e.removeAttribute('data-jobagent-bt'));
  for (const el of deepAll('button, input[type=submit], a[role=button], a')) {
    if (!vis(el)) continue;
    let text = (el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
    const host = el.getRootNode().host;   // a web component's button shows its host's text
    if (!text && host) text = (host.innerText || host.getAttribute('aria-label') || '').trim();
    text = text.replace(/\s+/g, ' ');
    if (!text || text.length > 60) continue;
    const form = el.closest('form') || (host ? host.closest('form') : null);
    const idx = 'bt' + (i++);
    el.setAttribute('data-jobagent-bt', idx);
    out.push({idx, text, tag: el.tagName.toLowerCase(), type: (el.type || '').toLowerCase(),
              disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
              inForm: !!form, formFields: form ? marked.filter(f => inside(f, form)).length : 0, pageFields: filled});
  }
  return out;
}
""")


@dataclass
class Result:
    status: str = "stopped"          # submitted | unconfirmed | stopped | blocked (the site turned it away)
    detail: str = ""
    ticked: list[str] = field(default_factory=list)       # every consent text it ticked
    shots: list[Path] = field(default_factory=list)       # every screenshot, in order
    urls: list[str] = field(default_factory=list)         # every page it worked on
    fields: list[dict] = field(default_factory=list)      # {"step", "label", "key", "value"} per field typed
    sent_fields: list[dict] = field(default_factory=list)  # every filled field when submit was clicked
    before: list[Path] = field(default_factory=list)      # right before the submit click
    after: list[Path] = field(default_factory=list)       # right after it

    @property
    def files(self) -> list[str]:
        return [f["value"] for f in self.fields if f.get("file")]


def _bring_up(page) -> None:
    try:
        page.bring_to_front()
    except Exception:
        pass
    print("\a")  # terminal bell


def stop_and_ask(page, ask, why: str, done_option: bool = False) -> str:
    """Stops with the window open. Returns 'go' (you fixed it there), 'skip' or 'done' (you sent it)."""
    _bring_up(page)
    extra = ", [d] if you submitted it yourself" if done_option else ""
    answer = ask(f"{why}\nFix it in the browser window and press [Enter] to go on{extra}, "
                 "or [s] to skip this job: ").strip().lower()
    if answer in ("s", "q"):
        return "skip"
    if done_option and answer == "d":
        return "done"
    return "go"


def wait_for_captcha(page, ask) -> bool:
    """If a captcha is showing, you solve it. Returns False if you chose to skip the job."""
    if not captcha_visible(page):
        return True
    return stop_and_ask(page, ask, "A captcha is showing in the browser window. The agent never solves one: "
                                   "tick or solve it yourself there.") == "go"


def consent_to_tick(label: str, required: bool) -> bool:
    """Pure rule: tick a box only when it is required and is about privacy/terms/truthfulness,
    never when it is about newsletters, talent pools or other positions."""
    return bool(required and CONSENT.search(label or "") and not NOT_CONSENT.search(label or ""))


def is_truth_box(label: str) -> bool:
    """Pure rule: a "my answers are true / complete" box."""
    return bool(TRUTH.search(label or ""))


def _in_frames(page, script: str) -> list[dict]:
    """Runs a marking script in the page and each of its frames; every result keeps its frame, so the
    element it marked is found again there."""
    from .formcheck import _frames
    out = []
    for frame in _frames(page):
        try:
            found = frame.evaluate(script)
        except Exception:
            continue
        for item in found:
            item["frame"] = frame
            out.append(item)
    return out


def _boxes(page) -> list[dict]:
    return _in_frames(page, _CHECKBOXES_JS)


def unticked_required(page, truth: bool | None = None) -> list[str]:
    """Labels of required boxes still unticked (truth: only / without the "true and complete" ones)."""
    return [" ".join(b["label"].split())[:200] for b in _boxes(page)
            if b["required"] and not b["checked"] and (truth is None or is_truth_box(b["label"]) == truth)]


def tick_required_consent(page, truth: bool = False) -> list[str]:
    """Ticks required privacy/terms boxes; "my answers are true" boxes only with truth=True."""
    ticked = []
    for b in _boxes(page):
        if b["checked"] or not consent_to_tick(b["label"], b["required"]):
            continue
        if is_truth_box(b["label"]) and not truth:
            continue
        loc = b["frame"].locator(f'[data-jobagent-cb="{b["idx"]}"]')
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


def _buttons(page) -> list[dict]:
    return _in_frames(page, _BUTTONS_JS)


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
            return b["frame"].locator(f'[data-jobagent-bt="{b["idx"]}"]')
    return None


def find_next(page, site):
    loc = _site_button(page, site.next_button if site else "")
    if loc is not None:
        text = (loc.inner_text(timeout=1000) or "").strip()
        if not SUBMIT_TEXT.match(text) and not PAY.search(text):
            return loc
    for b in _buttons(page):
        if not b["disabled"] and NEXT_TEXT.match(b["text"]) and not PAY.search(b["text"]):
            return b["frame"].locator(f'[data-jobagent-bt="{b["idx"]}"]')
    return None


def open_form(page, site) -> bool:
    """On an ad page without a form, click its own 'Apply' button to reach the form."""
    loc = _site_button(page, site.open_form if site else "")
    if loc is None:
        if page.locator("input:visible, textarea:visible, select:visible").count() >= 3:
            return False  # the form is already here
        for b in _buttons(page):
            if not b["disabled"] and OPEN_TEXT.match(b["text"]) and not PAY.search(b["text"]):
                loc = b["frame"].locator(f'[data-jobagent-bt="{b["idx"]}"]')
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


def _error_showing(page) -> str:
    try:
        return page.evaluate(deep(r"""() => {
          const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
          const bad = [...deepAll('[aria-invalid=true]')].filter(vis);
          if (bad.length) return 'invalid: ' + (bad[0].name || bad[0].id || 'a field');
          const alerts = [...deepAll('[role=alert], .error, .errors, .invalid-feedback, .field-error')]
            .filter(el => vis(el) && (el.innerText || '').trim().length > 2);
          return alerts.length ? (alerts[0].innerText || '').trim().slice(0, 160) : '';
        }"""))
    except Exception:
        return ""


def outcome(page, site, timeout: float = 30.0, captcha_before: bool = False) -> str:
    """'submitted' when the page confirms it, 'error' / 'captcha' when it asks for something, else 'unknown'.
    A captcha that was already showing before the click (you ticked it) does not count as a new one."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if page_confirms(page, site):
            return "submitted"
        if _error_showing(page):
            return "error"
        if not captcha_before and captcha_visible(page):
            return "captcha"
        page.wait_for_timeout(1000)
    return "unknown"


def run(page, context, settings, files: dict, values: dict, folder: Path | None, ask=input,
        max_steps: int = 12, letter: str = "") -> Result:
    """Fills and submits the form that is open in `page`. See the module text for every rule."""
    from .browser import ClickRefused, fill_page, guessed_keys, handle_auth

    res = Result()
    if not modes.may_send(settings):
        res.detail = modes.ASSIST_REFUSAL
        return res
    if has_placeholders(letter or values.get("cover_letter_text", "")):
        res.detail = "The letter still has a [TODO] or [...] gap. Fill it with Edit letter first; nothing was sent."
        return res
    cfg = settings.section("applying", default={}) or {}
    consent_ok = bool(cfg.get("accept_required_consent", True))
    guessed = guessed_keys(settings.profile)
    uploaded: set = set()
    checked_pay: set = set()   # pages where you already said the payment question is handled

    def skipped(why: str) -> Result:
        res.detail = why
        return res

    def turned_away(step: int) -> Result | None:
        """The site blocks the agent's browser: it stops there and never tries to get around it."""
        words = blocked_page(page)
        if not words:
            return None
        shoot(page, folder, f"step{step}-blocked", res.shots)
        res.status = "blocked"
        res.detail = f'The site turned the agent\'s browser away ("{words}"), so nothing was sent.'
        return res

    for step in range(1, max_steps + 1):
        if is_board_link(page.url):
            return skipped("This page is on LinkedIn, Indeed, StepStone or XING: the agent never fills or sends there.")
        if page.url not in res.urls:
            res.urls.append(page.url)
        if turned_away(step):
            return res
        lang = language_unguarded(page)
        if lang:
            name = "a language" if lang == "other" else f"'{lang}'"
            answer = stop_and_ask(page, ask, f"This page is in {name} that the agent's button and consent words do "
                                             "not cover (German and English only), so it ticks and clicks nothing "
                                             "here. Do this page yourself.", done_option=True)
            if answer == "skip":
                return skipped("Skipped: the page is in a language the agent cannot check.")
            if answer == "done":
                res.status, res.detail = "unconfirmed", "You submitted it yourself."
                return res
            if context.pages:
                page = context.pages[-1]
            continue
        site = sites_mod.for_url(page.url)
        if step == 1 or not page.locator("input:visible, textarea:visible, select:visible").count():
            open_form(page, site)
        try:
            for label in handle_auth(page, context, settings.profile, ask, auto=True, consent=consent_ok):
                res.ticked.append(label)
        except ClickRefused as exc:
            print(exc)
        # A captcha in front of the form (a check page) is yours before anything else; one inside the
        # form is left for the end of the page, so its answer has not expired by the time it is sent.
        if not page.locator("input:visible, textarea:visible, select:visible").count():
            if not wait_for_captcha(page, ask):
                return skipped("Skipped at the captcha.")
            if turned_away(step):         # some sites ask for a captcha, then block anyway
                return res
        pay = payment_asked(page) if page.url not in checked_pay else ""
        if pay:
            if stop_and_ask(page, ask, f"This page is about a payment ({pay[:80]}). The agent never pays or "
                                       "clicks anything about paying.") == "skip":
                return skipped("Skipped: the page asks for a payment.")
            checked_pay.add(page.url)
        typed: list[dict] = []
        problems: list[str] = []
        filled = fill_page(page, values, files, uploaded, site=site, typed=typed, guess_files=False,
                           problems=problems)
        res.fields += [{"step": step, **f} for f in typed]
        if filled:
            print(f"Step {step}: filled {len(filled)} field(s)" + "".join(f"\n  {f}" for f in filled))
        if consent_ok:
            for label in tick_required_consent(page):
                res.ticked.append(label)
                print(f"  ticked (required): {label[:110]}")
        # Required fields your profile has no answer for: asked in the terminal (answers.py), then
        # whatever is left, and files the form would not take, are yours to do in the window
        missing = required_missing(page)
        if missing:
            answered: list[dict] = []
            answers.ask_required(page, ask, settings.data_dir, answered)
            res.fields += [{"step": step, **f} for f in answered]
            typed += answered
            missing = required_missing(page)
        while missing or problems:
            shoot(page, folder, f"step{step}-missing", res.shots)
            why = ("These required fields are still empty: " + "; ".join(missing[:8]) if missing else
                   "Files the form did not take: " + "; ".join(problems[:4]))
            if stop_and_ask(page, ask, why) == "skip":
                return skipped("Skipped: required fields left empty.")
            problems = []
            missing = required_missing(page)
        # "My answers are true / complete": only when nothing on this page was a guess
        truth = unticked_required(page, truth=True)
        if truth:
            guesses = [f"{f['label'][:40]} = {f['value'][:40]}" for f in typed if f["key"] in guessed]
            if consent_ok and not guesses:
                for label in tick_required_consent(page, truth=True):
                    res.ticked.append(label)
                    print(f"  ticked (every answer is from your profile, CV or you): {label[:90]}")
            else:
                why = ("This page asks you to confirm that your answers are true and complete"
                       + (f", and the agent guessed: {'; '.join(guesses[:4])}" if guesses else "")
                       + ". Check the answers and tick that box yourself if they are right.")
                if stop_and_ask(page, ask, why) == "skip":
                    return skipped("Skipped: the answers need your check.")
        left = unticked_required(page)
        if left and stop_and_ask(page, ask, "These required boxes are not ticked: " + "; ".join(t[:80] for t in left[:5])
                                 + ". Tick them yourself if they are right.") == "skip":
            return skipped("Skipped: required boxes left unticked.")
        shoot(page, folder, f"step{step}-filled", res.shots)
        send = find_submit(page, site)
        if send is not None:
            if not wait_for_captcha(page, ask):
                return skipped("Skipped at the captcha.")
            res.before += [p for p in [shoot(page, folder, "before-send", res.shots)] if p]
            res.sent_fields = [{"page": page.url, **f} for f in field_values(page)]
            print("Submitting the application...")
            had_captcha = captcha_visible(page)
            send.click(timeout=10000)
            result = outcome(page, site, captcha_before=had_captcha)
            rounds = 0
            while result in ("captcha", "error") and rounds < 3:
                rounds += 1
                shoot(page, folder, f"after-send-{result}", res.shots)
                why = ("A captcha appeared after submitting. Solve it yourself in the window." if result == "captcha"
                       else f"The page shows a problem after submitting: {_error_showing(page) or 'see the window'}.")
                answer = stop_and_ask(page, ask, why, done_option=True)
                if answer == "skip":
                    res.after += [p for p in [shoot(page, folder, "after-send", res.shots)] if p]
                    res.status, res.detail = "unconfirmed", "Stopped after a problem on the submit step; check it."
                    return res
                if answer == "done":
                    res.status, res.detail = "unconfirmed", "You submitted it yourself."
                    res.after += [p for p in [shoot(page, folder, "after-send", res.shots)] if p]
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
            res.after += [p for p in [shoot(page, folder, "after-send", res.shots)] if p]
            if page.url not in res.urls:
                res.urls.append(page.url)
            if result == "submitted":
                res.status, res.detail = "submitted", "The page confirmed the application."
            else:
                res.status, res.detail = "unconfirmed", "Submitted, but the page showed no clear confirmation."
            return res
        nxt = find_next(page, site)
        if nxt is not None:
            if not wait_for_captcha(page, ask):
                return skipped("Skipped at the captcha.")
            nxt.click(timeout=10000)
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(1500)
            continue
        answer = stop_and_ask(page, ask, "The agent does not understand this page: it finds no next or submit "
                                         "button. Go on to the next step yourself.", done_option=True)
        if answer == "skip":
            return skipped("Skipped: no submit button found.")
        if answer == "done":
            res.status, res.detail = "unconfirmed", "You submitted it yourself."
            return res
        if context.pages:
            page = context.pages[-1]
    return skipped(f"Stopped after {max_steps} steps without a submit button.")
