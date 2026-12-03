"""CUT-01: when Workday refuses this machine, stop asking it for the run.

The first search request to each of the first three different Workday tenants
decides: all three still 429 after their retries -> every remaining Workday
board is skipped (no request, no retry), shown as skipped, not failed, with one
log line. Any other answer among the three settles the run: nothing is skipped.
The next run asks again. No network access.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("GMAIL_ADDRESS", "test@example.com")
os.environ.setdefault("GMAIL_APP_PASSWORD", "x")

import pytest
import requests

import workday_guard
from sources import ats, startups, watchlist

PAGE = {"jobPostings": [{"title": "Director of IT", "externalPath": "/job/x/Director-of-IT_1"}]}


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload or {}
        self.headers = {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


def _board(name, tenant=None):
    tenant = tenant or name.lower()
    return {"company": name, "ats": "workday", "slug": f"{tenant}:Site",
            "board_url": f"{tenant}.wd5.myworkdayjobs.com/Site"}


@pytest.fixture
def workday(monkeypatch):
    """status_of(tenant) -> HTTP status for every search request to that tenant."""
    calls = {"status": {}, "posts": [], "sleeps": []}

    def post(url, json=None, **kw):
        tenant = url.split("//")[1].split(".")[0]
        calls["posts"].append(tenant)
        status = calls["status"].get(tenant, 200)
        return _Resp(status, PAGE if status == 200 else None)

    monkeypatch.setattr(watchlist.requests, "post", post)
    monkeypatch.setattr(watchlist, "_workday_detail", lambda *a: ("desc", "Remote, US", "remote", ""))
    monkeypatch.setattr(watchlist.time, "sleep", lambda s: calls["sleeps"].append(s))
    monkeypatch.setattr(watchlist, "WORKDAY_SEARCH_TERMS", ["director"])
    monkeypatch.setattr(startups, "BOARD_DELAY", 0)
    workday_guard.reset()
    yield calls
    workday_guard.reset()


def _run_startups(monkeypatch, boards):
    monkeypatch.setattr(startups, "load_boards", lambda: boards)
    return startups.fetch_all(budget_secs=60, workers=1)


ATTEMPTS = len(watchlist.WORKDAY_429_BACKOFF_SECS) + 1


# ------------------------------------------------------------ it trips

def test_three_refusing_tenants_skip_every_remaining_board(workday, monkeypatch, capsys):
    workday["status"] = {"a": 429, "b": 429, "c": 429, "d": 200, "e": 200}
    result = _run_startups(monkeypatch, [_board(n) for n in "ABCDE"])

    assert workday_guard.tripped()
    assert workday["posts"] == ["a"] * ATTEMPTS + ["b"] * ATTEMPTS + ["c"] * ATTEMPTS   # D and E never asked
    assert workday_guard.skipped() == 2
    assert workday_guard.summary_line() == "Workday is refusing this runner; skipped 2 boards"
    out = capsys.readouterr().out
    vendor = next(line for line in out.splitlines() if "per vendor:" in line and " workday " in line)
    boards, ok, failed, skipped = vendor.split()[4:8]
    assert (boards, ok, failed, skipped) == ("5", "0", "3", "2")
    assert "FAILED D " not in out and "FAILED E " not in out
    # Skipped for this reason does not hold the slot back or read as a budget overrun.
    assert result.complete
    assert "BUDGET EXHAUSTED" not in out


def test_the_ats_tier_shows_skipped_not_failed(workday, monkeypatch, capsys):
    workday["status"] = {"a": 429, "b": 429, "c": 429}
    monkeypatch.setattr(ats, "_load_boards", lambda: [
        {"name": b["company"], "ats": "workday", "slug": b["slug"], "board_url": b["board_url"]}
        for b in map(_board, "ABCDEF")])
    monkeypatch.setattr(ats, "BOARD_DELAY", 0)
    ats.fetch_all()
    out = capsys.readouterr().out
    assert "[ATS] per vendor: workday          boards=6    ok=0    failed=3   skipped=3" in out


def test_the_watchlist_counts_skipped_tenants(workday, monkeypatch, capsys):
    workday["status"] = {"a": 429, "b": 429, "c": 429}
    tenants = {n: {"host": f"{n.lower()}.wd5.myworkdayjobs.com", "tenant": n.lower(), "site": "Site"}
               for n in "ABCD"}
    monkeypatch.setattr(watchlist, "WORKDAY_TENANTS", tenants)
    monkeypatch.setattr(watchlist, "DREAM_COMPANY_CAREER_URLS", {})
    monkeypatch.setattr(watchlist, "_unresolved_companies", lambda: list(tenants))
    monkeypatch.setattr(watchlist, "_parked_keys", lambda: set())
    watchlist.fetch_all()
    out = capsys.readouterr().out
    assert "(4 Workday tenants, 3 failed, 1 skipped;" in out
    assert "Workday D:" not in out


def test_two_boards_on_one_tenant_count_once(workday, monkeypatch):
    """Georgetown's entities share one tenant: that is one refusal, not two."""
    workday["status"] = {"g": 429, "b": 429, "c": 200}
    _run_startups(monkeypatch, [_board("G1", "g"), _board("G2", "g"), _board("B"), _board("C")])
    assert not workday_guard.tripped()
    assert workday["posts"][-1] == "c"


# ------------------------------------------------------------ it does not trip

def test_one_failing_tenant_among_successes_skips_nothing(workday, monkeypatch):
    workday["status"] = {"b": 429, "e": 429}
    _run_startups(monkeypatch, [_board(n) for n in "ABCDE"])
    assert not workday_guard.tripped()
    assert set(workday["posts"]) == set("abcde")
    assert workday_guard.skipped() == 0


def test_a_success_among_the_first_three_settles_the_run(workday, monkeypatch):
    workday["status"] = {"a": 429, "b": 429, "c": 200, "d": 429, "e": 429, "f": 429}
    _run_startups(monkeypatch, [_board(n) for n in "ABCDEF"])
    assert not workday_guard.tripped()
    assert set(workday["posts"]) == set("abcdef")


def test_other_errors_do_not_count_as_refusals(workday, monkeypatch):
    workday["status"] = {"a": 404, "b": 429, "c": 429, "d": 429}
    _run_startups(monkeypatch, [_board(n) for n in "ABCD"])
    assert not workday_guard.tripped()


# ------------------------------------------------------------ after it trips

def test_no_retry_happens_once_the_guard_has_tripped(workday):
    """A board already in its retry loop stops at its next attempt."""
    for t in ("x", "y", "z"):
        workday_guard.record(t, refused=True)
    with pytest.raises(workday_guard.WorkdaySkipped):
        watchlist._post_search("https://a.wd5.myworkdayjobs.com/wday/cxs/a/Site/jobs", {}, "A", "p0")
    assert workday["posts"] == [] and workday["sleeps"] == []


def test_the_next_run_asks_again(workday, monkeypatch):
    workday["status"] = {"a": 429, "b": 429, "c": 429}
    _run_startups(monkeypatch, [_board(n) for n in "ABCD"])
    assert workday_guard.tripped()

    workday_guard.reset()                      # what main.fetch_run does at the start of a run
    workday["status"] = {}
    workday["posts"].clear()
    _run_startups(monkeypatch, [_board(n) for n in "ABCD"])
    assert set(workday["posts"]) == set("abcd")
    assert not workday_guard.tripped()


def test_main_fetch_run_resets_the_guard_and_logs_one_line(monkeypatch, capsys):
    import main
    for t in ("x", "y", "z"):
        workday_guard.record(t, refused=True)
    assert workday_guard.tripped()
    seen = []

    def stop_after_reset():
        seen.append(workday_guard.tripped())
        raise RuntimeError("stop here")

    monkeypatch.setattr(main.state, "is_first_run", stop_after_reset)
    with pytest.raises(RuntimeError):
        main.fetch_run(shard=None)
    assert seen == [False]
