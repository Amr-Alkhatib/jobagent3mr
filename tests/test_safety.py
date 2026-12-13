"""Review fixes: the agent never clicks anything that applies, only trusts the portal's own mail and
links, only opens http(s) links, and only gives the TUM password to a TUM page."""
import email.message
from datetime import datetime, timedelta, timezone

import pytest

from jobagent import apply as applying
from jobagent import mailbox, mailcodes
from jobagent.browser import FORBIDDEN_CLICK, LOGIN_CLICK, SIGNUP_CLICK, VERIFY_CLICK, click_allowed
from jobagent.sources import email_alerts


# ---------- click guard ----------

@pytest.mark.parametrize("text, allowed", [
    ("Registrieren und bewerben", SIGNUP_CLICK),
    ("Konto erstellen und Bewerbung absenden", SIGNUP_CLICK),
    ("Bewerbung bestätigen", VERIFY_CLICK),
    ("Jetzt bewerben", SIGNUP_CLICK),
    ("Create account and apply", SIGNUP_CLICK),
    ("Sign up & submit application", SIGNUP_CLICK),
    ("Weiter", VERIFY_CLICK),          # after a code, "Weiter" may be the next application step
    ("Continue", VERIFY_CLICK),
    ("Kostenpflichtig bestellen", LOGIN_CLICK),
])
def test_never_clicks_anything_that_applies_or_submits(text, allowed):
    assert not click_allowed(text, allowed)


def test_hidden_labels_count_too():
    # An arrow icon whose aria-label says what it really does
    assert not click_allowed("→", SIGNUP_CLICK, "→ Submit application")
    assert FORBIDDEN_CLICK.search("Bewerbung übermitteln")


@pytest.mark.parametrize("text, allowed", [
    ("Bestätigen", VERIFY_CLICK), ("Verify", VERIFY_CLICK), ("Konto erstellen", SIGNUP_CLICK),
    ("Registrieren", SIGNUP_CLICK), ("Anmelden", LOGIN_CLICK), ("Sign in", LOGIN_CLICK),
])
def test_plain_account_buttons_still_work(text, allowed):
    assert click_allowed(text, allowed)


# ---------- verification mail: sender, code, link ----------

def test_only_mail_from_the_portal_counts():
    assert mailcodes.sender_matches("ACME Karriere <noreply@acme.de>", "careers.acme.de")
    assert mailcodes.sender_matches("noreply@mail.acme.de", "https://careers.acme.de/job/1")
    assert mailcodes.sender_matches("SAP <no-reply@successfactors.com>", "career5.successfactors.eu")
    assert not mailcodes.sender_matches("Your code <noreply@evil.example>", "careers.acme.de")
    assert not mailcodes.sender_matches("x@evilacme.de", "careers.acme.de")
    assert not mailcodes.sender_matches("acme.de <x@evil.example>", "careers.acme.de")   # display name is not the address
    assert not mailcodes.sender_matches("", "careers.acme.de")


@pytest.mark.parametrize("text, code", [
    ("Ihr Bestätigungscode lautet: 482913. Gültig 10 Minuten.", "482913"),
    ("Your verification code is\n\n   771204\n\nIt expires soon.", "771204"),
    ("Willkommen!\nIhr Code:\nAB12CD\n", "AB12CD"),
    ("Bitte bestätigen Sie Ihr Konto.\nACME GmbH, Musterstraße 1, 74076 Heilbronn", None),
    ("Confirm your account. Post code: 74076", None),
    ("Bestätigen Sie Ihre E-Mail.\nACME GmbH\nMusterstraße 1\n74076 Heilbronn", None),
    ("Welcome 2026!", None),
])
def test_codes_are_not_postal_codes(text, code):
    assert mailcodes.find_code(text) == code


def test_links_only_on_the_portals_own_site():
    allowed = mailcodes.link_allowed
    assert allowed("https://jobs.acme.de/confirm?t=1", "careers.acme.de")
    assert allowed("https://acme.de/verify", "careers.acme.de")
    assert not allowed("https://evilacme.de/verify", "careers.acme.de")
    assert not allowed("https://acme.de.evil.example/verify", "careers.acme.de")
    assert not allowed("javascript:alert(1)//acme.de", "careers.acme.de")
    assert not allowed("file:///C:/Windows/acme.de", "careers.acme.de")
    # Shared platforms: only this company's portal, never another company's page there
    assert allowed("https://acme.jobs.personio.de/verify?x=1", "acme.jobs.personio.de")
    assert not allowed("https://other.jobs.personio.de/verify?x=1", "acme.jobs.personio.de")
    assert not allowed("https://jobs.personio.de/verify", "acme.jobs.personio.de")
    html = '<a href="https://evilacme.de/verify?t=1">x</a><a href="https://jobs.acme.de/confirm?token=abc">ok</a>'
    assert mailcodes.extract("Bitte bestätigen", html, "careers.acme.de")["link"] == "https://jobs.acme.de/confirm?token=abc"


class FakeImap:
    """Read-only IMAP stand-in: SEARCH returns every message, FETCH returns it."""

    def __init__(self, messages):
        self.messages = messages
        self.searches = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def select(self, *a, **k):
        return "OK", [b""]

    def search(self, *criteria):
        self.searches.append(criteria)
        return "OK", [" ".join(str(i + 1) for i in range(len(self.messages))).encode()]

    def fetch(self, num, what):
        return "OK", [(b"", self.messages[int(num) - 1].as_bytes())]


def _mail(sender, subject, body, html=""):
    msg = email.message.EmailMessage()
    msg["From"], msg["Subject"] = sender, subject
    msg["Date"] = email.utils.format_datetime(datetime.now(timezone.utc))
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


def test_code_from_a_stranger_is_ignored(monkeypatch):
    fake = FakeImap([
        _mail("ACME Karriere <noreply@acme.de>", "Ihr Bestätigungscode", "Ihr Code: 482913"),
        _mail("Phisher <code@evil.example>", "Your confirmation code", "Your code: 999999"),  # newest
    ])
    monkeypatch.setattr(mailbox, "is_configured", lambda: True)
    monkeypatch.setattr(mailbox, "open_imap", lambda: fake)
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)
    assert mailcodes.from_imap("careers.acme.de", since, timeout=1, poll=0)["code"] == "482913"

    fake.messages = fake.messages[1:]   # only the stranger's mail: nothing is used
    assert mailcodes.from_imap("careers.acme.de", since, timeout=0.2, poll=0) is None


def test_codes_are_only_read_over_imap_with_the_sender_check(monkeypatch):
    """No webmail fallback: a webmail list shows names, not checked senders. Without IMAP, you type it."""
    assert not hasattr(mailcodes, "from_webmail") and not hasattr(mailcodes, "is_tum_login_page")
    monkeypatch.setattr(mailcodes, "from_imap", lambda *a, **k: None)
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    since = datetime.now(timezone.utc).replace(tzinfo=None)
    context = object()   # a browser context that must not be touched
    assert mailcodes.wait_for_verification(context, "careers.acme.de", since, timeout=0) == {"code": None, "link": None}


# ---------- job-alert emails ----------

def test_alert_links_must_be_on_the_board_itself():
    evil = "https://evil.example/stepstone.de/stellenangebote--Werkstudent-IT--1234567-inline.html"
    assert email_alerts.canonical("stepstone", evil) is None
    assert email_alerts.canonical("stepstone", "javascript:alert(1)//stepstone.de/stellenangebote--a--1-inline.html") is None
    assert email_alerts.canonical("linkedin", "https://evil.example/linkedin.com/jobs/view/123/") is None
    assert email_alerts.canonical("indeed", "https://indeed.evil.example/viewjob?jk=1a2b3c4d5e") is None
    good = "https://www.stepstone.de/stellenangebote--Werkstudent-IT-Heilbronn-Lidl--1234567-inline.html?cid=x"
    assert email_alerts.canonical("stepstone", good) == (
        "1234567", "https://www.stepstone.de/stellenangebote--Werkstudent-IT-Heilbronn-Lidl--1234567-inline.html")
    # A tracking redirect that hides another site is dropped as well
    wrapped = "https://click.stepstone.de/r?url=https%3A%2F%2Fevil.example%2Fstellenangebote--a--1-inline.html"
    assert email_alerts.canonical("stepstone", wrapped) is None


def test_alert_sender_is_judged_by_its_address():
    assert email_alerts._board_for("StepStone <jobagent@stepstone.de>") == "stepstone"
    assert email_alerts._board_for("StepStone <alert@mail.stepstone.com>") == "stepstone"
    assert email_alerts._board_for("LinkedIn <jobalerts-noreply@linkedin.com>") == "linkedin"
    assert email_alerts._board_for("Indeed <alert@jobalert.indeed.com>") == "indeed"
    assert email_alerts._board_for("linkedin.com <x@evil-linkedin.com>") is None
    assert email_alerts._board_for("x@notindeed.com") is None


def test_stepstone_de_alerts_are_read(monkeypatch):
    fake = FakeImap([])
    monkeypatch.setattr(mailbox, "is_configured", lambda: True)
    monkeypatch.setattr(mailbox, "open_imap", lambda: fake)
    email_alerts.collect({"days_back": 2})
    searched = [c[-1] for c in fake.searches]
    assert '"stepstone.de"' in searched and '"stepstone.com"' in searched


# ---------- links in the digest and when opening ----------

def test_only_web_links_are_shown_or_opened(tmp_path, monkeypatch):
    from jobagent.digest import _card
    opened = []
    monkeypatch.setattr(applying.webbrowser, "open", opened.append)
    for bad in ("javascript:alert(1)//stepstone.de", "file:///C:/Windows/System32/calc.exe", "data:text/html,x"):
        with pytest.raises(ValueError):
            applying.open_link(bad)
    applying.open_link("https://www.stepstone.de/x")
    assert opened == ["https://www.stepstone.de/x"]

    row = {"key": "abcdef1234", "title": "Werkstudent IT", "company": "ACME", "location": "Heilbronn",
           "url": "javascript:alert(1)//www.stepstone.de", "extra_urls": ["https://jobs.acme.de/1"],
           "source": "stepstone", "status": "scored", "score": 50, "score_breakdown": [], "flags": [],
           "draft": None, "apply_email": "", "explanation": ""}
    html = _card(row, tmp_path, interactive=False)
    assert "javascript:" not in html and 'href="https://jobs.acme.de/1"' in html
    assert applying.apply_target(row) == ("https://jobs.acme.de/1", "company")
