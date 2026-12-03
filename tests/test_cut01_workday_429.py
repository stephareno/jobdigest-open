"""CUT-01: a Workday 429 is retried, honouring Retry-After (capped), else a
fixed backoff; any other error still fails the board at once. skip_link leaves
a posting out without loading its detail page. No network access."""

import os
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.setdefault("GMAIL_ADDRESS", "test@example.com")
os.environ.setdefault("GMAIL_APP_PASSWORD", "x")

import pytest
import requests

from sources import ats, watchlist

BOARD = ("Acme", "workday", "acme:Careers", "acme.wd5.myworkdayjobs.com/Careers")
PAGE = {"jobPostings": [{"title": "Director of IT", "externalPath": "/job/x/Director-of-IT_1"}]}


class _Resp:
    def __init__(self, status, payload=None, headers=None):
        self.status_code = status
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error", response=self)


@pytest.fixture
def workday(monkeypatch):
    """Serve `responses` in order to the search requests; record sleeps and detail loads."""
    calls = {"responses": [], "posts": 0, "sleeps": [], "details": 0}

    def post(url, json=None, **kw):
        calls["posts"] += 1
        return calls["responses"].pop(0) if calls["responses"] else _Resp(200, {"jobPostings": []})

    def detail(*a):
        calls["details"] += 1
        return "desc", "Remote, US", "remote", ""

    monkeypatch.setattr(watchlist.requests, "post", post)
    monkeypatch.setattr(watchlist, "_workday_detail", detail)
    monkeypatch.setattr(watchlist.time, "sleep", lambda s: calls["sleeps"].append(s))
    monkeypatch.setattr(watchlist, "WORKDAY_SEARCH_TERMS", ["director"])
    return calls


def _retry_sleeps(calls):
    """Sleeps the 429 handling asked for (the fetch's own 0.2 s courtesy pauses aside)."""
    return [s for s in calls["sleeps"] if s not in (0.2, 0.3)]


def test_a_429_with_retry_after_waits_that_long_then_succeeds(workday, capsys):
    workday["responses"] = [_Resp(429, headers={"Retry-After": "7"}), _Resp(200, PAGE)]
    result = ats.fetch_one_board(*BOARD, source="startups")
    assert result.error is None
    assert [j["title"] for j in result] == ["Director of IT"]
    assert _retry_sleeps(workday) == [7]
    assert "Retry-After 7" in capsys.readouterr().out


def test_a_retry_after_http_date_is_read_as_seconds(workday):
    when = datetime.now(timezone.utc) + timedelta(seconds=12)
    workday["responses"] = [_Resp(429, headers={"Retry-After": format_datetime(when, usegmt=True)}),
                            _Resp(200, PAGE)]
    result = ats.fetch_one_board(*BOARD, source="startups")
    assert result.error is None
    [wait] = _retry_sleeps(workday)
    assert 9 <= wait <= 12


def test_a_long_retry_after_is_capped(workday):
    workday["responses"] = [_Resp(429, headers={"Retry-After": "3600"}), _Resp(200, PAGE)]
    assert ats.fetch_one_board(*BOARD, source="startups").error is None
    assert _retry_sleeps(workday) == [watchlist.WORKDAY_RETRY_AFTER_MAX_SECS]


def test_a_429_without_retry_after_backs_off_then_succeeds(workday, capsys):
    workday["responses"] = [_Resp(429), _Resp(429), _Resp(200, PAGE)]
    result = ats.fetch_one_board(*BOARD, source="startups")
    assert result.error is None
    assert _retry_sleeps(workday) == list(watchlist.WORKDAY_429_BACKOFF_SECS)
    assert "no Retry-After" in capsys.readouterr().out


def test_a_429_that_never_clears_fails_the_board_without_raising(workday):
    workday["responses"] = [_Resp(429)] * 5
    result = ats.fetch_one_board(*BOARD, source="startups")
    assert result.error is not None and ats.error_kind(result.error) == "429"
    assert list(result) == []
    assert workday["posts"] == len(watchlist.WORKDAY_429_BACKOFF_SECS) + 1


def test_other_errors_are_not_retried(workday):
    workday["responses"] = [_Resp(503), _Resp(200, PAGE)]
    result = ats.fetch_one_board(*BOARD, source="startups")
    assert ats.error_kind(result.error) == "503"
    assert workday["posts"] == 1 and _retry_sleeps(workday) == []


def test_skip_link_leaves_a_posting_out_without_its_detail_page(workday):
    workday["responses"] = [_Resp(200, PAGE)]
    skipped = []
    result = ats.fetch_one_board(*BOARD, source="startups", skip_link=lambda url: skipped.append(url) or True)
    assert result.error is None and list(result) == []
    assert result.postings == 1
    assert workday["details"] == 0
    assert skipped == ["https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/x/Director-of-IT_1"]
