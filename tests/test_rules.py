from datetime import datetime, timedelta

from jobagent.filters import apply_filters, hours_per_week, needs_fluent_german
from jobagent.models import Job
from jobagent.scoring import score_job
from jobagent.textutil import detect_language, normalize, strip_html


def make(**kw) -> Job:
    base = dict(source="test", source_id="1", title="Werkstudent Data Analytics (m/w/d)", company="Acme GmbH",
                location="Heilbronn", description="Wir suchen dich für 15-20 Stunden pro Woche. Python und SQL.")
    base.update(kw)
    return Job(**base)


def test_hours_parsing():
    assert hours_per_week("bis zu 20 Stunden pro Woche") == 20
    assert hours_per_week("15-20 h/Woche, in den Semesterferien bis 40 Stunden") == 20
    assert hours_per_week("Working 16 hours per week") == 16
    assert hours_per_week("8 Stunden am Tag") is None
    assert hours_per_week("no hours here") is None
    assert hours_per_week("Teilzeit mit 25 Wochenstunden") == 25


def test_fluent_german():
    assert needs_fluent_german("Du sprichst fließend Deutsch und Englisch")
    assert needs_fluent_german("Sehr gute Deutschkenntnisse in Wort und Schrift")
    assert needs_fluent_german("Fluent German and English required")
    assert needs_fluent_german("Deutschkenntnisse auf C1-Niveau")
    assert not needs_fluent_german("Gute Englischkenntnisse, Deutsch von Vorteil")


def test_good_job_passes(rules, profile):
    res = apply_filters(make(), rules, profile)
    assert res.passed and res.is_local and res.hours == 20


def test_wrong_city_rejected_but_remote_ok(rules, profile):
    assert not apply_filters(make(location="Hamburg"), rules, profile).passed
    assert apply_filters(make(location="Hamburg", remote=True), rules, profile).passed
    assert apply_filters(make(location="Remote, Germany"), rules, profile).passed
    assert apply_filters(make(location="Berlin", description="100% remote, 20 Std."), rules, profile).passed


def test_too_many_hours_and_wrong_role(rules, profile):
    assert not apply_filters(make(description="30 Stunden pro Woche"), rules, profile).passed
    res = apply_filters(make(title="Senior Data Engineer"), rules, profile)
    assert not res.passed and any("working-student" in r for r in res.reasons)


def test_fluent_german_flag_vs_reject(rules, profile):
    job = make(description="20 Std. Fließende Deutschkenntnisse")
    res = apply_filters(job, rules, profile)
    assert res.passed and any("fluent German" in f for f in res.flags)
    res = apply_filters(job, {**rules, "fluent_german": "reject"}, profile)
    assert not res.passed


def test_score_is_deterministic_and_explained(rules, profile):
    job = make(title="Werkstudent Python Data Analysis", posted_at=datetime.now() - timedelta(days=1),
               description="Python, SQL, pandas, machine learning. Wirtschaftsinformatik. 20 Stunden.")
    fr = apply_filters(job, rules, profile)
    a, b = score_job(job, fr, profile), score_job(job, fr, profile)
    assert a.total == b.total and 60 <= a.total <= 100
    assert {"Skills", "Role type", "Location", "Hours", "Language"} <= {x["factor"] for x in a.breakdown}
    assert "python" in a.matched_skills


def test_avoid_and_german_penalty(rules, profile):
    good = make(description="Python SQL 20 Stunden")
    bad = make(description="Python SQL 20 Stunden. Vertrieb und Kaltakquise. Fließend Deutsch.")
    s_good = score_job(good, apply_filters(good, rules, profile), profile).total
    s_bad = score_job(bad, apply_filters(bad, rules, profile), profile).total
    assert s_bad < s_good - 20


def test_text_helpers():
    assert strip_html("&lt;p&gt;Hallo &amp;amp; <b>Welt</b>&lt;/p&gt;") == "Hallo & Welt"
    assert normalize("Werkstudent (m/w/d) – Acme GmbH") == normalize("werkstudent acme")
    assert detect_language("Wir suchen dich und deine Ideen für unser Team") == "de"
    assert detect_language("We are looking for you to join our team and the mission") == "en"


def test_dedupe_key_ignores_gender_tag_and_suffix():
    a = make(title="Werkstudent Data (m/w/d)", company="Acme GmbH", location="Heilbronn, Baden-Württemberg")
    b = make(title="Werkstudent Data (w/m/d)", company="ACME", location="Heilbronn")
    assert a.dedupe_key == b.dedupe_key


def test_onsite_cities(rules, profile):
    for city in ("Mannheim", "Stuttgart-Vaihingen", "Karlsruhe"):
        res = apply_filters(make(location=city), rules, profile)
        assert res.passed and res.is_onsite_city and not res.is_local
    assert not apply_filters(make(location="München"), rules, profile).passed
    local = make(location="Heilbronn")
    away = make(location="Mannheim")
    s_local = score_job(local, apply_filters(local, rules, profile), profile).total
    s_away = score_job(away, apply_filters(away, rules, profile), profile).total
    assert s_local - s_away == 5


def test_mailbox_username_forms():
    from jobagent import mailbox
    assert mailbox.candidates("ab12cde", "xmail.mwn.de") == ["ab12cde", "ads\\ab12cde"]
    assert mailbox.candidates("ab12cde@mytum.de", "xmail.mwn.de") == ["ab12cde@mytum.de", "ab12cde", "ads\\ab12cde"]
    assert mailbox.candidates("me@gmail.com", "imap.gmail.com") == ["me@gmail.com"]
    assert "TUM ID" in mailbox.hint("ab12cde@tum.de", "xmail.mwn.de")


def test_reason_kinds_group_locations():
    from jobagent.pipeline import _reason_kind
    assert _reason_kind("Location 'Berlin' is not in your accepted cities and not remote") == \
        _reason_kind("Location 'Munich' is not in your accepted cities and not remote")


def test_places_and_distances():
    from jobagent import geo
    assert geo.nearest("Neuenstadt am Kocher", ["Heilbronn"], 30)[0] == "Heilbronn"
    assert geo.nearest("Walldorf, BW (Hybrid)", ["Mannheim", "Stuttgart"], 25)[0] == "Mannheim"
    assert geo.nearest("Stuttgart-Vaihingen", ["Stuttgart"], 25)[1] == 0
    assert geo.nearest("Berlin, Germany (Hybrid)", ["Heilbronn", "Stuttgart"], 30) is None
    assert geo.places_in("1 connection") == [] and geo.places_in("Germany (Remote)") == []


def test_nearby_towns_and_internships_pass(rules, profile):
    from jobagent.filters import apply_filters
    from jobagent.models import Job
    rules = {**rules, "home_city": "Heilbronn", "home_radius_km": 30, "onsite_cities": ["stuttgart"],
             "onsite_radius_km": 25, "include_internships": True, "internship_keywords": ["praktikum", "intern"]}
    near = apply_filters(Job("x", "1", "Werkstudent IT (m/w/d)", location="Roigheim (On-site)"), rules, profile)
    assert near.passed and near.is_local and "Heilbronn" in near.distance
    fellbach = apply_filters(Job("x", "2", "Werkstudium Data", location="Fellbach"), rules, profile)
    assert fellbach.passed and fellbach.is_onsite_city
    intern = apply_filters(Job("x", "3", "Praktikum Simulation (w/m/d)", location="Neckarsulm"), rules, profile)
    assert intern.passed and intern.is_internship and any("Internship" in f for f in intern.flags)
    off = apply_filters(Job("x", "4", "Praktikum Simulation", location="Neckarsulm"),
                        {**rules, "include_internships": False}, profile)
    assert not off.passed


def _refs():
    from jobagent import referral
    return referral.load({"referral_companies": {"boost": 10, "companies": [
        {"name": "SAP", "match": ["sap"], "exclude": ["fioneer"]},
        {"name": "osapiens", "referrer": "Jane Doe"},
    ]}})


def test_referral_company_matching():
    refs = _refs()
    assert refs.match("SAP IT Business Systeme").name == "SAP"
    assert refs.match("SAP SE").name == "SAP"
    assert refs.match("osapiens Services GmbH").name == "osapiens"
    assert refs.match("SAP Fioneer GmbH") is None and refs.match("Sapient") is None and refs.match("") is None
    from jobagent import referral
    assert referral.load({"referral_companies": ["SAP"]}).match("SAP SE").name == "SAP"
    assert referral.load({}).match("SAP SE") is None


def test_referral_hybrid_jobs_pass_anywhere_in_germany(rules, profile):
    from jobagent.filters import apply_filters
    refs = _refs()
    hybrid = Job("x", "1", "Working Student Cloud (f/m/d)", company="SAP IT Business Systeme",
                 location="Berlin, BE, Germany", description="Workplace: Hybrid\nUp to 20 hours per week")
    res = apply_filters(hybrid, rules, profile, refs)
    assert res.passed and res.is_hybrid and res.referral == "SAP"
    assert any(f.startswith("Referral possible at SAP") for f in res.flags)
    assert any("office days" in f for f in res.flags)
    # Without the referral list the same job is rejected as before
    assert not apply_filters(hybrid, rules, profile).passed
    # Onsite-only far away still fails, and so does a hybrid job outside Germany
    onsite = Job("x", "2", "Werkstudent IT", company="osapiens", location="Berlin",
                 description="Workplace: Onsite\n20 Stunden")
    assert not apply_filters(onsite, rules, profile, refs).passed
    madrid = Job("x", "3", "Working Student Sales", company="osapiens", location="Madrid",
                 description="Workplace: Hybrid")
    assert not apply_filters(madrid, rules, profile, refs).passed
    # LinkedIn-style "(Hybrid)" in the location counts too; other companies do not get this rule
    li = Job("x", "4", "Working Student Marketing", company="SAP", location="Munich, Bavaria, Germany (Hybrid)")
    assert apply_filters(li, rules, profile, refs).passed
    other = Job("x", "5", "Working Student Marketing", company="Acme", location="Munich, Bavaria, Germany (Hybrid)")
    assert not apply_filters(other, rules, profile, refs).passed
    # The setting can be switched off
    refs.anywhere_in_germany = False
    assert not apply_filters(hybrid, rules, profile, refs).passed


def test_referral_boost_in_score(rules, profile):
    from jobagent.filters import apply_filters
    refs = _refs()
    job = make(company="SAP SE")
    plain = score_job(job, apply_filters(job, rules, profile), profile)
    boosted = score_job(job, apply_filters(job, rules, profile, refs), profile)
    assert boosted.total == min(100, plain.total + 10)
    assert any(b["factor"] == "Referral" and b["points"] == 10 for b in boosted.breakdown)


def test_referral_letter_note_never_mentions_partnership_or_invents_a_contact():
    from jobagent import referral
    refs = _refs()
    sap = referral.letter_note(refs.match("SAP SE"))
    assert "Do not mention any partnership" in sap and "Do not claim a referral" in sap
    osa = referral.letter_note(refs.match("osapiens"))
    assert "Jane Doe referred" in osa and "Do not mention any partnership" in osa
    assert "Do not mention any partnership" in referral.letter_note(None)


def test_keys_found_under_other_names_and_places(monkeypatch, tmp_path):
    from jobagent import config, vault
    for n in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "ADZUNA_KEY", "JOOBLE_API_KEY", "JOOBLE_KEY"):
        monkeypatch.delenv(n, raising=False)
    env = tmp_path / ".env"
    env.write_text("\ufeffexport ADZUNA_APP_ID=\"ab12cd34\"\nADZUNA_KEY=0123456789abcdef  # from the dashboard\n"
                   "sk-ant-oat01-something\n", encoding="utf-8")
    monkeypatch.setattr(config, "DOTENV_KEYS", set())
    config.load_dotenv(env)
    try:
        assert vault.find("ADZUNA_APP_ID") == ("ab12cd34", ".env")
        # a secret typed into .env is never used: it belongs in the credential store
        assert vault.find("ADZUNA_APP_KEY") == ("", "") and "ADZUNA_KEY" in vault.IGNORED_IN_DOTENV
        assert config.DOTENV_IGNORED == [(3, "sk-ant-oat01-something")]
        assert vault.find("JOOBLE_API_KEY") == ("", "")
        vault.put("JOOBLE_KEY", "k")
        assert vault.find("JOOBLE_API_KEY") == ("k", "credential store (as JOOBLE_KEY)")
        vault.put("ADZUNA", "ffffffffffffffffffffffffffffffff")   # an old `jobagent login adzuna`
        monkeypatch.delenv("ADZUNA_KEY")
        assert vault.find("ADZUNA_APP_KEY")[1] == "credential store (as ADZUNA)"
        monkeypatch.setenv("JOOBLE_API_KEY", "from-ci")     # a real environment variable still counts (CI)
        assert vault.find("JOOBLE_API_KEY") == ("from-ci", "environment variable")
    finally:
        for n in ("ADZUNA_APP_ID", "ADZUNA_KEY"):
            monkeypatch.delenv(n, raising=False)


def test_key_errors_never_show_the_url():
    import httpx
    from jobagent.sources.boards import _safe_error
    req = httpx.Request("POST", "https://jooble.org/api/SECRETKEY")
    exc = httpx.HTTPStatusError("Client error for url 'https://jooble.org/api/SECRETKEY'", request=req,
                                response=httpx.Response(403, request=req))
    assert _safe_error(exc) == "HTTP 403"
