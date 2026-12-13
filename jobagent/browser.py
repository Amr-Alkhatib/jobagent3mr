"""Browser assistant for company career portals, running on THIS computer only.

What it does, in a visible browser window you can watch and take over at any time:
- logs in with an account saved in your OS credential store, or (after you confirm in
  the terminal) creates a new account with a generated password that is saved first;
- fetches the sign-up verification code/link from your TUM mailbox;
- fills every form field it can match from profile.yaml and uploads your CV and letter.

What it never does:
- click a button that submits or sends an application (hard-coded guard below);
- tick terms/consent/privacy boxes, solve CAPTCHAs, or touch LinkedIn/Indeed/StepStone/XING;
- open a verification link that is not on the portal's own domain;
- listen on a network port or accept commands from anywhere but your own terminal.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from . import vault
from .apply import is_board_link
from .mailcodes import base_domain, wait_for_verification

log = logging.getLogger("jobagent.browser")

# ---------- click guard ----------

FORBIDDEN_CLICK = re.compile(
    r"bewerbung\s*(absenden|senden|abschicken|einreichen)|jetzt bewerben|^bewerben$|absenden|abschicken|einreichen|"
    r"submit|send application|apply( now)?$|finish application|complete application|bestellen|kaufen|pay|zahlen",
    re.I,
)
LOGIN_CLICK = re.compile(r"^(log ?in|sign ?in|anmelden|einloggen|login|weiter|continue|next)$", re.I)
SIGNUP_CLICK = re.compile(r"(registrieren|konto erstellen|account erstellen|create account|sign ?up|register|konto anlegen)", re.I)
VERIFY_CLICK = re.compile(r"(bestätigen|verifizieren|verify|confirm|weiter|continue|aktivieren|activate)", re.I)


class ClickRefused(RuntimeError):
    pass


def safe_click(locator, allowed: re.Pattern) -> str:
    """Click only buttons whose text matches `allowed` and never anything that submits an application."""
    text = (locator.inner_text(timeout=2000) or locator.get_attribute("value") or "").strip()
    if FORBIDDEN_CLICK.search(text) or not allowed.search(text):
        raise ClickRefused(f"Refusing to click {text!r}; please click it yourself if you want to.")
    locator.click()
    return text


# ---------- field matching (pure, unit-tested) ----------

AUTOCOMPLETE = {
    "given-name": "first_name", "family-name": "last_name", "name": "full_name", "email": "email",
    "tel": "phone", "tel-national": "phone", "postal-code": "postal_code", "address-level2": "city",
    "street-address": "street", "address-line1": "street", "country-name": "country", "country": "country",
    "bday": "birth_date", "url": "website", "username": "email", "new-password": "password",
    "current-password": "password",
}

# Order matters: more specific keys first
FIELD_PATTERNS: list[tuple[str, str]] = [
    ("password_confirm", r"(confirm|repeat|wiederhol|bestätig|retype).{0,20}(password|passwort|kennwort)|(password|passwort).{0,10}(confirm|wiederhol|bestätig)"),
    ("password", r"password|passwort|kennwort"),
    ("verification_code", r"verification|verifizierung|bestätigungscode|one.?time|otp|sicherheitscode|^code$|\bcode\b"),
    ("first_name", r"first.?name|given.?name|vorname|fname"),
    ("last_name", r"last.?name|family.?name|surname|nachname|lname|familienname"),
    ("salutation", r"salutation|anrede|title\b|gender|geschlecht"),
    ("email", r"e-?mail"),
    ("phone", r"phone|telefon|mobil|handy|\btel\b"),
    ("street", r"street|straße|strasse|address.?line|adresse|anschrift"),
    ("postal_code", r"zip|postal|postleitzahl|\bplz\b|postcode"),
    ("city", r"\bcity\b|\bort\b|stadt|wohnort|town"),
    ("country", r"country|land\b|staat\b"),
    ("birth_date", r"birth|geburt"),
    ("nationality", r"nationality|staatsangehörigkeit|nationalität"),
    ("linkedin", r"linkedin"),
    ("github", r"github"),
    ("website", r"website|portfolio|homepage|webseite|personal.?site"),
    ("salary", r"salary|gehalt|vergütung|compensation|stundenlohn"),
    ("start_date", r"start|eintritt|verfügbar|available|earliest"),
    ("hours", r"hours|stunden|wochenstunden"),
    ("university", r"university|universität|hochschule|school|institution"),
    ("degree", r"degree|abschluss"),
    ("field_of_study", r"field of study|studiengang|studienfach|major|fachrichtung"),
    ("semester", r"semester"),
    ("graduation", r"graduation|abschlussdatum|studienende"),
    ("source", r"how did you hear|wie (sind|bist) (sie|du).*aufmerksam|quelle|source|referral"),
    ("cover_letter_text", r"cover.?letter|anschreiben|motivation|message to|nachricht|why .*join|warum"),
    ("full_name", r"\bname\b|full.?name|vollständiger name"),
]

FILE_PATTERNS = [
    ("enrollment_file", r"immatrikul|immatrikulations|studienbescheinigung|enrol+ment|certificate of enrol|student status|studierendenstatus|einschreibung"),
    ("cover_letter_file", r"cover|anschreiben|motivation"),
    ("cv_file", r"resume|résumé|\bcv\b|lebenslauf|curriculum"),
]


def match_field(desc: dict) -> str | None:
    """Map one form element's description to a profile field key (or None)."""
    ftype = (desc.get("type") or "").lower()
    if ftype in ("hidden", "submit", "button", "image", "reset", "checkbox", "radio"):
        return None
    text = " ".join(str(desc.get(k) or "") for k in ("label", "name", "id", "placeholder", "aria")).lower()
    if ftype == "file":
        for key, pat in FILE_PATTERNS:
            if re.search(pat, text):
                return key
        return "cv_file"
    if ftype == "password":
        return "password_confirm" if re.search(FIELD_PATTERNS[0][1], text) else "password"
    ac = (desc.get("autocomplete") or "").lower().split()
    for token in ac:
        if token in AUTOCOMPLETE:
            return AUTOCOMPLETE[token]
    if ftype == "email":
        return "email"
    if ftype == "tel":
        return "phone"
    for key, pat in FIELD_PATTERNS:
        if key.startswith("password"):
            continue
        if re.search(pat, text):
            if key == "cover_letter_text" and desc.get("tag") != "textarea":
                continue
            return key
    return None


def form_values(profile: dict) -> dict[str, str]:
    """All values the filler may type, from profile.yaml (form_data overrides the defaults)."""
    first, _, last = (profile.get("name") or "").partition(" ")
    edu = profile.get("education") or {}
    langs = profile.get("languages") or {}
    values = {
        "first_name": first, "last_name": last, "full_name": profile.get("name", ""),
        "email": profile.get("email", ""), "phone": profile.get("phone", ""), "city": profile.get("city", ""),
        "linkedin": profile.get("linkedin", ""), "github": profile.get("github", ""),
        "website": profile.get("website", ""), "university": edu.get("university", ""),
        "degree": edu.get("degree", ""), "semester": str(edu.get("semester", "")),
        "graduation": str(edu.get("expected_graduation", "")),
        "start_date": str(profile.get("available_from", "")), "hours": str(profile.get("hours_per_week", "")),
        "languages": ", ".join(f"{k.title()} {v}" for k, v in langs.items()),
        "salary": (profile.get("screening_facts") or {}).get("salary_expectation", ""),
        "source": "Online job board",
    }
    values.update({k: str(v) for k, v in (profile.get("form_data") or {}).items() if v not in (None, "")})
    # Never type placeholders into a real form
    return {k: v for k, v in values.items() if v and "TODO" not in v}


# ---------- page inspection and filling ----------

DESCRIBE_JS = r"""
() => {
  const out = [];
  const els = document.querySelectorAll('input, select, textarea');
  let i = 0;
  for (const el of els) {
    const r = el.getBoundingClientRect();
    const visible = r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
    if (!visible && el.type !== 'file') continue;
    const idx = 'ja' + (i++);
    el.setAttribute('data-jobagent', idx);
    let label = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label = l.innerText; }
    if (!label) { const l = el.closest('label'); if (l) label = l.innerText; }
    if (!label && el.getAttribute('aria-labelledby')) {
      label = el.getAttribute('aria-labelledby').split(' ').map(id => (document.getElementById(id)||{}).innerText||'').join(' ');
    }
    if (!label) {  // nearby text, but only from a wrapper that holds this one field
      const p = el.parentElement;
      if (p && p.querySelectorAll('input, select, textarea').length === 1) label = (p.innerText || '').slice(0, 80);
    }
    out.push({idx, tag: el.tagName.toLowerCase(), type: el.type || '', name: el.name || '', id: el.id || '',
      placeholder: el.placeholder || '', aria: el.getAttribute('aria-label') || '',
      autocomplete: el.getAttribute('autocomplete') || '', label: (label||'').trim().slice(0, 120),
      value: el.type === 'file' ? '' : (el.value || ''), required: el.required});
  }
  return out;
}
"""


def _frames(page):
    return [page.main_frame, *[f for f in page.frames if f != page.main_frame]]


def fill_page(page, values: dict[str, str], files: dict[str, Path]) -> list[str]:
    """Fill empty fields we can match. Returns a list of 'label -> key' lines."""
    filled = []
    for frame in _frames(page):
        try:
            descs = frame.evaluate(DESCRIBE_JS)
        except Exception:
            continue
        for d in descs:
            key = match_field(d)
            if not key or key.startswith("password") or key == "verification_code":
                continue
            loc = frame.locator(f'[data-jobagent="{d["idx"]}"]')
            label = d["label"] or d["name"] or d["placeholder"] or d["id"]
            try:
                if d["type"] == "file":
                    path = files.get(key) or (files.get("cv_file") if key == "cover_letter_file" else None)
                    if path and path.exists():
                        loc.set_input_files(str(path))
                        filled.append(f"{label[:40]} -> {path.name}")
                    continue
                if d["value"]:
                    continue  # never overwrite what is already there
                value = values.get(key)
                if not value:
                    continue
                if d["tag"] == "select":
                    options = loc.locator("option").all_inner_texts()
                    pick = next((o for o in options if o.strip() and (value.lower() in o.lower() or o.lower().strip() in value.lower())), None)
                    if pick:
                        loc.select_option(label=pick)
                        filled.append(f"{label[:40]} -> {pick}")
                    continue
                loc.fill(value)
                filled.append(f"{label[:40]} -> {key}")
            except Exception as exc:
                log.info("Could not fill %s: %s", label, exc)
    return filled


def auth_state(page) -> str:
    """'signup' (2+ password fields), 'login' (1), or 'none'."""
    n = page.locator("input[type=password]:visible").count()
    return "signup" if n >= 2 else "login" if n == 1 else "none"


def _fill_credentials(page, username: str, password: str, confirm: bool = False) -> None:
    user = page.locator('input[type=email]:visible, input[autocomplete=username]:visible, '
                        'input[name*=mail i]:visible, input[name*=user i]:visible, input[id*=mail i]:visible').first
    if user.count():
        user.fill(username)
    pws = page.locator("input[type=password]:visible")
    pws.nth(0).fill(password)
    if confirm and pws.count() > 1:
        pws.nth(1).fill(password)


def _button(page, pattern: re.Pattern):
    for loc in page.locator("button:visible, input[type=submit]:visible, a[role=button]:visible").all():
        text = (loc.inner_text(timeout=1000) or loc.get_attribute("value") or "").strip()
        if text and pattern.search(text) and not FORBIDDEN_CLICK.search(text):
            return loc
    return None


def login(page, domain: str, account: dict) -> None:
    _fill_credentials(page, account["username"], account["password"])
    btn = _button(page, LOGIN_CLICK)
    if btn:
        safe_click(btn, LOGIN_CLICK)
        page.wait_for_load_state("domcontentloaded")
    else:
        print("Filled your login. Click the sign-in button yourself.")


def signup(page, context, domain: str, profile: dict, ask=input) -> None:
    email_addr = profile.get("email", "")
    ok = ask(f"Create a new account on {domain} with {email_addr}? [y/N] ").strip().lower()
    if ok != "y":
        print("Not creating an account.")
        return
    password = vault.new_password()
    vault.save_portal_account(domain, email_addr, password)  # saved before anything is sent
    values = form_values(profile)
    fill_page(page, values, {})
    _fill_credentials(page, email_addr, password, confirm=True)
    print("Filled the sign-up form. The password is saved in your Windows Credential Manager.")
    ask("Read and tick the terms/privacy boxes yourself if you agree, then press Enter here... ")
    started = datetime.now(timezone.utc).replace(tzinfo=None)
    btn = _button(page, SIGNUP_CLICK)
    if btn:
        safe_click(btn, SIGNUP_CLICK)
    else:
        ask("Click the create-account button yourself, then press Enter... ")
    page.wait_for_timeout(3000)
    print("Waiting for the verification email (up to 3 minutes)...")
    found = wait_for_verification(context, domain, started)
    if found.get("link"):
        if base_domain(found["link"]) == base_domain(domain):
            page.goto(found["link"])
            print("Opened the verification link.")
        else:
            print(f"Verification link is on another domain ({found['link']}); open it yourself if it looks right.")
    elif found.get("code"):
        field = page.locator('input[autocomplete=one-time-code]:visible, input[name*=code i]:visible, '
                             'input[id*=code i]:visible, input[name*=otp i]:visible, input[name*=token i]:visible').first
        if not field.count():
            texts = page.locator("input[type=text]:visible, input[type=number]:visible, input:not([type]):visible")
            field = texts.first if texts.count() == 1 else field
        if field.count():
            field.fill(found["code"])
            btn = _button(page, VERIFY_CLICK)
            if btn:
                safe_click(btn, VERIFY_CLICK)
            print("Entered the verification code.")
        else:
            print(f"Verification code: {found['code']} (type it in, I could not find the box).")


def handle_auth(page, context, profile: dict, ask=input) -> None:
    domain = urlparse(page.url).netloc.lower().removeprefix("www.")
    state = auth_state(page)
    if state == "none":
        return
    account = vault.portal_account(domain)
    if state == "login" and account:
        print(f"Logging in to {domain} with your saved account.")
        login(page, domain, account)
        return
    if state == "signup":
        signup(page, context, domain, profile, ask)
        return
    choice = ask(f"{domain} asks you to sign in. [e]xisting account / [c]reate account / [s]kip: ").strip().lower()
    if choice == "e":
        import getpass
        username = ask("Username or email: ").strip() or profile.get("email", "")
        password = getpass.getpass("Password (saved to Credential Manager, never to files): ")
        vault.save_portal_account(domain, username, password)
        login(page, domain, {"username": username, "password": password})
    elif choice == "c":
        link = _button(page, SIGNUP_CLICK) or page.get_by_role("link", name=SIGNUP_CLICK).first
        if link and link.count():
            link.click()
            page.wait_for_load_state("domcontentloaded")
            page.wait_for_timeout(1500)
        signup(page, context, domain, profile, ask)


def browser_context(playwright, profile_dir: Path, channel: str = "msedge"):
    """The agent's own browser profile (cookies, logins) inside data/, separate from your normal browser."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    import os
    # Always visible for real use; JOBAGENT_HEADLESS=1 exists only for the automated tests
    kwargs = {"headless": os.environ.get("JOBAGENT_HEADLESS") == "1", "viewport": {"width": 1280, "height": 900}}
    if channel and channel != "chromium":
        kwargs["channel"] = channel
    return playwright.chromium.launch_persistent_context(str(profile_dir), **kwargs)


def assist(url: str, settings, files: dict[str, Path], ask=input, wait_first: bool = False) -> None:
    """Opens `url` in the agent's browser and fills the application form there. With wait_first, it
    waits until you have clicked your way to the form (from a job ad or a search) before filling."""
    if is_board_link(url):
        raise RuntimeError("The browser assistant does not automate LinkedIn, Indeed, StepStone or XING.")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is missing: pip install -e . && playwright install chromium") from exc
    allowed = {p.resolve() for p in (settings.root / "cv", settings.data_dir)}
    for path in files.values():  # uploads only from the project's own cv/ and data/ folders
        if not any(a in path.resolve().parents for a in allowed):
            raise RuntimeError(f"Refusing to upload {path}: only files from cv/ or data/ are allowed.")

    channel = settings.section("browser", "channel", default="msedge")
    values = form_values(settings.profile)
    with sync_playwright() as p:
        context = browser_context(p, settings.data_dir / "browser-profile", channel)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        if wait_first:
            cmd = ask("When the company's application form is open in that window, press [Enter] to fill it "
                      "([q] to finish): ").strip().lower()
            if cmd == "q":
                context.close()
                return
            page = context.pages[-1] if context.pages else page
        while True:
            if is_board_link(page.url):
                print("That page is on LinkedIn, Indeed, StepStone or XING: the agent never fills forms there. "
                      "Open the company's own career site in that window instead.")
            else:
                try:
                    handle_auth(page, context, settings.profile, ask)
                    filled = fill_page(page, values, files)
                    print(f"Filled {len(filled)} field(s):" + "".join(f"\n  {f}" for f in filled))
                except ClickRefused as exc:
                    print(exc)
            print("Check every field and fix anything wrong. Consent boxes, CAPTCHAs and the final "
                  "submit are yours. The agent never submits.")
            cmd = ask("[Enter] fill again (e.g. after you clicked Next)  [q] finish: ").strip().lower()
            if cmd == "q":
                break
            if context.pages:
                page = context.pages[-1]
        context.close()
