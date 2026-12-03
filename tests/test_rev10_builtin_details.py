"""REV-10: Built In postings carry a company (from the card) and a description
(from the posting's own page) before scoring; a posting whose page cannot be
read is dropped unseen and never scored. Fixtures are trimmed live pages from
2026-12-02 (tests/fixtures/builtin)."""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sources import builtin  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "builtin")


def _read(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


class _Resp:
    def __init__(self, text="", status=200):
        self.text, self.status_code = text, status

    def raise_for_status(self):
        if self.status_code != 200:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def search_jobs(monkeypatch):
    monkeypatch.setattr(builtin.requests, "get", lambda *a, **k: _Resp(_read("search_page.html")))
    return builtin._fetch_page("https://builtin.com/jobs/washington-dc?search=director+IT")


def test_every_card_on_the_search_page_is_one_posting(search_jobs):
    assert len(search_jobs) == 3
    assert [j["title"] for j in search_jobs] == [
        "IT Audit Controls/SOX -  Director",
        "IT Audit Senior Director – Integrated IT Audits",
        "Director, Enterprise, Architecture & Governance - (26-IT-601006-086)",
    ]
    assert search_jobs[0]["apply_link"] == "https://builtin.com/job/it-audit-controls-sox-director/11854576"


def test_every_card_has_its_company(search_jobs):
    assert [j["company"] for j in search_jobs] == ["PwC", "Fannie Mae", "DC Water"]


def test_posting_page_gives_description_and_company():
    description, company = builtin.parse_detail(_read("posting_page.html"))
    assert company == "PwC"
    assert description.startswith("The Opportunity\nAs an IT Audit Controls/SOX Director")
    assert len(description) > 2000
    assert "<br" not in description


def test_posting_page_body_is_the_fallback_without_json_ld():
    html = _read("posting_page.html")
    start = html.index('<script type="application/ld+json">')
    end = html.index("</script>", start) + len("</script>")
    description, company = builtin.parse_detail(html[:start] + html[end:])
    assert company == ""
    assert description.startswith("The Opportunity")


def test_fill_details_fills_company_and_description(monkeypatch, search_jobs):
    monkeypatch.setattr(builtin.requests, "get", lambda *a, **k: _Resp(_read("posting_page.html")))
    pauses = []
    ready, counts = builtin.fill_details(search_jobs, sleep=pauses.append)
    assert len(ready) == 3 and counts["fetched"] == 3
    assert all(j["company"] and j["description"] for j in ready)
    assert ready[1]["company"] == "Fannie Mae"        # the card's company is kept
    assert pauses == [builtin.PAGE_PAUSE_SECS] * 2    # paced between pages


def test_card_without_company_takes_it_from_the_posting_page(monkeypatch):
    monkeypatch.setattr(builtin.requests, "get", lambda *a, **k: _Resp(_read("posting_page.html")))
    job = {"title": "Director of IT", "company": "", "apply_link": "https://builtin.com/job/x/1", "description": ""}
    ready, _ = builtin.fill_details([job], sleep=lambda s: None)
    assert ready[0]["company"] == "PwC"


@pytest.mark.parametrize("response, outcome", [
    (_Resp(status=403), "blocked"),
    (RuntimeError("timeout"), "error"),
    (_Resp("<html><body>Sign in</body></html>"), "no_description"),
])
def test_unreadable_posting_page_is_dropped_not_scored(monkeypatch, response, outcome):
    def get(*a, **k):
        if isinstance(response, Exception):
            raise response
        return response
    monkeypatch.setattr(builtin.requests, "get", get)
    job = {"title": "Director of IT", "company": "Acme", "apply_link": "https://builtin.com/job/x/1",
           "description": ""}
    ready, counts = builtin.fill_details([job], sleep=lambda s: None)
    assert ready == []
    assert counts[outcome] == 1


def test_no_company_anywhere_is_dropped(monkeypatch):
    html = _read("posting_page.html").replace('"name":"PwC"', '"name":""').replace('"name": "PwC"', '"name": ""')
    monkeypatch.setattr(builtin.requests, "get", lambda *a, **k: _Resp(html))
    job = {"title": "Director of IT", "company": "", "apply_link": "https://builtin.com/job/x/1", "description": ""}
    ready, counts = builtin.fill_details([job], sleep=lambda s: None)
    assert ready == [] and counts["no_company"] == 1


# ---------------------------------------------------------------- the fetch run

from test_ops04_sharded_fetch import main, pipeline, state, workdir  # noqa: E402,F401


def test_fetch_run_scores_only_built_in_postings_with_company_and_description(pipeline, monkeypatch):
    calls, catalog = pipeline
    ok, bad = "https://builtin.com/job/director-it/1", "https://builtin.com/job/vp-it/2"
    catalog["builtin"] = [
        {"title": "Director of IT", "company": "Acme", "apply_link": ok, "source": "builtin",
         "location": "Remote, US", "work_model": "Remote", "description": ""},
        {"title": "VP, Information Technology", "company": "Globex", "apply_link": bad, "source": "builtin",
         "location": "Remote, US", "work_model": "Remote", "description": ""},
    ]
    loaded = []

    def get(url, headers=None, timeout=None):
        loaded.append(url)
        return _Resp(_read("posting_page.html")) if url == ok else _Resp(status=403)
    monkeypatch.setattr(builtin.requests, "get", get)
    monkeypatch.setattr(builtin.time, "sleep", lambda s: None)
    scored_in = []
    monkeypatch.setattr(main, "score_jobs", lambda jobs, declined_feedback=None: scored_in.extend(jobs) or [
        {**j, "rationale": "r", "score": 8} for j in jobs])

    main.fetch_run(shard=None, force_daily=True)
    built_in = [j for j in scored_in if j["source"] == "builtin"]
    assert [j["apply_link"] for j in built_in] == [ok]
    assert all(j["company"] and j["description"] for j in built_in)
    assert state.is_seen(ok) and not state.is_seen(bad)     # the unreadable one is retried later

    loaded.clear()
    main.SOURCE_OK.clear()
    main.fetch_run(shard=None, force_daily=True)
    assert loaded == [bad]          # only the posting not yet scored is loaded again


# ---------------------------------------------------------------- location and work model (from the card)

from bs4 import BeautifulSoup  # noqa: E402

import location  # noqa: E402


@pytest.fixture
def cards():
    """{case: parsed job} for tests/fixtures/builtin/location_cards.html."""
    order = ["hybrid_one_place", "remote", "several_with_foreign", "in_office",
             "office_or_remote", "remote_or_hybrid"]
    soup = BeautifulSoup(_read("location_cards.html"), "html.parser")
    return dict(zip(order, (builtin._parse_card(c) for c in soup.select("[data-id='job-card']"))))


def test_one_location(cards):
    job = cards["hybrid_one_place"]
    assert job["location"] == "Washington, DC, USA"
    assert location.resolve_location(job["location"])


def test_several_locations_are_joined_and_the_best_one_counts(cards):
    job = cards["several_with_foreign"]
    places = job["location"].split("; ")
    assert len(places) == 14
    assert places[0] == "Dallas, TX, USA" and "Washington, DC, USA" in places
    assert "San Francisco de Campeche, Campeche, Mexico" in places      # code written out
    assert location.passes_location_filter(job)                         # a US place keeps it
    assert len(location.resolve_location(job["location"])) >= 13


def test_remote(cards):
    assert cards["remote"]["work_model"] == "Remote"
    assert cards["remote"]["location"] == "United States"
    assert location.work_model_key(cards["remote"]) == "remote"


def test_hybrid(cards):
    assert cards["hybrid_one_place"]["work_model"] == "Hybrid"
    assert cards["several_with_foreign"]["work_model"] == "Hybrid"
    assert location.work_model_key(cards["hybrid_one_place"]) == "hybrid"


def test_in_office_and_mixed_work_models(cards):
    assert cards["in_office"]["work_model"] == "In-office"
    assert location.work_model_key(cards["in_office"]) == "onsite"
    assert cards["office_or_remote"]["work_model"] == "Remote"     # a remote option counts
    assert cards["remote_or_hybrid"]["work_model"] == "Remote"


def test_a_card_outside_the_us_is_dropped_by_the_location_filter():
    html = _read("location_cards.html")
    soup = BeautifulSoup(html, "html.parser")
    card = soup.select("[data-id='job-card']")[0]
    span = builtin._attribute_text(card, "fa-location-dot")
    span.string = "Toronto, ON, CAN"
    job = builtin._parse_card(card)
    assert job["location"] == "Toronto, ON, Canada"
    assert not location.passes_location_filter(job)


def test_a_card_with_no_work_model_line_is_unknown():
    card = BeautifulSoup(_read("location_cards.html"), "html.parser").select("[data-id='job-card']")[0]
    builtin._attribute_text(card, "fa-house-building").decompose()
    card.select_one("i.fa-house-building").decompose()
    assert builtin._parse_card(card)["work_model"] == ""
