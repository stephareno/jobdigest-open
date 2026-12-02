"""CUT-01: a LinkedIn posting dropped as a repeat is marked seen; the digest's
"could not be read" notice counts only rows written to the Disqualified tab.

Covers: a LinkedIn job dropped by the content key (or the blocklist) is marked
seen and its page is not loaded on the next run; a job whose page fails three
runs and is then dropped as a repeat is not counted in the notice (and is not
loaded again); a job that is not a repeat keeps the REV-07 retry (two runs
dropped unseen, the third recorded at score 0) and is counted once; a REV-03
replay of such a row counts it. No network: requests.get is a stub.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_ops04_sharded_fetch import main, pending, pipeline, state, workdir  # noqa: E402,F401
from test_rev07_linkedin import GOOD, Resp, _url  # noqa: E402

import config  # noqa: E402
import sources.linkedin_email as li  # noqa: E402

PAGES = {
    "100": lambda: Resp(GOOD, url=_url("100")),                       # Director of IT, Acme, Chicago, IL
    "200": lambda: Resp(GOOD.replace("Acme", "Lensa"), url=_url("200")),  # a blocklisted job board
    "999": lambda: Resp("", status=999, url=_url("999")),             # blocked every time
}
ACME = {"title": "Director of IT", "company": "Acme", "location": "Chicago, IL"}
UNIQUE = {"title": "VP, Information Technology", "company": "Globex", "location": "Remote"}


@pytest.fixture
def run(pipeline, monkeypatch):
    """fetch_run with the real LinkedIn source over stub pages and alert emails.

    run(ids, alerts) does one forced fetch run; the pages it loaded are in
    `loaded`. The Startup source serves whatever catalog["Startup"] holds."""
    calls, catalog = pipeline
    loaded = []
    monkeypatch.setattr(li.time, "sleep", lambda s: None)
    monkeypatch.setattr(li, "fetch_pages", lambda: True)

    def get(url, headers=None, timeout=None):
        jid = url.rstrip("/").rsplit("/", 1)[-1]
        loaded.append(jid)
        return PAGES[jid]()
    monkeypatch.setattr(li.requests, "get", get)
    monkeypatch.setattr(main, "SOURCES", [(n, li.fetch_all if n == "linkedin_email" else f)
                                          for n, f in main.SOURCES])

    def fetch(ids, alerts=None):
        monkeypatch.setattr(li, "_collect_job_ids_from_email",
                            lambda: (li.ALERT_INFO.update(alerts or {}), list(ids))[1])
        loaded.clear()
        main.SOURCE_OK.clear()
        main.fetch_run(shard=None, force_daily=True)
        return list(loaded)
    return fetch, calls, catalog


def _acme_on_a_board(catalog):
    """Acme's Director of IT from a startup board: the copy the LinkedIn one repeats."""
    catalog["Startup"] = [{"title": "Director of IT", "company": "Acme", "location": "Chicago, IL",
                           "apply_link": "https://boards.greenhouse.io/acme/jobs/1", "source": "Startup",
                           "work_model": "remote", "description": "d", "score": 8}]


def _notices(monkeypatch):
    sent = []
    monkeypatch.setattr(main, "send_digest", lambda sections, **kw: sent.append(kw["notices"]))
    return sent


def test_a_linkedin_repeat_is_marked_seen_and_not_loaded_again(run):
    fetch, calls, catalog = run
    _acme_on_a_board(catalog)
    fetch([])                                       # the board copy: its content key is persisted
    catalog["Startup"] = []
    assert fetch(["100"]) == ["100"]                # loaded once, then dropped as a repeat
    assert state.is_seen(_url("100"))
    assert [j["apply_link"] for j in pending.load_pending()[1]] == ["https://boards.greenhouse.io/acme/jobs/1"]
    assert fetch(["100"]) == []                     # the next run does not load it again


def test_a_blocklisted_linkedin_job_is_marked_seen(run):
    fetch, calls, catalog = run
    assert fetch(["200"]) == ["200"]
    assert state.is_seen(_url("200"))
    assert fetch(["200"]) == []


def test_a_page_that_fails_three_runs_then_dedups_is_not_counted(run, monkeypatch):
    fetch, calls, catalog = run
    _acme_on_a_board(catalog)
    fetch([])
    catalog["Startup"] = []
    for _ in range(3):                              # third run: recorded unavailable, then a repeat
        assert fetch(["999"], {"999": ACME}) == ["999"]
    assert state.is_seen(_url("999"))
    assert state.load_linkedin_failures() == {}
    assert fetch(["999"], {"999": ACME}) == []      # not loaded again
    sent = _notices(monkeypatch)
    main.digest_run()
    assert calls["disq"] == []                      # nothing reached the Disqualified tab
    assert not any("LinkedIn" in line for line in sent[0])
    assert state.linkedin_unavailable_rows_since("2000-01-01") == 0


def test_a_page_that_is_not_a_repeat_keeps_the_retry_and_is_counted(run, monkeypatch):
    fetch, calls, catalog = run
    for expected_queued in (0, 0, 1):               # dropped unseen twice, recorded on the third run
        fetch(["999"], {"999": UNIQUE})
        assert len(pending.load_pending()[1]) == expected_queued
    [queued] = pending.load_pending()[1]
    assert queued["score"] == 0 and queued["rationale"] == config.LINKEDIN_UNAVAILABLE_REASON
    sent = _notices(monkeypatch)
    calls_disq_before = list(calls["disq"])
    _acme_on_a_board(catalog)                       # something to email, so the notice is visible
    fetch([])
    main.digest_run()
    written = [j for j in calls["disq"][len(calls_disq_before):]
               if j.get("rationale") == config.LINKEDIN_UNAVAILABLE_REASON]
    assert len(written) == 1
    assert state.linkedin_unavailable_rows_since("2000-01-01") == len(written)
    assert ("1 LinkedIn job could not be read this week: the page was blocked or behind a login wall "
            "three runs running, so it is in the Disqualified tab as \"LinkedIn page unavailable\".") in sent[0]


def test_a_failed_disqualified_write_is_not_counted(run, monkeypatch):
    fetch, calls, catalog = run
    for _ in range(3):
        fetch(["999"], {"999": UNIQUE})

    def fail(jobs):
        raise RuntimeError("Sheet down")
    monkeypatch.setattr(main, "append_disqualified_jobs", fail)
    monkeypatch.setattr(main, "send_alert_only", lambda runs, **kw: None)
    _notices(monkeypatch)
    with pytest.raises(main.SheetWriteError):
        main.digest_run()                           # TRK-06: the run fails at the end
    assert state.linkedin_unavailable_rows_since("2000-01-01") == 0


def test_a_replayed_row_is_counted(workdir, monkeypatch):
    rows = [{"Apply Link": _url("999"), "Source": "LinkedIn",
             "Disqualify Reason": config.LINKEDIN_UNAVAILABLE_REASON},
            {"Apply Link": "https://a.example/2", "Source": "Startup", "Disqualify Reason": "Hard block"}]
    monkeypatch.setattr(main, "write_sheet_rows", lambda tab, r: len(r))
    main._write_rows_counting_linkedin_unavailable(config.DISQUALIFIED_SHEET_NAME, rows)
    main._write_rows_counting_linkedin_unavailable(config.DISQUALIFIED_SHEET_NAME, rows)   # once per link
    main._write_rows_counting_linkedin_unavailable(config.SHEET_NAME, rows)
    assert state.linkedin_unavailable_rows_since("2000-01-01") == 1
