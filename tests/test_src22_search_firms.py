"""SRC-22: executive search firm open-role pages.

The employer is the firm's client, read from the posting; Company reads
"<client> (via <firm>)". An unnamed or only described client is
"Confidential (via <firm>)" and company-based scoring is off for it. Postings go
through the same gate and dedup as every source, and a role another source
already has stays one row with the firm noted. One firm failing or hanging
never holds up another. No firms listed: the source does nothing.

Pages here are trimmed copies of the real markup (3 Dec 2026). No network.
"""

import asyncio
import importlib
import json
import os
import sys
import time
import types
from datetime import datetime
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

for var in ("GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "ANTHROPIC_API_KEY", "GOOGLE_SHEET_ID",
            "GOOGLE_SERVICE_ACCOUNT_JSON", "ADZUNA_APP_ID", "ADZUNA_API_KEY", "RAPIDAPI_KEY"):
    os.environ.setdefault(var, "test")

for name in ("gspread", "google", "google.oauth2", "google.oauth2.service_account",
             "googleapiclient", "googleapiclient.discovery"):
    try:
        importlib.import_module(name)
    except ImportError:
        module = types.ModuleType(name)
        module.Credentials = object
        module.build = lambda *a, **k: None
        module.service_account = module
        sys.modules[name] = module

import config  # noqa: E402
import main  # noqa: E402
import pending  # noqa: E402
import scorer  # noqa: E402
import sheets  # noqa: E402
import state  # noqa: E402
from sources import search_firms as sf  # noqa: E402
from sources import startups  # noqa: E402

PERRETT_PAGE = """
<div class="vacancy-card flex-grow-1">
  <div class="d-none d-lg-flex"><span class="title text-bold">Chief Operating Officer</span>
    <span class="subtitle">ClimateWorks Foundation</span>
    <span class="subtitle text-black-50">Global Flexible</span></div>
  <a class="d-flex d-lg-none" href="/VacancyDetail/ee56b899-9ebe-d260-f2d0-3a24e958225a">
    <span class="title text-bold">Chief Operating Officer</span>
    <span class="subtitle">ClimateWorks Foundation</span>
    <span class="subtitle text-black-50">Global Flexible</span></a>
  <a href="/VacancyDetail/ee56b899-9ebe-d260-f2d0-3a24e958225a">Full Description</a>
</div>
<div class="vacancy-card">
  <a href="/VacancyDetail/0c341218-db6c-85e0-1519-3a1bfd1aa001">
    <span class="title">Vice President, Information Technology</span>
    <span class="subtitle">University of Example</span>
    <span class="subtitle text-black-50">Boston, MA</span></a>
</div>
"""
PERRETT = {"name": "Perrett Laver", "url": "https://plusportal.perrettlaver.com/Search",
           "card": "div.vacancy-card", "link": "a[href*='/VacancyDetail/']", "title": "span.title",
           "client": "span.subtitle:not(.text-black-50)", "location": "span.subtitle.text-black-50"}

ARIS_PAGE = """
<div class="job-board__table-row"><div class="opener">
  <a href="https://charlesaris.com/job-board/6253/"><strong class="job">Vice President, Information Technology</strong></a></div>
  <p class="company">Private Equity-Backed GovTech Company</p><p class="location">Remote</p></div>
"""
ARIS = {"name": "Charles Aris", "url": "https://charlesaris.com/job-board/", "card": "div.job-board__table-row",
        "title": "strong.job", "client": "p.company", "location": "p.location", "unnamed_client": True}

ODGERS_PAGE = """
<div><h3>CURRENT OPPORTUNITIES</h3>
<h3>Chief Information Officer - Metropolitan Washington Airports Authority</h3>
<p>The Authority is seeking ...</p>
<p>Find out more <a href="/media/abc/mwaa-cio-brief.pdf">here</a></p>
<h3>Director of Development - The McCain Institute</h3>
<p>Find out more <a href="/media/def/mccain.pdf">here</a></p></div>
"""
ODGERS = {"name": "Odgers", "url": "https://www.odgers.com/en-us/opportunities/", "card": "p:has(> a[href$='.pdf'])",
          "title": "prev:h3", "split": {"from": "title", "sep": " - ", "to": ["title", "client"], "last": True}}

EXEC_PAGE = """
<ul class="jobs">
 <li><a href="/nonprofit-jobs/vp-it-easterseals-nh/">Vice President, Information Technology</a>
   <div class="m">Easterseals New Hampshire · Manchester, NH <span class="s">$180,000 - $210,000</span></div></li>
</ul>
"""
EXEC = {"name": "ExecSearches", "kind": "board", "url": "https://execsearches.com/nonprofit-jobs/technology/",
        "card": "ul.jobs li", "client": "div.m", "comp": "span.s",
        "split": {"from": "client", "sep": " · ", "to": ["client", "location"]}}


# ------------------------------------------------------------------- parsing

def test_a_card_gives_title_client_location_and_one_posting_per_link():
    cards = sf.parse_cards(PERRETT_PAGE, PERRETT["url"], PERRETT)
    assert [(p.title, p.client, p.location) for p in cards] == [
        ("Chief Operating Officer", "ClimateWorks Foundation", "Global Flexible"),
        ("Vice President, Information Technology", "University of Example", "Boston, MA")]
    assert cards[0].url == "https://plusportal.perrettlaver.com/VacancyDetail/ee56b899-9ebe-d260-f2d0-3a24e958225a"


def test_the_climateworks_coo_reads_as_the_client_via_the_firm():
    p = sf.parse_cards(PERRETT_PAGE, PERRETT["url"], PERRETT)[0]
    sf.settle_employer(p, PERRETT)
    job = sf.to_job(p, set())
    assert job["company"] == "ClimateWorks Foundation (via Perrett Laver)"
    assert job["posted_company"] == "ClimateWorks Foundation"
    assert job["via_firm"] == "Perrett Laver" and not job["employer_confidential"]
    assert state.employer_name(job["company"]) == "ClimateWorks Foundation"


def test_a_described_client_is_confidential_and_keeps_the_description():
    p = sf.parse_cards(ARIS_PAGE, ARIS["url"], ARIS)[0]
    sf.settle_employer(p, ARIS)
    job = sf.to_job(p, set())
    assert job["company"] == "Confidential (via Charles Aris)"
    assert job["employer_confidential"] and job["hiring_company"] == ""
    assert job["description"].startswith(
        "Client as described by Charles Aris: Private Equity-Backed GovTech Company.")


@pytest.mark.parametrize("client, described", [
    ("Private Equity-Backed GovTech Company", True), ("A leading national nonprofit", True),
    ("Confidential", True), ("", True), ("PE-backed SaaS platform", True),
    ("ClimateWorks Foundation", False), ("The University of Utah", False), ("10,000 Degrees", False),
    ("A Chance In Life", False), ("An Achievable Dream", False)])
def test_described_or_named(client, described):
    assert sf.is_described(client) is described


def test_a_heading_above_a_pdf_link_splits_into_title_and_client():
    cards = sf.parse_cards(ODGERS_PAGE, ODGERS["url"], ODGERS)
    assert [(p.title, p.client) for p in cards] == [
        ("Chief Information Officer", "Metropolitan Washington Airports Authority"),
        ("Director of Development", "The McCain Institute")]
    assert cards[0].url == "https://www.odgers.com/media/abc/mwaa-cio-brief.pdf"


def test_a_job_board_names_the_employer_with_no_via_and_reads_pay_apart():
    p = sf.parse_cards(EXEC_PAGE, EXEC["url"], EXEC)[0]
    sf.settle_employer(p, EXEC)
    job = sf.to_job(p, set())
    assert (job["company"], job["location"], job["comp"]) == (
        "Easterseals New Hampshire", "Manchester, NH", "$180,000 - $210,000")
    assert "via_firm" not in job and "posted_company" not in job


def test_a_named_client_on_the_dream_list_is_a_dream_company():
    p = sf.parse_cards(PERRETT_PAGE, PERRETT["url"], PERRETT)[0]
    assert sf.to_job(p, {"climateworks foundation"})["is_dream_company"]


def test_bad_firm_entries_are_skipped_with_a_reason(capsys):
    firms = sf.load_firms([PERRETT, {"name": "X"}, {**PERRETT, "colour": "red"},
                           {**ODGERS, "split": {"from": "title", "sep": "-", "to": ["title"]}}])
    assert firms == [PERRETT]
    out = capsys.readouterr().out
    assert "no url" in out and "unknown keys ['colour']" in out and "split needs" in out


def test_no_firms_listed_does_nothing_quietly(capsys, monkeypatch):
    monkeypatch.setattr(sf.extras, "get", lambda name, default: default)
    assert list(sf.fetch_all()) == []
    out = capsys.readouterr().out
    assert out.strip() == "[SearchFirms] no firms listed; nothing to fetch"
    assert "error" not in out.lower() and "warning" not in out.lower()


# ------------------------------------------------------------------ fetching

def _detail(text):
    return f"<html><body><nav>menu</nav><main>{text * 60}</main></body></html>"


def _run(firms, handler, seen=(), monkeypatch=None, **kw):
    monkeypatch.setattr(config, "SEARCH_FIRM_PAGE_DELAY", 0.0)
    return asyncio.run(sf.read_all(firms, set(seen), transport=httpx.MockTransport(handler), **kw))


def test_only_gated_unseen_postings_have_their_detail_page_read(monkeypatch):
    asked = []

    def handler(request):
        asked.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/Search":
            return httpx.Response(200, text=PERRETT_PAGE, headers={"content-type": "text/html"})
        return httpx.Response(200, text=_detail("Leads IT. "), headers={"content-type": "text/html"})

    (r,) = _run([PERRETT], handler, monkeypatch=monkeypatch)
    assert [p.passed_gate for p in r.postings] == [False, True]    # the COO fails the title gate
    assert [u for u in asked if "VacancyDetail" in u] == [r.postings[1].url]
    assert r.postings[1].read == "html" and "Leads IT." in r.postings[1].description

    asked.clear()
    (r,) = _run([PERRETT], handler, seen={state.job_hash(r.postings[1].url)}, monkeypatch=monkeypatch)
    assert r.postings[1].read == "seen" and not [u for u in asked if "VacancyDetail" in u]


def test_pages_are_read_until_one_adds_nothing(monkeypatch):
    firm = {**PERRETT, "url": "https://plusportal.perrettlaver.com/Search", "pages": {"param": "page", "max": 10}}
    pages = {None: PERRETT_PAGE, "2": PERRETT_PAGE.replace("ee56b899", "aaaaaaaa"), "3": PERRETT_PAGE}
    asked = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/Search":
            asked.append(request.url.params.get("page"))
            return httpx.Response(200, text=pages[request.url.params.get("page")])
        return httpx.Response(200, text=_detail("x "))

    (r,) = _run([firm], handler, monkeypatch=monkeypatch, details=False)
    assert asked == [None, "2", "3"]        # page 3 repeats page 1: stop
    assert len(r.postings) == 3


def test_robots_txt_is_respected(monkeypatch):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /Search\n")
        raise AssertionError(f"fetched {request.url}")

    (r,) = _run([PERRETT], handler, monkeypatch=monkeypatch)
    assert r.note == "robots_disallow" and r.postings == []


def test_one_firm_failing_or_hanging_holds_up_no_other(monkeypatch):
    monkeypatch.setattr(config, "SEARCH_FIRM_TIME_LIMIT_SECS", 1)
    monkeypatch.setattr(config, "SEARCH_FIRM_TIMEOUT", 0.5)
    broken = {**ARIS, "name": "Broken", "url": "https://broken.example/jobs"}
    slow = {**ARIS, "name": "Slow", "url": "https://slow.example/jobs"}

    async def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.host == "broken.example":
            return httpx.Response(503)
        if request.url.host == "slow.example":
            await asyncio.sleep(30)
        if request.url.host == "charlesaris.com" and request.url.path == "/job-board/":
            return httpx.Response(200, text=ARIS_PAGE)
        return httpx.Response(200, text=_detail("Owns technology. "))

    started = time.monotonic()
    results = {r.name: r for r in _run([broken, slow, ARIS], handler, monkeypatch=monkeypatch)}
    assert time.monotonic() - started < 10
    assert results["Broken"].note == "http_503"
    assert results["Slow"].postings == [] and results["Slow"].note.startswith(("time_limit", "fetch_error"))
    assert len(results["Charles Aris"].gated) == 1


def test_a_pdf_brief_is_read_by_one_model_call(monkeypatch):
    calls = []

    def fake_read_pdf(data, firm, url):
        calls.append(url)
        return {"title": "Chief Information Officer", "client": "Metropolitan Washington Airports Authority",
                "location": "Washington, DC", "description": "Leads IT for both airports. " * 20}

    monkeypatch.setattr(sf, "read_pdf", fake_read_pdf)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.endswith(".pdf"):
            return httpx.Response(200, content=b"%PDF-1.4", headers={"content-type": "application/pdf"})
        return httpx.Response(200, text=ODGERS_PAGE)

    (r,) = _run([ODGERS], handler, monkeypatch=monkeypatch)
    cio = r.gated[0]
    assert calls == [cio.url] and cio.read == "pdf"
    assert sf.to_job(cio, set())["company"] == "Metropolitan Washington Airports Authority (via Odgers)"
    assert cio.location == "Washington, DC"


def test_every_run_logs_one_line_per_firm():
    lines = sf.summary_lines([sf.FirmResult("Quiet Firm", note="http_403"),
                              sf.FirmResult("Busy Firm", postings=[sf.Posting("Busy Firm", "CIO", "X", "", "u",
                                                                              passed_gate=True)])])
    assert lines[0].startswith("[SearchFirms] Quiet Firm: 0 postings") and lines[0].endswith("http_403")
    assert "1 passed the title gate" in lines[1]


# ------------------------------------------------------------- keys and notes

def test_the_content_key_matches_the_clients_own_posting():
    firm_job = sf.to_job(sf.parse_cards(PERRETT_PAGE, PERRETT["url"], PERRETT)[1], set())
    own = {"title": "Vice President, Information Technology", "company": "University of Example",
           "location": "Boston, MA"}
    assert state.content_key(firm_job) == state.content_key(own)
    assert state.hiring_key(firm_job) == state.hiring_key(own)


def test_two_firms_confidential_searches_stay_apart():
    a = {"company": "Confidential (via Charles Aris)", "title": "Chief Operating Officer"}
    b = {"company": "Confidential (via Korn Ferry Interim)", "title": "Chief Operating Officer"}
    assert state.hiring_key(a) != state.hiring_key(b)


def test_add_via_keeps_one_poster_and_the_content_key():
    job = {"company": "Dragos", "title": "VP, IT", "location": "Hanover, MD"}
    key = state.content_key(job)
    assert state.add_via(job, "DSG") and job["company"] == "Dragos (via DSG)"
    assert state.content_key(job) == key
    assert not state.add_via(job, "ZRG Partners") and job["company"] == "Dragos (via DSG)"
    staffed = {"company": "Acme (via Robert Half)"}
    assert not state.add_via(staffed, "DSG")


def test_a_queued_copy_from_another_source_absorbs_the_firm():
    own = {"title": "VP, IT", "company": "Dragos", "location": "Hanover, MD", "source": "ats",
           "apply_link": "https://boards.greenhouse.io/dragos/jobs/1", "score": 8}
    firm = {"title": "VP, IT", "company": "Dragos (via DSG)", "posted_company": "Dragos", "via_firm": "DSG",
            "location": "Hanover, MD", "source": "search_firms",
            "apply_link": "https://www.dsgco.com/search/1-dragos-vp-it/", "score": 7}
    (kept,) = pending.dedupe([firm, own])
    assert kept["source"] == "ats" and kept["company"] == "Dragos (via DSG)"


def test_notes_go_to_queued_postings_first_and_the_rest_to_the_sheet(tmp_path, monkeypatch):
    monkeypatch.setattr(pending, "pending_dir", lambda: tmp_path)
    path = pending.write_batch([], "slot1of3", via_notes=[
        {"company": "Dragos", "title": "Vice President, IT", "via": "DSG"},
        {"company": "Figma", "title": "Head of IT", "via": "ZRG Partners"}])
    assert path is not None and json.loads(path.read_text())["jobs"] == []
    queued = [{"company": "Dragos", "title": "VP, IT"}]
    left = pending.apply_via_notes(queued, pending.load_via_notes([path]))
    assert queued[0]["company"] == "Dragos (via DSG)"
    assert [n["company"] for n in left] == ["Figma"]

    updates = []
    monkeypatch.setattr(sheets, "get_index_rows", lambda: [
        {"row": 7, "company": "Figma", "title": "Head of IT"},
        {"row": 9, "company": "Figma (via Robert Half)", "title": "Head of IT"}])
    monkeypatch.setattr(sheets, "update_row_fields", lambda row, fields: updates.append((row, fields)) or True)
    changed, unmatched = sheets.add_via_to_rows(left)
    assert (changed, unmatched) == (1, [])
    assert updates == [(7, {"Company": "Figma (via ZRG Partners)"})]


def test_an_empty_batch_with_no_notes_writes_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(pending, "pending_dir", lambda: tmp_path)
    assert pending.write_batch([], "slot1of3") is None


# -------------------------------------------------------------- the pipeline

@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pending, "pending_dir", lambda: tmp_path / "state" / "pending")
    (tmp_path / state.STATE_FILE).write_text(json.dumps({"seed": datetime.utcnow().isoformat()}))
    main.SOURCE_OK.clear()
    calls = {"scored": [], "sheet": [], "via_rows": []}
    catalog = {}

    def source(name):
        return lambda: [dict(j) for j in catalog.get(name, [])]

    monkeypatch.setattr(main, "SOURCES", [(n, source(n)) for n, _ in main.SOURCES])
    monkeypatch.setattr(main, "fetch_startups",
                        lambda slot=None: startups.FetchResult([], complete=True))
    monkeypatch.setattr(main, "load_connections", lambda: {})
    monkeypatch.setattr(main, "find_warm_contact", lambda company, connections: "")
    monkeypatch.setattr(main, "resolve_jobs", lambda jobs: None)
    monkeypatch.setattr(main, "get_declined_feedback", lambda: [])

    def fake_score(jobs, declined_feedback=None):
        calls["scored"].extend(f"{j['company']}|{j['title']}" for j in jobs)
        return [{**j, "rationale": "r", "score": 8} for j in jobs]

    monkeypatch.setattr(main, "score_jobs", fake_score)
    monkeypatch.setattr(main, "append_jobs", lambda jobs: calls["sheet"].extend(jobs))
    monkeypatch.setattr(main, "append_disqualified_jobs", lambda jobs: None)
    monkeypatch.setattr(main, "send_digest", lambda sections, **kw: None)
    monkeypatch.setattr(main, "get_unseen_jobs", lambda: [])
    monkeypatch.setattr(main, "get_recent_index_rows", lambda days: [])
    monkeypatch.setattr(sheets, "add_via_to_rows",
                        lambda notes: (calls["via_rows"].extend(notes), (len(notes), []))[1])
    monkeypatch.setitem(sys.modules, "sources.status_email",
                        types.SimpleNamespace(check_status_emails=lambda: None))
    return calls, catalog


def _firm_job(**kw):
    return {"title": "Vice President, Information Technology", "company": "Dragos (via DSG)",
            "posted_company": "Dragos", "via_firm": "DSG", "employer_confidential": False,
            "hiring_company": "Dragos", "location": "Hanover, MD", "work_model": "remote",
            "description": "d", "source": "search_firms",
            "apply_link": "https://www.dsgco.com/search/23001-dragos-vp-it/", **kw}


def _own_job():
    return {"title": "Vice President, Information Technology", "company": "Dragos",
            "location": "Hanover, MD", "work_model": "remote", "description": "d", "source": "ats",
            "apply_link": "https://job-boards.greenhouse.io/dragos/jobs/5399442008"}


def test_same_run_one_row_carrying_the_firm(pipeline):
    calls, catalog = pipeline
    catalog["ats"] = [_own_job()]
    catalog["search_firms"] = [_firm_job()]
    main.fetch_run(shard=None)
    assert calls["scored"] == ["Dragos (via DSG)|Vice President, Information Technology"]
    main.digest_run()
    (row,) = calls["sheet"]
    assert row["source"] == "ats" and row["company"] == "Dragos (via DSG)"


def test_a_later_run_notes_the_firm_on_the_row_already_written(pipeline):
    calls, catalog = pipeline
    catalog["ats"] = [_own_job()]
    main.fetch_run(shard=None)
    main.digest_run()
    catalog["ats"] = []
    catalog["search_firms"] = [_firm_job()]
    main.fetch_run(shard=None)
    assert len(calls["scored"]) == 1                     # not scored again
    main.digest_run()
    assert len(calls["sheet"]) == 1
    assert [(n["company"], n["via"]) for n in calls["via_rows"]] == [("Dragos", "DSG")]


def test_a_firm_posting_alone_is_scored_and_written_with_its_firm(pipeline):
    calls, catalog = pipeline
    catalog["search_firms"] = [_firm_job()]
    main.fetch_run(shard=None)
    main.digest_run()
    (row,) = calls["sheet"]
    assert row["company"] == "Dragos (via DSG)" and config.source_display(row["source"]) == "Search Firm"


# ------------------------------------------------------------------- scoring

GOOD = {"score": 7, "rationale": "r", "work_model": "remote", "function_fit": "leads_department",
        "is_cool_company_wrong_role": True, "hiring_company": "Charles Aris"}


def test_a_confidential_employer_is_scored_without_company_appeal(llm_stub):
    stub = llm_stub(lambda call: json.dumps(GOOD))
    job = {"title": "VP, IT", "company": "Confidential (via Charles Aris)", "employer_confidential": True,
           "location": "Remote", "description": "Leads IT.", "source": "search_firms"}
    (scored,) = scorer.score_jobs([job])
    asked = stub.calls[0]["messages"][0]["content"]
    assert scorer.CONFIDENTIAL_EMPLOYER_LINE in asked
    assert scored["is_cool_company_wrong_role"] is False and scored["hiring_company"] == ""


def test_a_named_client_is_scored_as_usual(llm_stub):
    stub = llm_stub(lambda call: json.dumps({**GOOD, "hiring_company": "Dragos"}))
    job = {"title": "VP, IT", "company": "Dragos (via DSG)", "employer_confidential": False,
           "location": "Remote", "description": "Leads IT.", "source": "search_firms"}
    (scored,) = scorer.score_jobs([job])
    assert scorer.CONFIDENTIAL_EMPLOYER_LINE not in stub.calls[0]["messages"][0]["content"]
    assert scored["hiring_company"] == "Dragos"


def test_a_per_fetch_token_is_stripped_from_posting_links():
    page = '<div class="job"><a href="jobboard.aspx?uid=x&action=detail&recordid=42&pcr-id=Zq9">CIO</a></div>'
    firm = {"name": "JDG", "url": "https://host.example/pcrbin/jobboard.aspx?uid=x", "card": "div.job",
            "drop_params": ["pcr-id"]}
    (p,) = sf.parse_cards(page, firm["url"], firm)
    assert p.url == "https://host.example/pcrbin/jobboard.aspx?uid=x&action=detail&recordid=42"


def test_a_split_can_drop_the_part_after_the_separator():
    page = '<tr><td><a href="/s/1">Provost</a></td><td class="c">Augustana College https://www.augustana.edu/</td></tr>'
    firm = {"name": "Academic Search", "url": "https://www.academicsearch.org/open", "card": "tr", "client": "td.c",
            "split": {"from": "client", "sep": " http", "to": ["client", None]}}
    assert sf.firm_problem(firm) == ""
    (p,) = sf.parse_cards(f"<table>{page}</table>", firm["url"], firm)
    assert p.client == "Augustana College"


# ---- PR 2: JSON lists, attribute selectors, Crawl-delay, JSON-LD detail pages

PENA_AJAX = json.dumps({"found_jobs": True, "max_num_pages": 1, "html": """
<div class="job-grid-container"><div class="company-image-wrapper">
  <img class="company_logo" src="/logo.webp" alt="Housing Forward" /></div>
  <div class="job-overlay"><div class="job-text"><h5>Chief Information Officer</h5>
  <a href="https://penasearch.com/job/chief-information-officer-26285/">Details</a></div></div></div>
"""})
PENA = {"name": "Pena Search", "url": "https://www.penasearch.com/jm-ajax/get_listings/?per_page=100",
        "json_html": "html", "card": "div.job-grid-container", "link": "a[href]", "title": "h5",
        "client": "img.company_logo@alt"}

CALDWELL_JSON = json.dumps({"job_listings": [
    {"id": "1338", "job_title": "Chief Technology Officer", "location": "Toronto, ON, CA",
     "region": None, "description": "<strong>Our client</strong> is a growing company.<br>" + "Leads IT. " * 50},
    {"id": "1339", "job_title": "Tax Partner", "location": "None", "description": ""},
    {"title_missing": True, "id": "9"},
]})
CALDWELL = {"name": "Caldwell", "url": "https://caldwell.thriveapp.ly/api/v1/job_listings",
            "json_items": {"path": "job_listings", "title": "job_title", "location": "location",
                           "link": "https://caldwell.thriveapp.ly/job/{id}", "description": "description"}}

ONRAMPS = {"name": "On-Ramps", "url": "https://www.on-ramps.com/jobs.json",
           "json_items": {"title": "title", "client": "company_name", "location": "locations",
                          "link": "https://www.on-ramps.com/jobs/{id}"}}


def test_an_attribute_selector_reads_the_client_from_a_logo_inside_json_wrapped_cards():
    (p,) = sf.parse_list(PENA_AJAX, PENA["url"], PENA)
    sf.settle_employer(p, PENA)
    assert (p.title, sf.employer_of(p), p.url) == (
        "Chief Information Officer", "Housing Forward (via Pena Search)",
        "https://penasearch.com/job/chief-information-officer-26285/")
    assert sf.to_job(p, set())["company"] == "Housing Forward (via Pena Search)"


def test_a_json_list_gives_one_posting_per_item_with_its_link_built_from_the_item():
    data = json.dumps([{"id": 3791, "title": "Chief Information Officer", "company_name": "CASES",
                        "locations": ["NY - New York metropolitan area", "Flexible"]}])
    (p,) = sf.parse_list(data, ONRAMPS["url"], ONRAMPS)
    assert (p.title, p.client, p.location, p.url) == (
        "Chief Information Officer", "CASES", "NY - New York metropolitan area; Flexible",
        "https://www.on-ramps.com/jobs/3791")
    assert sf.parse_list("not json", ONRAMPS["url"], ONRAMPS) == []


def test_a_json_list_carrying_the_description_needs_no_detail_page(monkeypatch):
    asked = []

    def handler(request):
        asked.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/api/v1/job_listings":
            return httpx.Response(200, text=CALDWELL_JSON, headers={"content-type": "application/json"})
        raise AssertionError(f"fetched {request.url}")

    (r,) = _run([CALDWELL], handler, monkeypatch=monkeypatch)
    cto, partner = r.postings
    assert cto.passed_gate and cto.read == "list" and cto.description.startswith("Our client is a growing")
    assert "<" not in cto.description
    assert cto.confidential and sf.employer_of(cto) == "Confidential (via Caldwell)"   # no client field
    assert partner.location == ""                                        # "None" is no location
    assert "/job/1338" not in " ".join(asked)


def test_json_firm_entries_are_checked():
    assert sf.firm_problem(CALDWELL) == ""                               # no card needed
    assert "json_items needs" in sf.firm_problem({**CALDWELL, "json_items": {"title": "t"}})
    assert "cannot both" in sf.firm_problem({**CALDWELL, "json_html": "html", "card": "div"})
    assert sf.firm_problem({k: v for k, v in PENA.items() if k != "card"}) == "no card"


def test_a_robots_crawl_delay_slows_requests_to_that_host_only(monkeypatch):
    waited = {}
    real_at_least = sf.HostThrottle.at_least

    def spy(self, host, seconds):
        waited[host] = seconds
        return real_at_least(self, host, 0)          # record it, but keep the test fast

    monkeypatch.setattr(sf.HostThrottle, "at_least", spy)

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 10\n")
        return httpx.Response(200, text=CALDWELL_JSON)

    _run([CALDWELL], handler, monkeypatch=monkeypatch)
    assert waited == {"caldwell.thriveapp.ly": 10.0}

    throttle = sf.HostThrottle(base_delay=2.0, overrides={})
    real_at_least(throttle, "www.kbic.com", 10)
    real_at_least(throttle, "www.kbic.com", 1)       # never lowers it
    assert throttle._overrides == {"kbic.com": 10.0}


BUFFKIN = {"name": "Buffkin Baker", "url": "https://buffkinbaker.com/career-portal/",
           "card": "div.job", "detail_client": "jsonld"}


def _crelate_page(org):
    posting = {"@context": "https://schema.org", "@type": "JobPosting", "title": "Chief Information Officer",
               "description": "<p>The CIO leads technology. </p>" * 30,
               "hiringOrganization": {"@type": "Organization", "name": org},
               "jobLocation": {"@type": "Place", "address": {"addressLocality": "Lexington",
                                                             "addressRegion": "KY"}}}
    return (f'<html><head><script type="application/ld+json">{json.dumps(posting)}</script></head>'
            '<body><div id="app"></div></body></html>')


@pytest.mark.parametrize("org, employer", [
    ("Appalachian College Association", "Appalachian College Association (via Buffkin Baker)"),
    ("Buffkin Baker", "Confidential (via Buffkin Baker)"),               # the firm itself is never the employer
])
def test_a_script_rendered_detail_page_gives_client_description_and_place_from_json_ld(org, employer):
    async def go():
        transport = httpx.MockTransport(lambda request: httpx.Response(
            404 if request.url.path == "/robots.txt" else 200, text=_crelate_page(org)))
        async with httpx.AsyncClient(transport=transport) as client:
            p = sf.Posting(firm="Buffkin Baker", title="Chief Information Officer", client="", location="",
                           url="https://jobs.crelate.com/portal/buffkinbaker/job/abc")
            await sf.read_detail(client, p, BUFFKIN, sf.HostThrottle(0.0, {}), sf.RobotsCache(), False)
            sf.settle_employer(p, BUFFKIN)
            return p

    p = asyncio.run(go())
    assert sf.employer_of(p) == employer
    assert p.description.startswith("The CIO leads technology.") and p.location == "Lexington, KY"


# ---- Follow-up: completed and closed searches are never read as open roles

DSG_PAGE = """
<ul class="search-list-api__list">
 <li class="search-item" data-active="0"><a href="https://www.dsgco.com/search/23441-campbell/">
   <h4 class="search-item__title">Campbell University</h4>
   <div class="meta_info"><div class="search-org">Vice President for Information Technology</div>
   <div>Buies Creek, NC</div></div></a></li>
 <li class="search-item" data-active="1"><a href="https://www.dsgco.com/search/23516-harmar-director-of-it/">
   <h4 class="search-item__title">Harmar</h4>
   <div class="meta_info"><div class="search-org">Director of Information Technology</div>
   <div>Sarasota, FL</div></div></a></li>
</ul>"""


DSG = {"name": "DSG", "url": "https://www.dsgco.com/active-searches", "card": 'li.search-item[data-active="0"]',
       "title": "div.search-org", "client": "h4.search-item__title",
       "location": "div.meta_info > div:nth-of-type(2)"}


def test_a_list_holding_active_and_completed_searches_reads_only_the_active_ones():
    postings = sf.parse_cards(DSG_PAGE, DSG["url"], DSG)
    assert [p.client for p in postings] == ["Campbell University"]     # data-active="1" is completed


def test_a_card_marked_closed_is_skipped():
    firm = {"name": "M+K", "url": "https://mk.example/searches", "card": "article", "link": "a",
            "title": "@link", "closed_text": ["This search is closed"]}
    page = ("<article><a href='/a'>Chief Information Officer</a><p>Apply by Jan 5.</p></article>"
            "<article><a href='/b'>Chief Technology Officer</a><p>This search is closed. Congratulations!</p></article>")
    assert [p.title for p in sf.parse_cards(page, firm["url"], firm)] == ["Chief Information Officer"]
    assert "closed_text" in sf.firm_problem({**firm, "closed_text": "This search is closed"})


@pytest.mark.parametrize("notice, closed", [
    ("WE ARE NO LONGER ACCEPTING APPLICATIONS FOR THIS POSITION.", True),
    ("This search has been successfully completed. Congratulations to Pat!", True),
    ("Position filled.", True),
    ("Applications reviewed on a rolling basis. Open until filled.", False),
])
def test_a_gated_posting_whose_page_says_the_search_is_over_is_dropped_before_scoring(monkeypatch, notice, closed):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/Search":
            return httpx.Response(200, text=PERRETT_PAGE)
        return httpx.Response(200, text=_detail("Leads IT. ").replace("<main>", f"<main><p>{notice}</p>"))

    (r,) = _run([PERRETT], handler, monkeypatch=monkeypatch)
    assert r.closed == (1 if closed else 0)
    assert [p.title for p in r.gated] == ([] if closed else [r.gated[0].title])
    assert ("1 dropped as closed" in sf.summary_lines([r])[0]) == closed


# ---- Follow-up 2: archived and empty postings; detail-page locations

EXECSEARCHES = {"name": "ExecSearches (operations)", "kind": "board",
                "url": "https://www.execsearches.com/nonprofit-jobs/operations/", "card": "ul.jobs li",
                "client": "div.m", "split": {"from": "client", "sep": " · ", "to": ["client", "location"]}}
EXECSEARCHES_LIST = """<ul class="jobs"><li><a href="/nonprofit-jobs/vp-it-easterseals-nh">
  Vice President, Information Technology Infrastructure and Operations</a>
  <div class="m">Easterseals New Hampshire · Manchester, NH</div></li></ul>"""
# Trimmed from the real archived page (7 Dec 2026): no marker on the list card,
# only on the posting page.
EXECSEARCHES_ARCHIVED = """<html><body><main><p>Archived search</p>
  <h1>Vice President, Information Technology Infrastructure and Operations, Manchester, NH: closed search</h1>
  <p>This search has closed. This archived page is not a current vacancy and does not accept
  applications for the old position.</p><p>The original job description is not reproduced here.</p>
  <h2>Open elsewhere, same kind of role</h2><ul><li>Chief Information Officer, Concord, NH</li></ul>
  </main></body></html>"""


def _firm_handler(list_page, detail_page, status=200):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path.endswith(("/operations/", "/Search", "/open-searches")):
            return httpx.Response(200, text=list_page)
        return httpx.Response(status, text=detail_page)
    return handler


@pytest.mark.parametrize("notice", ["This search has closed.", "This archived page is not a current vacancy."])
def test_each_execsearches_archived_marker_alone_closes_the_posting(notice):
    assert sf.CLOSED_RE.search(notice)


def test_an_execsearches_archived_posting_is_dropped_before_scoring(monkeypatch):
    (r,) = _run([EXECSEARCHES], _firm_handler(EXECSEARCHES_LIST, EXECSEARCHES_ARCHIVED), monkeypatch=monkeypatch)
    assert r.closed == 1 and r.postings == []
    assert "1 dropped as closed" in sf.summary_lines([r])[0]


def test_a_posting_whose_page_has_no_description_is_dropped_not_scored(monkeypatch):
    stub = "<html><body><main><h1>Vice President, IT</h1><p>Apply by email.</p></main></body></html>"
    (r,) = _run([EXECSEARCHES], _firm_handler(EXECSEARCHES_LIST, stub), monkeypatch=monkeypatch)
    assert r.no_description == 1 and r.gated == []
    assert "1 dropped with no description" in sf.summary_lines([r])[0]


def test_a_detail_page_that_fails_to_load_is_held_for_the_next_run_not_dropped(monkeypatch):
    (r,) = _run([EXECSEARCHES], _firm_handler(EXECSEARCHES_LIST, "gone", status=404), monkeypatch=monkeypatch)
    (p,) = r.gated
    assert p.read == "error: http_404" and r.no_description == 0


def test_a_json_list_description_too_short_to_score_sends_the_posting_to_its_detail_page():
    data = json.dumps({"job_listings": [{"id": "7", "job_title": "Chief Information Officer",
                                         "location": "Toronto", "description": "Confidential."}]})
    (p,) = sf.parse_list(data, CALDWELL["url"], CALDWELL)
    assert p.description == "" and p.read == ""


IM = {"name": "Isaacson, Miller", "url": "https://www.imsearch.com/current-searches/open-searches",
      "card": "article", "title": "h3", "client": "p",
      "detail_location": {"css": "h2.hero__subtitle", "after": " | "}}
IM_LIST = """<article><h3><a href="/open-searches/harvard-business-school/chief-information-officer">
  Chief Information Officer</a></h3><p>Harvard Business School</p></article>"""
IM_DETAIL = ("<html><body><main><h1 class='hero__title'>Chief Information Officer</h1>"
             "<h2 class='hero__subtitle'>Harvard Business School | Boston, Massachusetts</h2>"
             + "<p>HBS seeks a Chief Information Officer. </p>" * 20 + "</main></body></html>")


def test_a_location_missing_from_the_card_is_read_from_the_detail_page(monkeypatch):
    (r,) = _run([IM], _firm_handler(IM_LIST, IM_DETAIL), monkeypatch=monkeypatch)
    (p,) = r.gated
    assert (sf.employer_of(p), p.location) == ("Harvard Business School (via Isaacson, Miller)",
                                               "Boston, Massachusetts")
    assert sf.firm_problem({**IM, "detail_location": {"after": " | "}}).startswith("detail_location")
