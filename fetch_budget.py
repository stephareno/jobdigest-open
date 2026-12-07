# fetch_budget.py — the daily ceiling on model calls in fetch runs (REV-06)
#
# scoring.max_calls_per_run caps one fetch run; scoring.max_calls_per_day caps
# the day. Fetch runs three times a day, and Bespoke extraction makes model
# calls too, so a flooded queue (a big new company list, a lost seen file)
# could otherwise cost many times the usual figure in a day.
#
# The tally lives in fetch_budget.json, written by fetch runs only (AGENTS.md
# rule 9; daily.yml reads it for the banner and never writes it). One entry
# per local day in delivery.timezone, so the count resets at local midnight:
#
#   {"days": {"2026-11-09": {"scoring_calls": 412, "extractions": 37,
#                            "ceiling": 600, "held": 25, "reached": true}}}
#
# REV-07: "linkedin_runs" keeps the LinkedIn page counts of the last
# LINKEDIN_RUNS_KEPT fetch runs ({"day", "fetched", "blocked", "login_wall", "empty",
# "error", "kept", "unavailable"}), for doctor's blocked check. (CUT-01: the
# digest's weekly "could not be read" line now counts Disqualified rows in
# skip_state.json, not these pre-dedup counts.)
#
# scoring_calls counts API calls (a malformed reply's retry included);
# extractions counts Bespoke extraction calls. Both count toward the ceiling.
# When the day's total reaches it, the rest of the gate-passing postings are
# held unseen for a later run (dream companies scored first, as with the
# per-run cap) and Bespoke leaves its remaining pages for the next pass.

import json
from datetime import datetime, timedelta, timezone
import os

import profile_loader
from state import write_json_atomic

BUDGET_FILE = "fetch_budget.json"
KEEP_DAYS = 14
LINKEDIN_RUNS_KEPT = 30
# PUB-25: Workday's answer to the fetch runs (fetch_on github). The digest and
# doctor flag it once every run for REFUSED_HOURS (and at least
# REFUSED_MIN_RUNS runs) was refused.
WORKDAY_RUNS_KEPT = 60
WORKDAY_REFUSED_HOURS = 48
WORKDAY_REFUSED_MIN_RUNS = 3
WORKDAY_TYPICAL_RUNS = 6
FETCH_RUNS_PER_DAY = 3          # fetch.yml's three runs a day (trigger.FETCH_RUNS)

# This run's Bespoke extraction calls, added by sources/bespoke.py before
# scoring starts; main.fetch_run records them with the scoring calls.
RUN = {"extractions": 0}


def reset_run():
    RUN["extractions"] = 0


def today():
    return profile_loader.local_today().isoformat()


def ceiling():
    return profile_loader.active()["scoring"]["max_calls_per_day"]


def load(path=None):
    path = path or BUDGET_FILE
    if not os.path.exists(path):
        return {"days": {}, "linkedin_runs": [], "workday_runs": []}
    with open(path) as fh:
        data = json.load(fh)
    return {"days": dict(data.get("days") or {}), "linkedin_runs": list(data.get("linkedin_runs") or []),
            "workday_runs": list(data.get("workday_runs") or [])}


def _day(data, day):
    entry = data["days"].get(day) or {}
    return {"scoring_calls": int(entry.get("scoring_calls", 0)), "extractions": int(entry.get("extractions", 0)),
            "ceiling": entry.get("ceiling"), "held": int(entry.get("held", 0)),
            "reached": bool(entry.get("reached", False))}


def used_today(path=None):
    """Model calls already recorded today, plus this run's extractions so far."""
    entry = _day(load(path), today())
    return entry["scoring_calls"] + entry["extractions"] + RUN["extractions"]


def remaining_today(path=None):
    """Calls left under scoring.max_calls_per_day today (never below 0)."""
    return max(0, ceiling() - used_today(path))


def record(scoring_calls, extractions, held_by_ceiling, path=None):
    """Add this run's calls to today's entry and keep the last KEEP_DAYS days.
    held_by_ceiling > 0 marks the day as having reached the ceiling."""
    path = path or BUDGET_FILE
    data = load(path)
    day = today()
    entry = _day(data, day)
    entry["scoring_calls"] += scoring_calls
    entry["extractions"] += extractions
    entry["ceiling"] = ceiling()
    if held_by_ceiling:
        entry.update(held=held_by_ceiling, reached=True)
    data["days"][day] = entry
    for old in sorted(data["days"])[:-KEEP_DAYS]:
        del data["days"][old]
    write_json_atomic(path, data, indent=2)
    return entry


def ceiling_events(path=None):
    """[(day, held, ceiling)] for every recorded day that reached the ceiling,
    oldest first. Read only: the digest's banner uses it."""
    data = load(path)
    out = []
    for day in sorted(data["days"]):
        entry = _day(data, day)
        if entry["reached"] and entry["held"]:
            out.append((day, entry["held"], entry["ceiling"]))
    return out


def banner_line(day, held, limit):
    return (f"{held} posting{'s' if held != 1 else ''} {'are' if held != 1 else 'is'} waiting; "
            f"the daily scoring ceiling ({limit}) was reached on {day}")


# --- LinkedIn page counts (REV-07) ---------------------------------------------

def record_linkedin(counts, path=None):
    """Append one fetch run's LinkedIn page counts (sources/linkedin_email.py's
    commit, after the queue is written)."""
    path = path or BUDGET_FILE
    data = load(path)
    data["linkedin_runs"].append({"day": today(), **{k: int(v) for k, v in counts.items()}})
    data["linkedin_runs"] = data["linkedin_runs"][-LINKEDIN_RUNS_KEPT:]
    write_json_atomic(path, data, indent=2)


def linkedin_blocked_share(runs=3, path=None):
    """(failed pages, pages tried, runs counted) over the last `runs` LinkedIn
    runs that tried any page. Failed = blocked + login wall + empty + error."""
    recent = [r for r in load(path)["linkedin_runs"] if _tried(r)][-runs:]
    failed = sum(r.get(k, 0) for r in recent for k in ("blocked", "login_wall", "empty", "error"))
    return failed, sum(_tried(r) for r in recent), len(recent)


def _tried(run):
    return sum(run.get(k, 0) for k in ("fetched", "blocked", "login_wall", "empty", "error"))


def linkedin_unavailable_since(day, path=None):
    """LinkedIn jobs recorded as unavailable on or after `day` (ISO date)."""
    return sum(r.get("unavailable", 0) for r in load(path)["linkedin_runs"] if r.get("day", "") >= day)


# --- Workday (PUB-25) --------------------------------------------------------------
#
#   "workday_runs": [{"at": ISO UTC, "mode": "github", "refused": bool,
#                     "skipped": int, "passed_gate": int}      # fetched here
#                  | {"at": ISO UTC, "mode": "computer", "batches": int,
#                     "newest": ISO UTC or null}]              # read from the inbox

def _append_workday(entry, now, path):
    path = path or BUDGET_FILE
    data = load(path)
    at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    data["workday_runs"].append({"at": at.isoformat(), **entry})
    data["workday_runs"] = data["workday_runs"][-WORKDAY_RUNS_KEPT:]
    write_json_atomic(path, data, indent=2)


def record_workday(refused, skipped, passed_gate, now=None, path=None):
    """fetch_on github: one fetch run's Workday outcome. refused: workday_guard
    tripped; skipped: boards skipped for it; passed_gate: new Workday postings
    the run kept past the title gate. Only runs that asked Workday are recorded."""
    _append_workday({"mode": "github", "refused": bool(refused), "skipped": int(skipped),
                     "passed_gate": int(passed_gate)}, now, path)


def record_workday_inbox(batches, newest, now=None, path=None):
    """fetch_on computer: one fetch run's read of state/workday_inbox/ (files
    found, and when the newest was collected: a UTC datetime or None)."""
    _append_workday({"mode": "computer", "batches": int(batches),
                     "newest": newest.replace(tzinfo=timezone.utc).isoformat() if newest else None}, now, path)


def _at(text):
    t = datetime.fromisoformat(text)
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def workday_refused(now=None, path=None):
    """fetch_on github. None, or {since, runs, boards, per_week} once every
    run for WORKDAY_REFUSED_HOURS (and at least WORKDAY_REFUSED_MIN_RUNS of
    them) was refused. since: the streak's first refused run (UTC);
    boards: Workday boards the latest run could not check; per_week: new
    Workday postings a week that passed the title gate when Workday last
    answered (the mean of the last WORKDAY_TYPICAL_RUNS such runs times
    FETCH_RUNS_PER_DAY * 7), or None if it never has."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    runs = [r for r in load(path)["workday_runs"] if r.get("mode", "github") == "github"]
    streak = []
    for r in reversed(runs):
        if not r.get("refused"):
            break
        streak.append(r)
    if len(streak) < WORKDAY_REFUSED_MIN_RUNS:
        return None
    since = _at(streak[-1]["at"])
    if now - since < timedelta(hours=WORKDAY_REFUSED_HOURS):
        return None
    answered = [r for r in runs if not r.get("refused")][-WORKDAY_TYPICAL_RUNS:]
    import workday_guard
    per_run = sum(r.get("passed_gate", 0) for r in answered) / len(answered) if answered else None
    return {"since": since, "runs": len(streak),
            "boards": int(streak[0].get("skipped", 0)) + workday_guard.PROBE_TENANTS,
            "per_week": round(per_run * FETCH_RUNS_PER_DAY * 7) if per_run is not None else None}


def workday_inbox_stale(now=None, path=None):
    """fetch_on computer. None, or {since, never} once no batch from the
    computer has been collected for WORKDAY_REFUSED_HOURS. since: when the
    newest batch was collected, or (never=True) the first fetch run that
    looked for one."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    runs = [r for r in load(path)["workday_runs"] if r.get("mode") == "computer"]
    if not runs:
        return None
    newest = [_at(r["newest"]) for r in runs if r.get("newest")]
    since, never = (max(newest), False) if newest else (_at(runs[0]["at"]), True)
    if now - since < timedelta(hours=WORKDAY_REFUSED_HOURS):
        return None
    return {"since": since, "never": never}


# --- source errors by run, for the weekly summary (DEL-12 follow-up) -------------

LINKEDIN_FAILURE_KEYS = ("blocked", "login_wall", "empty", "error")


def source_error_runs(start, end, path=None, tz=None):
    """Fetch runs dated start..end (dates, inclusive) that logged a source
    error, by source: {"LinkedIn": [{"day", "failed", "unavailable"}, ...],
    "Workday": [{"day", "skipped"}, ...]}, each list oldest first. A LinkedIn
    run counts when any page failed (blocked, login wall, empty, error); a
    Workday run when fetch_on github and Workday refused it. Sources with no
    such run are absent. tz: a tzinfo for Workday's UTC stamps (default the
    profile's delivery.timezone)."""
    from zoneinfo import ZoneInfo
    import profile_loader
    data = load(path)
    lo, hi = start.isoformat(), end.isoformat()
    out = {}
    linkedin = [{"day": r["day"], "failed": sum(r.get(k, 0) for k in LINKEDIN_FAILURE_KEYS),
                 "unavailable": r.get("unavailable", 0)}
                for r in data["linkedin_runs"]
                if lo <= r.get("day", "") <= hi and any(r.get(k, 0) for k in LINKEDIN_FAILURE_KEYS)]
    if linkedin:
        out["LinkedIn"] = sorted(linkedin, key=lambda r: r["day"])
    tz = tz or ZoneInfo(profile_loader.active()["delivery"]["timezone"])
    workday = []
    for r in data["workday_runs"]:
        if r.get("mode") != "github" or not r.get("refused"):
            continue
        day = _at(r["at"]).astimezone(tz).date().isoformat()
        if lo <= day <= hi:
            workday.append({"day": day, "skipped": r.get("skipped", 0)})
    if workday:
        out["Workday"] = sorted(workday, key=lambda r: r["day"])
    return out
