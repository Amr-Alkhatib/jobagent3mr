"""Sources against recorded-shape payloads via httpx.MockTransport (no network)."""
import json

import httpx

from jobagent.sources import arbeitsagentur, boards, careers, email_alerts, find_apply_email, parse_date

AA_SEARCH = {"stellenangebote": [
    {"refnr": "10001-1002716922-S", "titel": "Werkstudent IT (m/w/d)", "arbeitgeber": "Kaufland",
     "arbeitsort": {"ort": "Neckarsulm", "region": "Baden-Württemberg"},
     "aktuelleVeroeffentlichungsdatum": "2026-12-10"},
    {"refnr": "10001-999-S", "titel": "Lagerhelfer", "arbeitgeber": "X", "arbeitsort": {"ort": "Heilbronn"}},
]}
AA_DETAIL = {"stellenangebotsBeschreibung": "Bis zu 20 Stunden pro Woche. Bewerbung an bewerbung@kaufland.de."}


def mock(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_arbeitsagentur_search_and_details(monkeypatch):
    monkeypatch.setattr(arbeitsagentur.time, "sleep", lambda s: None)
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        assert req.headers["X-API-Key"] == "jobboerse-jobsuche"
        if "/jobdetails/" in req.url.path:
            assert req.url.path.endswith("MTAwMDEtMTAwMjcxNjkyMi1T")
            return httpx.Response(200, json=AA_DETAIL)
        return httpx.Response(200, json=AA_SEARCH)

    jobs = arbeitsagentur.collect({"max_detail_requests": 5}, {"queries": ["Werkstudent"]}, ["werkstudent"], mock(handler))
    by_id = {j.source_id: j for j in jobs}
    assert by_id["10001-1002716922-S"].apply_email == "bewerbung@kaufland.de"
    assert "20 Stunden" in by_id["10001-1002716922-S"].description
    assert by_id["10001-999-S"].description == ""  # no detail call for irrelevant titles
    assert sum("/jobdetails/" in r.url.path for r in seen) == 1


def test_arbeitnow(monkeypatch):
    monkeypatch.setattr(boards.time, "sleep", lambda s: None)
    page = {"data": [{"slug": "ws-python-berlin", "company_name": "Foo", "title": "Working Student Python",
                      "description": "<p>Remote, 20 hours</p>", "remote": True, "url": "https://www.arbeitnow.com/jobs/x",
                      "tags": [], "job_types": ["working student"], "location": "Berlin", "created_at": 1765500000}]}

    def handler(req):
        return httpx.Response(200, json=page if req.url.params["page"] == "1" else {"data": []})

    jobs = boards.arbeitnow({"pages": 3}, mock(handler))
    assert len(jobs) == 1 and jobs[0].remote and "20 hours" in jobs[0].description


def test_adzuna_and_jooble_skip_without_keys(monkeypatch):
    for k in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "JOOBLE_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    assert boards.adzuna({"queries": ["x"]}) == []
    assert boards.jooble({"queries": ["x"]}) == []


def test_adzuna_with_keys(monkeypatch):
    monkeypatch.setattr(boards.time, "sleep", lambda s: None)
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    payload = {"results": [{"id": "42", "title": "<strong>Werkstudent</strong> SQL", "description": "Teaser",
                            "company": {"display_name": "Bar"}, "location": {"display_name": "Heilbronn"},
                            "redirect_url": "https://adzuna.de/x", "created": "2026-12-11T10:00:00Z"}]}
    jobs = boards.adzuna({"queries": ["Werkstudent"]}, mock(lambda r: httpx.Response(200, json=payload)))
    assert jobs[0].title == "Werkstudent SQL" and jobs[0].partial


def test_jooble_stops_after_a_rate_limit_with_one_warning(monkeypatch, caplog):
    waits = []
    monkeypatch.setattr(boards.time, "sleep", waits.append)
    monkeypatch.setenv("JOOBLE_API_KEY", "secret-key")
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(429, headers={"Retry-After": "2"})

    search = {"queries": ["Werkstudent", "Working Student", "Tutor"], "locations": ["Heilbronn", "Stuttgart"]}
    with caplog.at_level("WARNING", logger="jobagent.sources.boards"):
        assert boards.jooble(search, mock(handler)) == []
    assert len(calls) == 2                      # the first search, and one retry after the wait it asked for
    assert waits == [2.0]
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "HTTP 429" in warnings[0] and "other 6 of 6" in warnings[0]
    assert "secret-key" not in caplog.text


def test_a_short_rate_limit_is_waited_out(monkeypatch):
    monkeypatch.setattr(boards.time, "sleep", lambda s: None)
    monkeypatch.setenv("JOOBLE_API_KEY", "k")
    answers = iter([httpx.Response(429), httpx.Response(200, json={"jobs": [
        {"id": 1, "title": "Werkstudent", "company": "Acme", "location": "Heilbronn", "link": "https://x/1"}]})])
    jobs = boards.jooble({"queries": ["Werkstudent"], "locations": ["Heilbronn"]}, mock(lambda r: next(answers)))
    assert [j.title for j in jobs] == ["Werkstudent"]


def test_adzuna_also_stops_after_a_rate_limit(monkeypatch):
    monkeypatch.setattr(boards.time, "sleep", lambda s: None)
    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    calls = []
    boards.adzuna({"queries": ["a", "b"]}, mock(lambda r: calls.append(r) or httpx.Response(429)))
    assert len(calls) == 2


def test_greenhouse_lever_personio():
    gh = {"jobs": [{"id": 7, "title": "Working Student Data", "location": {"name": "Remote - Germany"},
                    "absolute_url": "https://boards.greenhouse.io/acme/jobs/7", "updated_at": "2026-12-01T00:00:00-05:00",
                    "content": "&lt;p&gt;20 hours/week&lt;/p&gt;"}]}
    lv = [{"id": "abc", "text": "Werkstudent Marketing", "categories": {"location": "Heilbronn", "commitment": "Part-time"},
           "hostedUrl": "https://jobs.lever.co/acme/abc", "descriptionPlain": "Bis 20 Std.", "createdAt": 1765400000000,
           "lists": [{"text": "Aufgaben", "content": "<li>Python</li>"}]}]
    xml = b"""<?xml version="1.0" encoding="UTF-8"?><workzag-jobs><position><id>99</id><name>Tutor Mathematik</name>
      <office>Heilbronn</office><employmentType>permanent</employmentType><schedule>part-time</schedule>
      <createdAt>2026-12-05T09:00:00+00:00</createdAt><jobDescriptions><jobDescription><name>Aufgaben</name>
      <value>&lt;p&gt;Nachhilfe, 10 Stunden&lt;/p&gt;</value></jobDescription></jobDescriptions></position></workzag-jobs>"""

    def handler(req):
        host = req.url.host
        if "greenhouse" in host:
            return httpx.Response(200, json=gh)
        if "lever" in host:
            return httpx.Response(200, json=lv)
        return httpx.Response(200, content=xml)

    http = mock(handler)
    g = careers.greenhouse(["acme"], http)[0]
    assert g.remote and g.description == "20 hours/week"
    l = careers.lever(["acme"], http)[0]
    assert "Python" in l.description and l.posted_at.year == 2025
    p = careers.personio(["acme"], http)[0]
    assert p.title == "Tutor Mathematik" and "10 Stunden" in p.description
    assert p.url == "https://acme.jobs.personio.de/job/99"


def test_broken_source_returns_empty():
    http = mock(lambda r: httpx.Response(500))
    assert careers.greenhouse(["x"], http) == []
    assert boards.arbeitnow({"pages": 1}, http) == []


LINKEDIN_ALERT = """
<table><tr><td><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc&refId=x">
<img src="logo.png"></a></td><td>
<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc">Werkstudent Softwareentwicklung (m/w/d)</a>
<p>Bechtle AG · Neckarsulm</p><p>Actively recruiting</p></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/view/4099999999/">Working Student AI</a>
<p>Aleph Alpha</p><p>Heilbronn (Hybrid)</p></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/search?keywords=x">See all jobs</a></td></tr></table>
"""

INDEED_ALERT = """<a href="https://de.indeed.com/rc/clk/dl?jk=1a2b3c4d5e&from=ja&tk=x">Tutor (m/w/d) Mathematik</a>
<div>Lernwerk GmbH</div><div>Heilbronn</div>"""

STEPSTONE_ALERT = """<a href="https://click.stepstone.de/r?url=https%3A%2F%2Fwww.stepstone.de%2Fstellenangebote--Werkstudent-IT-Heilbronn-Lidl--1234567-inline.html%3Fcid%3Dx">
Werkstudent IT</a><span>Lidl</span><span>Heilbronn</span>"""


def test_parse_job_alert_emails():
    li = email_alerts.parse_alert_html("linkedin", LINKEDIN_ALERT)
    assert [j.source_id for j in li] == ["4012345678", "4099999999"]
    assert li[0].title.startswith("Werkstudent Softwareentwicklung")
    assert li[0].company == "Bechtle AG" and li[0].location == "Neckarsulm"
    assert li[0].url == "https://www.linkedin.com/jobs/view/4012345678/"
    assert li[1].location == "Heilbronn (Hybrid)"

    ind = email_alerts.parse_alert_html("indeed", INDEED_ALERT)
    assert ind[0].url == "https://de.indeed.com/viewjob?jk=1a2b3c4d5e" and ind[0].company == "Lernwerk GmbH"

    ss = email_alerts.parse_alert_html("stepstone", STEPSTONE_ALERT)
    assert ss[0].source_id == "1234567" and ss[0].company == "Lidl"
    assert ss[0].url.endswith("--1234567-inline.html")


def test_helpers():
    assert find_apply_email("Fragen an info@x.de, Bewerbung an jobs@acme.de.") == "jobs@acme.de"
    assert parse_date(1765400000000).year == 2025
    assert parse_date("2026-12-01T10:00:00Z").day == 1
    assert parse_date("garbage") is None


def test_arbeitsagentur_falls_back_to_v6_when_v4_is_gone(monkeypatch):
    monkeypatch.setattr(arbeitsagentur.time, "sleep", lambda s: None)
    paths = []

    def handler(req: httpx.Request):
        paths.append(req.url.path)
        if req.url.path.endswith("/pc/v4/jobs"):
            return httpx.Response(403, text="No match found for request")
        if "/jobdetails/" in req.url.path:
            return httpx.Response(200, json=AA_DETAIL)
        return httpx.Response(200, json=AA_SEARCH)

    search = {"queries": ["Werkstudent", "Tutor"], "locations": ["Heilbronn", "Stuttgart"]}
    jobs = arbeitsagentur.collect({"search_path": "/pc/v4/jobs"}, search, ["werkstudent"], mock(handler))
    assert {j.source_id for j in jobs} == {"10001-1002716922-S", "10001-999-S"}
    assert sum(p.endswith("/pc/v4/jobs") for p in paths) == 1  # the dead path is tried once only
    assert any(p.endswith("/pc/v6/jobs") for p in paths)


def test_arbeitsagentur_stops_early_when_everything_is_refused(monkeypatch):
    sleeps = []
    monkeypatch.setattr(arbeitsagentur.time, "sleep", lambda s: sleeps.append(s))
    calls = []

    def handler(req: httpx.Request):
        calls.append(req)
        return httpx.Response(403, text="No match found for request")

    search = {"queries": ["a", "b", "c", "d"], "locations": ["Heilbronn", "Mannheim", "Stuttgart"]}
    assert arbeitsagentur.collect({}, search, ["werkstudent"], mock(handler)) == []
    assert len(calls) == len(arbeitsagentur.SEARCH_PATHS)  # one try per known path, then stop
    assert sleeps == []


AA_V6 = {"maxErgebnisse": 2, "ergebnisliste": [
    {"referenznummer": "10000-1200000001-S", "stellenangebotsTitel": "Werkstudent Softwareentwicklung (m/w/d)",
     "firma": "Bosch", "stellenlokationen": [{"adresse": {"ort": "Abstatt", "region": "BADEN_WUERTTEMBERG"}}],
     "datumErsteVeroeffentlichung": "2026-12-11", "homeofficeprozent": 20},
    {"referenznummer": "10000-1200000002-S", "stellenangebotsTitel": "Werkstudent Data (remote)",
     "firma": "Y", "stellenlokationen": [{"adresse": {"ort": "Berlin"}}], "homeofficeprozent": 100,
     "externeURL": "https://example.com/job/2"},
]}


def test_arbeitsagentur_v6_shape(monkeypatch):
    monkeypatch.setattr(arbeitsagentur.time, "sleep", lambda s: None)
    params = []

    def handler(req: httpx.Request):
        if "/jobdetails/" in req.url.path:
            return httpx.Response(200, json={"stellenangebotsBeschreibung": "15 Stunden pro Woche"})
        params.append(dict(req.url.params))
        return httpx.Response(200, json=AA_V6)

    jobs = arbeitsagentur.collect({"max_detail_requests": 1}, {"queries": ["Werkstudent"], "locations": ["Heilbronn"]},
                                  ["werkstudent"], mock(handler))
    by_id = {j.source_id: j for j in jobs}
    a = by_id["10000-1200000001-S"]
    assert (a.title, a.company, a.location, a.remote) == ("Werkstudent Softwareentwicklung (m/w/d)", "Bosch", "Abstatt", False)
    assert by_id["10000-1200000002-S"].remote and by_id["10000-1200000002-S"].url == "https://example.com/job/2"
    assert {p["angebotsart"] for p in params} == {"1", "34"}
    assert any("homeoffice" in p for p in params) and not any("arbeitszeit" in p for p in params)


SR_LIST = {"offset": 0, "limit": 100, "totalFound": 2, "content": [
    {"id": "744000000000001", "name": "Werkstudent Softwaretest (w/m/div.)", "company": {"name": "Bosch Group"},
     "releasedDate": "2026-12-11T14:15:22.185Z", "location": {"city": "Abstatt", "fullLocation": "Abstatt, BW, Germany",
     "remote": False}, "typeOfEmployment": {"label": "Part-time"},
     "customField": [{"fieldLabel": "Position type", "valueLabel": "Working student"}],
     "ref": "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings/744000000000001"},
    {"id": "744000000000002", "name": "Werkstudent HR", "company": {"name": "Bosch Group"},
     "location": {"city": "Hamburg", "fullLocation": "Hamburg, HH, Germany", "remote": False},
     "ref": "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings/744000000000002"},
]}


def test_smartrecruiters_fetches_details_only_for_kept_jobs():
    detail_calls = []

    def handler(req: httpx.Request):
        if req.url.path.endswith("/postings"):
            return httpx.Response(200, json=SR_LIST)
        detail_calls.append(req.url.path)
        return httpx.Response(200, json={"jobAd": {"sections": {"jobDescription": {"text": "<p>Max. 20 Stunden</p>"}}}})

    jobs = careers.smartrecruiters({"companies": ["BoschGroup"], "queries": ["werkstudent"]}, mock(handler),
                                   keep=lambda j: "Abstatt" in j.location)
    by_id = {j.source_id: j for j in jobs}
    assert "20 Stunden" in by_id["744000000000001"].description
    assert "Working student" in by_id["744000000000001"].description
    assert by_id["744000000000001"].url == "https://jobs.smartrecruiters.com/BoschGroup/744000000000001"
    assert len(detail_calls) == 1 and by_id["744000000000002"].partial


def test_linkedin_alert_company_city_line_and_insight_lines():
    html = """
    <a href="https://www.linkedin.com/comm/jobs/view/111/?trk=x">Working Student, Customer Success</a>
    <p>SAP · Walldorf (Remote)</p><p>12 connections</p>
    <a href="https://www.linkedin.com/comm/jobs/view/222/">Werkstudent IT (m/w/d)</a>
    <p>Rheinmetall</p><p>1 company alum</p><p>Neuenstadt am Kocher</p>
    <a href="https://www.linkedin.com/comm/jobs/view/333/">Staff Engineer</a>
    <p>Ashby · Berlin (Remote)</p><p>€154K-€250K / year</p>
    """
    jobs = {j.source_id: j for j in email_alerts.parse_alert_html("linkedin", html)}
    assert (jobs["111"].company, jobs["111"].location, jobs["111"].remote) == ("SAP", "Walldorf (Remote)", True)
    assert (jobs["222"].company, jobs["222"].location) == ("Rheinmetall", "Neuenstadt am Kocher")
    assert jobs["333"].location == "Berlin (Remote)"


PINPOINT = {"data": [
    {"id": "1", "title": "Working Student Software Engineering (m/f/x)", "workplace_type": "hybrid",
     "workplace_type_text": "Hybrid", "employment_type_text": "Working Student",
     "description": "<div>Up to 20 hours per week.</div>", "key_responsibilities_header": "Your Tasks",
     "key_responsibilities": "<ul><li>Build <strong>Java</strong> services</li></ul>",
     "url": "https://careers.osapiens.com/en/postings/abc", "path": "/en/postings/abc",
     "location": {"city": "Berlin", "name": "Berlin", "province": "Berlin"}},
    {"id": "2", "title": "Senior Linux Administrator (m/f/x)", "workplace_type": "onsite",
     "description": "", "path": "/en/postings/def", "location": {"city": "Mannheim", "name": "Mannheim"}},
]}


def test_pinpoint_postings_json():
    seen = []

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        return httpx.Response(200, json=PINPOINT)

    jobs = careers.pinpoint(["careers.osapiens.com"], mock(handler))
    assert seen == ["https://careers.osapiens.com/postings.json"]
    first, second = jobs
    assert (first.company, first.location, first.source) == ("osapiens", "Berlin, Berlin", "pinpoint")
    assert first.description.startswith("Workplace: Hybrid") and "Build Java services" in first.description
    assert not first.remote and first.url.endswith("/postings/abc")
    assert "Workplace: Onsite" in second.description
    assert second.url == "https://careers.osapiens.com/en/postings/def"
    assert careers._pinpoint_board({"host": "https://jobs.example.com/x", "company": "Ex"}) == ("jobs.example.com", "Ex")


def test_smartrecruiters_marks_hybrid_jobs():
    data = {"totalFound": 1, "content": [
        {"id": "9", "name": "Working Student Cloud", "company": {"name": "SAP IT Business Systeme"},
         "location": {"city": "Berlin", "fullLocation": "Berlin, BE, Germany", "remote": False, "hybrid": True}}]}
    jobs = careers.smartrecruiters({"companies": ["SAPITBusinessSysteme"], "queries": ["werkstudent"]},
                                   mock(lambda req: httpx.Response(200, json=data)), keep=lambda j: False)
    assert jobs[0].description.startswith("Workplace: Hybrid")
    assert jobs[0].url == "https://jobs.smartrecruiters.com/SAPITBusinessSysteme/9"
