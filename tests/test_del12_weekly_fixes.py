"""DEL-12 follow-up: the weekly summary's six fixes (Dec 2026).

1. Source errors by source and day, from fetch_budget.json's per-run counts,
   failed fetch runs and alert-only emails; never a zero when alerts went out.
2. A plain delivery line: digests sent of scheduled, how many after noon.
3. An application email dates its row's application, so a row the Sheet got
   after the week ended still counts in the week it was applied for.
4. One application logged on two rows is counted once.
5. "Hiring activity this week": assessments, scheduling, interviews and
   correspondence, from the status-email activity log.
6. "Closed by company": out of Interviewing and Rejected, its own line.
No network access.
"""

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

import config
import fetch_budget
import state
import weekly_summary as ws
from sources import status_email as se


# Self-contained (no import of another test module), so the public export,
# which drops tests that reach maintainer-only code, ships this file.
def _dated(company, status, status_date="", applied_date="", first_seen="2026-09-20",
           score="", source="LinkedIn", title="Director, IT"):
    return {"Company": company, "Job Title": title, "Status": status, "Score": score,
            "Source": source, "Notes": "", "Status Date": status_date,
            "Applied Date": applied_date, "Date First Seen": first_seen}


def _never(_):
    raise AssertionError("Claude must not be called")


def _section(text, heading):
    """The lines of one section, from its heading to the next blank line."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(heading))
    end = next((i for i in range(start, len(lines)) if not lines[i].strip()), len(lines))
    return lines[start:end]

RUN = date(2026, 12, 5)                     # reports Sat 28 Nov – Fri 4 Dec
START, END = date(2026, 11, 28), date(2026, 12, 4)
ET = ZoneInfo("America/New_York")
DELIVERY = {"timezone": "America/New_York", "digest_days": ["Sunday", "Monday", "Tuesday",
                                                            "Wednesday", "Thursday", "Friday"]}


def _at(day, hh, mm=0):
    return datetime(2026, int(day[:2]), int(day[3:]), hh, mm, tzinfo=ET)


# --- 1. source errors ----------------------------------------------------------

def _linkedin(day, blocked, unavailable=0, fetched=10):
    return {"day": day, "fetched": fetched, "blocked": blocked, "login_wall": 0, "empty": 0,
            "error": 0, "kept": 0, "unavailable": unavailable}


def test_linkedin_runs_with_failed_pages_are_listed_by_run_and_day(tmp_path):
    path = tmp_path / "fetch_budget.json"
    path.write_text(json.dumps({"days": {}, "workday_runs": [], "linkedin_runs": [
        _linkedin("2026-11-27", 9),                    # before the week
        _linkedin("2026-12-01", 4, unavailable=2),
        _linkedin("2026-12-02", 0),                    # no failed page: not an error run
        _linkedin("2026-12-02", 3, unavailable=1),
        _linkedin("2026-12-03", 5)]}))
    runs = fetch_budget.source_error_runs(START, END, path=str(path), tz=ET)
    assert [r["day"] for r in runs["LinkedIn"]] == ["2026-12-01", "2026-12-02", "2026-12-03"]
    lines = ws.source_error_lines(runs)
    assert lines == ['LinkedIn: errors on 3 runs, Dec 1 to Dec 3 (12 pages blocked or unreadable; '
                     '3 jobs moved to Disqualified as "LinkedIn page unavailable").']


def test_workday_refusals_count_only_on_the_github_path(tmp_path):
    path = tmp_path / "fetch_budget.json"
    path.write_text(json.dumps({"days": {}, "linkedin_runs": [], "workday_runs": [
        {"at": "2026-12-02T09:20:00+00:00", "mode": "github", "refused": True, "skipped": 40, "passed_gate": 0},
        {"at": "2026-12-02T17:20:00+00:00", "mode": "github", "refused": False, "skipped": 0, "passed_gate": 2},
        {"at": "2026-12-03T11:09:00+00:00", "mode": "computer", "batches": 0, "newest": None}]}))
    runs = fetch_budget.source_error_runs(START, END, path=str(path), tz=ET)
    assert list(runs) == ["Workday"] and runs["Workday"] == [{"day": "2026-12-02", "skipped": 40}]


def test_the_summary_lists_errors_and_never_shows_a_zero():
    errors = {"LinkedIn": [{"day": "2026-12-01", "failed": 4, "unavailable": 0}]}
    text = ws.build_summary([], RUN, source_errors=errors, failed_run_days=["2026-12-02"],
                            alert_days=["2026-12-02"], delivery=DELIVERY, read_declines=_never)
    block = _section(text, "Delivery")
    assert block[2:] == ["Source errors:",
                         "  LinkedIn: errors on 1 run, Dec 1 (4 pages blocked or unreadable).",
                         "  Fetch runs: 1 run failed, Dec 2.",
                         "  Alert emails: 1 sent with no postings (fetch runs or Sheet write failed), Dec 2."]
    clean = ws.build_summary([], RUN, delivery=DELIVERY, read_declines=_never)
    assert "No source errors." in clean and " 0 " not in _section(clean, "Delivery")[2]


def test_failed_fetch_runs_are_kept_by_day_across_the_weekly_reset(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state.mark_fetch_runs_reported([{"run_id": 7, "started_at": "2026-12-02T03:00:00Z"}])
    state.mark_workday_notice_reported("2026-12-01T00:00:w0")
    state.reset_skip_stats()
    # 03:00 UTC on 2 Dec is still 1 Dec in the test profile's America/Chicago.
    assert state.failed_fetch_run_days(START, END) == ["2026-12-01"]
    assert state.workday_notice_due("2026-12-01T00:00:w0") is False      # no longer dropped by the reset


# --- 2. delivery line ------------------------------------------------------------

def test_delivery_line_counts_sent_of_scheduled_and_after_noon():
    digests = [_at("11-29", 11, 20), _at("11-30", 15, 20), _at("12-01", 23, 36), _at("12-02", 12, 48),
               _at("12-03", 8, 1), _at("12-03", 14, 0),            # a second email that day: first one counts
               _at("12-04", 8, 1)]
    line = ws.delivery_line(START, END, digests, DELIVERY)
    assert line == ("Digests sent: 6 of 6 scheduled. 3 arrived after noon Eastern "
                    "(Nov 30 3:20 PM, Dec 1 11:36 PM, Dec 2 12:48 PM).")


def test_delivery_line_without_send_times_says_so():
    line = ws.delivery_line(START, END, None, DELIVERY, fallback_sent=5)
    assert line == "Digests sent: 5 of 6 scheduled. Arrival times could not be read this week."
    assert ws.zone_name("Europe/Berlin") == "local time"


# --- 3 and 4. applications -------------------------------------------------------

def _activity(row, company, title, day, kind="application"):
    return {"day": day, "activity": kind, "row": row, "rows": [row], "company": company, "title": title}


def test_an_application_email_dates_a_row_written_after_the_week():
    rows = [_dated("Rockefeller Foundation", "New", first_seen="2026-12-04", score=10,
                   title="Chief Technology Officer"),
            _dated("The Rockefeller Foundation", "Applied", status_date="2026-12-06", first_seen="2026-12-06",
                   source="Startup", title="Chief Technology Officer")]
    act = [_activity(3, "The Rockefeller Foundation", "Chief Technology Officer", "2026-12-04")]
    text = ws.build_summary(rows, RUN, activity=act, delivery=DELIVERY, read_declines=_never)
    assert _section(text, "Applied this week")[:2] == [
        "Applied this week: 1", "  The Rockefeller Foundation, Chief Technology Officer (no score)"]
    # ... and the next week does not count it again on its Status Date.
    later = ws.build_summary(rows, date(2026, 12, 12), activity=act, delivery=DELIVERY, read_declines=_never)
    assert _section(later, "Applied this week")[0] == "Applied this week: 0"


def test_an_activity_entry_whose_row_moved_is_ignored():
    rows = [_dated("Someone Else", "Applied", status_date="2026-10-01")]
    act = [_activity(2, "Rockefeller Foundation", "CTO", "2026-12-04")]
    text = ws.build_summary(rows, RUN, activity=act, delivery=DELIVERY, read_declines=_never)
    assert _section(text, "Applied this week")[0] == "Applied this week: 0"


def test_one_application_on_two_rows_is_counted_once():
    rows = [_dated("Osmo", "Applied", status_date="2026-12-02", first_seen="2026-08-14", score=6,
                   title="Head of IT"),
            _dated("Osmo", "Applied", status_date="2026-12-02", first_seen="2026-12-01", score=7,
                   title="Head of IT & Security", source="Startup"),
            _dated("Osmo", "Applied", status_date="2026-12-03", title="Head of Data")]   # another role
    text = ws.build_summary(rows, RUN, delivery=DELIVERY, read_declines=_never)
    assert _section(text, "Applied this week")[:3] == [   # the maintainer's legend may follow
        "Applied this week: 2", "  Osmo, Head of IT & Security (7)", "  Osmo, Head of Data (no score)"]
    look = _section(text, "Needs a look")
    assert any('row 3 "Head of IT & Security" at Osmo and row 2 "Head of IT"' in line for line in look)


def test_one_application_dated_two_ways_in_the_week_is_still_one():
    """A row set by hand is dated when it was set; the confirmation email when
    it came. Both in the week: one application."""
    rows = [_dated("Osmo", "Applied", status_date="2026-12-02", title="Head of IT", score=6),
            _dated("Osmo", "Applied", status_date="2026-12-02", title="Head of IT & Security", score=7)]
    act = [_activity(3, "Osmo", "Head of IT & Security", "2026-12-01")]
    applied = _section(ws.build_summary(rows, RUN, activity=act, delivery=DELIVERY), "Applied this week")
    assert applied[:2] == ["Applied this week: 1", "  Osmo, Head of IT & Security (7)"]


def test_a_rejection_email_is_not_hiring_activity():
    rows = [{"row": 742, "company": "Acme", "title": "CDIO", "status": "Applied", "first_seen": ""}]
    reply = ('{"status": "Rejected", "row": 742, "activity": "correspondence", "confidence": "high", '
             '"reason": "moving forward with other candidates"}')
    result = se.parse_response(reply, [{"row": rows[0], "rows": rows}])
    assert se.activity_entry(result, {"date": "Tue, 01 Dec 2026 10:00:00 -0500"}) is None


# --- 5. hiring activity ----------------------------------------------------------

def test_hiring_activity_lists_assessments_scheduling_and_correspondence():
    rows = [_dated("GreenWaste", "Interviewing", status_date="2026-10-20",
                   title="Senior Vice President, Information Technology"),
            _dated("Front", "Applied", status_date="2026-10-01", title="Director of IT")]
    act = [_activity(2, "GreenWaste", "SVP IT", "2026-11-29", "scheduling"),
           _activity(2, "GreenWaste", "SVP IT", "2026-12-01", "assessment"),
           _activity(2, "GreenWaste", "SVP IT", "2026-12-02", "scheduling"),
           _activity(3, "Front", "Director of IT", "2026-12-03", "correspondence")]
    text = ws.build_summary(rows, RUN, activity=act, delivery=DELIVERY, read_declines=_never)
    assert _section(text, "Hiring activity this week") == [
        "Hiring activity this week: 2 roles",
        "  Front, Director of IT: correspondence (Dec 3)",
        "  GreenWaste, Senior Vice President, Information Technology: assessment (Dec 1); "
        "scheduling, 2 emails (Nov 29 to Dec 2)"]


def test_status_tracking_off_still_renders_a_summary():
    """A public user with status tracking off: no activity log, no Sent Mail
    times; every section still renders."""
    text = ws.build_summary([_dated("A", "Applied", status_date="2026-12-01")], RUN, skip_stats=(0, 6),
                            activity=None, digests=None, delivery=DELIVERY, read_declines=_never)
    assert "Digests sent: 6 of 6 scheduled. Arrival times could not be read this week." in text
    assert "No source errors." in text and "Applied this week: 1" in text
    assert "Status tracking is off" in text


def test_activity_entries_from_replies():
    rows = [{"row": 280, "company": "GreenWaste", "title": "SVP IT", "status": "Interviewing", "first_seen": ""}]
    jobs = [{"row": rows[0], "rows": rows}]
    fields = {"date": "Tue, 01 Dec 2026 23:30:00 -0500"}
    reply = '{"status": "none", "row": 280, "activity": "assessment", "confidence": "medium", "reason": "Hogan"}'
    entry = se.activity_entry(se.parse_response(reply, jobs), fields)
    assert entry == {"day": "2026-12-01", "activity": "assessment", "row": 280, "rows": [280],
                     "company": "GreenWaste", "title": "SVP IT"}
    old = '{"status": "Applied", "row": 280, "confidence": "high", "reason": "received"}'   # no activity
    assert se.activity_entry(se.parse_response(old, jobs), fields)["activity"] == "application"
    low = '{"status": "none", "row": 280, "activity": "scheduling", "confidence": "low", "reason": "?"}'
    assert se.activity_entry(se.parse_response(low, jobs), fields) is None
    with pytest.raises(ValueError):
        se.parse_response('{"status": "none", "row": null, "activity": "party", "confidence": "high"}', jobs)


def test_activity_log_merges_prunes_and_filters_by_week(tmp_path):
    path = tmp_path / "activity_log.json"
    se.save_activity_log({"a": _activity(2, "X", "T", "2026-10-01"), "b": _activity(3, "Y", "T", "2026-12-01")},
                         today=date(2026, 12, 5), path=path)
    assert set(json.loads(path.read_text())) == {"b"}                       # older than 35 days
    found = se.activity_between(START, END, path=path,
                                entries={"c": _activity(4, "Z", "T", "2026-12-03")})
    assert [e["row"] for e in found] == [3, 4]


# --- 6. closed by company --------------------------------------------------------

def test_closed_by_company_is_its_own_pipeline_line():
    rows = [_dated("Front", config.STATUS_CLOSED_BY_COMPANY, status_date="2026-12-07",
                   title="Director of IT, Corporate Security & Infrastructure"),
            _dated("GreenWaste", "Interviewing", status_date="2026-10-20", title="SVP IT"),
            _dated("Gone", "Rejected", status_date="2026-10-02")]
    text = ws.build_summary(rows, RUN, delivery=DELIVERY, read_declines=_never)
    assert _section(text, "Pipeline to date") == [
        "Pipeline to date", "  Interviewing: 1", "    GreenWaste, SVP IT",
        "  Closed by company: 1", "    Front, Director of IT, Corporate Security & Infrastructure",
        "  Rejected to date: 1 (latest: Gone)"]


def test_status_tracking_never_overwrites_closed_by_company():
    assert se._RANK.get(config.STATUS_CLOSED_BY_COMPANY, 99) == 99   # terminal, like Declined and Closed
