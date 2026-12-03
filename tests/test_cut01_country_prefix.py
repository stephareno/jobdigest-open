"""CUT-01: employer names that differ only by a leading "U.S." / "US" /
"United States" are one employer.

The SBA pair is the real one emailed twice (Sheet rows 3121, USAJOBS, and
3147, LinkedIn, Nov 24-25). The DOJ pair (3098 "Department of Justice",
USAJOBS, and 3127 "Civil Division", LinkedIn) shares no word of its company
names, so no safe rule joins it; it stays two employers. A content key stored
in seen_jobs.json before this rule still stops a repeat. No network access.
"""

import json
from datetime import date, datetime, timedelta

import pytest

# First: it sets the env vars and module stubs everything below needs.
from test_fil10_cross_source_dedup import _job, pipeline  # noqa: F401  isort: skip

import main  # noqa: E402
import pending  # noqa: E402
import state  # noqa: E402

SBA_TITLE = "Supervisory IT Specialist (Director of Cloud and Infrastructure Management)"
SBA_USAJOBS = _job("https://www.usajobs.gov/job/894055300", SBA_TITLE, "Small Business Administration",
                   "usajobs", location="Washington, District of Columbia", score=6)
SBA_LINKEDIN = _job("https://www.linkedin.com/jobs/view/4493028727", SBA_TITLE,
                    "U.S. Small Business Administration", "linkedin_email", location="Washington, DC", score=6)
DOJ_USAJOBS = _job("https://www.usajobs.gov/job/894029800", "Assistant CIO Technology", "Department of Justice",
                   "usajobs", location="Washington, District of Columbia", score=9)
DOJ_LINKEDIN = _job("https://www.linkedin.com/jobs/view/4494060867", "Assistant CIO Technology", "Civil Division",
                    "linkedin_email", location="Washington, DC", score=7)


# ------------------------------------------------------------ company_key

@pytest.mark.parametrize("a, b", [
    ("U.S. Small Business Administration", "Small Business Administration"),
    ("US Small Business Administration", "Small Business Administration"),
    ("United States Small Business Administration", "Small Business Administration"),
    ("The U.S. Small Business Administration", "Small Business Administration"),
])
def test_a_leading_country_name_is_ignored(a, b):
    assert state.company_key(a) == state.company_key(b) == "small business administration"


@pytest.mark.parametrize("a, b", [
    ("US Foods", "Foods"),
    ("U.S. Bank", "Bank"),
    ("United States Steel", "Steel"),
])
def test_the_country_plus_one_word_stays_its_own_employer(a, b):
    assert state.company_key(a) != state.company_key(b)
    assert not state._same_employer(a, b)


def test_names_that_only_start_like_a_country_are_unchanged():
    assert state.company_key("United Airlines") == "united airlines"
    assert state.company_key("USAA") == "usaa"
    assert state.company_key("US Foods") == "us foods"
    assert state.company_key("U.S. Bank") == "u s bank"


# ------------------------------------------------------------ the SBA pair

def test_the_sba_pair_has_one_content_key_and_one_hiring_key():
    assert state.content_key(SBA_USAJOBS) == state.content_key(SBA_LINKEDIN)
    assert state.hiring_key(SBA_USAJOBS) == state.hiring_key(SBA_LINKEDIN)


def test_the_sba_pair_is_one_card(pipeline, monkeypatch):
    calls, _ = pipeline
    monkeypatch.setattr(main, "get_recent_index_rows", lambda days: [])
    pending.write_batch([SBA_USAJOBS, SBA_LINKEDIN], "test", found_at=datetime.utcnow())
    main.digest_run()
    sections = calls["emails"][-1]
    cards = sections["main"] + sections["worth_a_look"]
    assert len(calls["sheet"]) == 1                      # one content key: dedupe() merges them
    assert len([c for c in cards if c["title"] == SBA_TITLE]) == 1


def test_the_sba_linkedin_copy_a_day_later_is_left_out(pipeline, monkeypatch):
    """The Nov 24-25 case: the USAJOBS row was emailed, then the LinkedIn copy."""
    calls, _ = pipeline
    sent = {"title": SBA_TITLE, "company": "Small Business Administration", "hiring_company": "",
            "apply_link": SBA_USAJOBS["apply_link"], "source": "usajobs", "score": "6",
            "first_seen": date.today() - timedelta(days=1)}
    monkeypatch.setattr(main, "get_recent_index_rows", lambda days: [sent])
    pending.write_batch([SBA_LINKEDIN], "test", found_at=datetime.utcnow())
    main.digest_run()
    sections = calls["emails"][-1] if calls["emails"] else {"main": [], "worth_a_look": []}
    assert [c for c in sections["main"] + sections["worth_a_look"] if c["title"] == SBA_TITLE] == []


def test_the_sba_repeat_is_not_scored_again(pipeline):
    calls, catalog = pipeline
    catalog["usajobs"] = [SBA_USAJOBS]
    main.fetch_run(shard=None)
    catalog["usajobs"] = []
    catalog["linkedin_email"] = [SBA_LINKEDIN]
    calls["scored"].clear()
    main.fetch_run(shard=None)
    assert calls["scored"] == []


# ------------------------------------------------------------ the DOJ pair

def test_the_doj_pair_stays_two_employers():
    """No safe rule: "Civil Division" names no part of "Department of Justice"."""
    assert state.company_key("Civil Division") != state.company_key("Department of Justice")
    assert not state._same_employer("Civil Division", "Department of Justice")
    assert state.content_key(DOJ_USAJOBS) != state.content_key(DOJ_LINKEDIN)
    assert state.hiring_key(DOJ_USAJOBS) != state.hiring_key(DOJ_LINKEDIN)


# ------------------------------------------------------------ keys stored before CUT-01

def _store_legacy_key(job, boards):
    legacy = state.legacy_content_key(job)
    assert legacy is not None and legacy != state.content_key(job)
    data = json.loads(open(state.STATE_FILE).read())
    data[state.content_hash(legacy)] = {"ts": datetime.utcnow().isoformat(), "boards": boards}
    open(state.STATE_FILE, "w").write(json.dumps(data))
    return legacy


def test_legacy_key_is_none_when_nothing_changed():
    assert state.legacy_content_key(SBA_USAJOBS) is None
    assert state.legacy_content_key(_job("https://a.example/1", "Director of IT", "US Foods", "adzuna")) is None


def test_a_posting_seen_under_the_old_key_does_not_come_back(pipeline):
    calls, catalog = pipeline
    legacy = _store_legacy_key(SBA_LINKEDIN, ["www.linkedin.com|4493028000"])
    catalog["linkedin_email"] = [SBA_LINKEDIN]
    main.fetch_run(shard=None)
    assert calls["scored"] == []
    # The repeat re-stamps the new key, carrying the old key's boards.
    data = json.loads(open(state.STATE_FILE).read())
    entry = data[state.content_hash(state.content_key(SBA_LINKEDIN))]
    assert "www.linkedin.com|4493028000" in entry["boards"]
    assert "www.linkedin.com|4493028727" in entry["boards"]
    assert state.content_hash(legacy) in data                  # left to age out


def test_the_old_key_keeps_the_same_board_guard(pipeline):
    """A different usajobs announcement under an old key is still a new requisition."""
    calls, catalog = pipeline
    job = _job("https://www.usajobs.gov/job/894055399", "Director of IT", "U.S. Small Business Administration",
               "usajobs", location="Washington, DC")
    _store_legacy_key(job, ["www.usajobs.gov|894055300"])
    catalog["usajobs"] = [job]
    main.fetch_run(shard=None)
    assert len(calls["scored"]) == 1
