"""What the form filler knows about common career-site systems (applicant tracking systems).

Each entry says where the form really is, which control takes the CV, which button moves to the next
step and which one sends, and how the page looks after a successful send. The facts follow the site
notes of AIHawk (github.com/feder-cr/Jobs_Applier_AI_Agent, MIT licence, (c) 2026 feder-cr), checked
against how these sites are built; the code here is our own.

Anything not listed falls back to the generic rules in browser.py.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

from .textutil import host_of, on_domain


@dataclass(frozen=True)
class Site:
    name: str
    hosts: tuple[str, ...]
    apply_path: str = ""            # added to the ad's address to reach the form (once)
    open_form: str = ""             # clicked first when the ad page has the form behind a button
    cv_input: str = ""              # the file input that takes the CV
    cv_button: str = ""             # a button that opens the file chooser, where the input refuses files
    skip_files: tuple[str, ...] = ()  # file inputs to leave alone (e.g. "autofill from resume")
    next_button: str = ""           # moves a multi-step form on
    submit: str = ""                # the control that sends the application
    done_url: tuple[str, ...] = ()  # address fragments seen after a successful send
    done_text: tuple[str, ...] = ()  # page text seen after a successful send (lower case)
    closed_url: tuple[str, ...] = ()  # address fragments of a closed posting
    notes: str = ""
    extra: dict = field(default_factory=dict)


SITES: tuple[Site, ...] = (
    Site("Personio", ("jobs.personio.de", "jobs.personio.com"), apply_path="/apply",
         cv_button='[aria-labelledby="doc-label-cv"] button',
         submit='form button[type="submit"]',
         notes="The hidden CV input refuses files: the 'Datei hinzufügen' button takes them."),
    Site("Greenhouse", ("greenhouse.io",),
         cv_button="[aria-labelledby='upload-label-resume'] button", cv_input="#resume",
         submit="button[type='submit']", done_url=("/confirmation",), closed_url=("error=true",)),
    Site("Lever", ("jobs.lever.co", "jobs.eu.lever.co"), apply_path="/apply",
         cv_input='input[name="resume"]', submit="#btn-submit",
         done_url=("/thanks", "leverappid="), done_text=("application submitted",)),
    # SAP's own job site (jobs.sap.com) sends "Apply now" here. The form is built from web components
    # (the fields sit in their shadow roots; deepdom.py reads them) and confirms on /success.
    Site("SmartRecruiters", ("jobs.smartrecruiters.com", "careers.smartrecruiters.com"), open_form="#st-apply",
         cv_button="[data-test='resume-upload'] div", next_button="button:has-text('Next')",
         submit="[data-test='footer-submit']", done_url=("/success",),
         done_text=("application submitted", "bewerbung wurde übermittelt", "bewerbung übermittelt")),
    Site("Workday", ("myworkdayjobs.com", "myworkdaysite.com"), apply_path="/apply",
         open_form='[data-automation-id="applyManually"]',
         cv_input='[data-automation-id="file-upload-input-ref"]',
         next_button='[data-automation-id="bottom-navigation-next-button"], [data-automation-id="pageFooterNextButton"]',
         submit='[data-automation-id="bottom-navigation-next-button"]:has-text("Submit"), '
                '[data-automation-id="pageFooterNextButton"]:has-text("Submit")',
         done_url=("/jobtasks/completed/application",)),
    Site("Recruitee", ("recruitee.com",), apply_path="/c/new", cv_input='input[name="candidate.cv"]',
         submit='[data-testid="submit-application-form-button"]', done_url=("/applied",),
         done_text=("danke für deine bewerbung", "thank you for applying")),
    Site("Teamtailor", ("teamtailor.com",), apply_path="/applications/new",
         cv_input="#candidate_resume_remote_url", submit="input[name=commit]", done_url=("/thanks",)),
    Site("Workable", ("apply.workable.com",), apply_path="/apply", submit="form > button[type='submit']",
         closed_url=("/oops",)),
    Site("Ashby", ("jobs.ashbyhq.com",), apply_path="/application", cv_input="#_systemfield_resume",
         submit="button:has-text('Submit Application')",
         done_text=("successfully submitted",)),
)


def for_url(url: str) -> Site | None:
    host = host_of(url)
    return next((s for s in SITES if any(on_domain(host, h) for h in s.hosts)), None)


def form_url(url: str) -> str:
    """The address of the application form itself: Lever's /apply, Ashby's /application, ..."""
    site = for_url(url)
    if not site or not site.apply_path:
        return url
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if (site.apply_path + "/") in (path + "/"):
        return url
    return urlunsplit(parts._replace(path=path + site.apply_path))


# Words on a page after a send went through (lower case), for sites without their own signal
DONE_TEXT = (
    "vielen dank für ihre bewerbung", "danke für deine bewerbung", "danke für ihre bewerbung",
    "vielen dank für deine bewerbung", "ihre bewerbung wurde", "deine bewerbung wurde",
    "bewerbung erfolgreich", "erfolgreich übermittelt", "erfolgreich versendet", "wir haben ihre bewerbung erhalten",
    "wir haben deine bewerbung erhalten", "thank you for your application", "thank you for applying",
    "thanks for applying", "application has been submitted", "application was submitted",
    "application submitted", "application received", "we have received your application",
    "successfully submitted", "your application has been sent",
)
