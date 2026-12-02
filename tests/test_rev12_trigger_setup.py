"""REV-12: on-time delivery through `python main.py trigger-setup`.

Covers: the five jobs derived from the profile (digest at the delivery time
and days, fetch two hours before it then every eight hours, the weekly
summary on its day and time or Saturday an hour after the digest); the
by-clock fetch slots in UTC across daylight time; the dry run (no API calls);
create versus update in place, a duplicate title, the variable set after the
jobs and removed before them; a missing key named; doctor's external-trigger
check; the EXTERNAL_TRIGGER guard in each workflow. No network access.
"""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import doctor
import main
import profile_loader
import trigger

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
SUN_FRI = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
MINE = {"timezone": "America/New_York", "digest_time_local": "08:00", "digest_days": SUN_FRI,
        "weekly_summary_day": "Saturday", "weekly_summary_time_local": "09:00"}
KEYS = {"CRONJOB_API_KEY": "cj-secret-value", "GH_DISPATCH_TOKEN": "github_pat_secret_value"}


def _summary(jobs):
    return [(j["title"], j["workflow"], trigger._fmt(j["minutes"]), j["days"], j["tz"]) for j in jobs]


# --------------------------------------------------------------- schedule derivation

def test_jobs_for_the_maintainers_profile():
    import schedule
    every = list(schedule.CRON_DAYS)
    assert _summary(trigger.trigger_jobs(MINE)) == [
        ("JDA digest", "daily.yml", "08:00", SUN_FRI, "America/New_York"),
        ("JDA fetch 1", "fetch.yml", "06:00", every, "America/New_York"),
        ("JDA fetch 2", "fetch.yml", "14:00", every, "America/New_York"),
        ("JDA fetch 3", "fetch.yml", "22:00", every, "America/New_York"),
        ("JDA weekly", "weekly_summary.yml", "09:00", ["Saturday"], "America/New_York"),
    ]


def test_weekly_defaults_to_an_hour_after_the_digest():
    delivery = dict(MINE, digest_time_local="07:30")
    delivery.pop("weekly_summary_time_local")
    weekly = trigger.trigger_jobs(delivery)[-1]
    assert (weekly["days"], trigger._fmt(weekly["minutes"])) == (["Saturday"], "08:30")
    delivery["weekly_summary_day"] = None
    assert trigger.trigger_jobs(delivery)[-1]["days"] == ["Saturday"]


def test_fetch_times_wrap_past_midnight():
    assert [trigger._fmt(m) for m in trigger.fetch_minutes(dict(MINE, digest_time_local="01:00"))] == \
        ["23:00", "07:00", "15:00"]


def test_the_example_profile_derives_five_jobs():
    delivery = profile_loader.load(ROOT / "profile.example.yaml")["delivery"]
    jobs = trigger.trigger_jobs(delivery)
    assert [j["title"] for j in jobs] == ["JDA digest", "JDA fetch 1", "JDA fetch 2", "JDA fetch 3", "JDA weekly"]
    assert {j["tz"] for j in jobs} == {delivery["timezone"]}


@pytest.mark.parametrize("now, slots", [
    ("2026-12-02T15:00", [(11, 0), (19, 0), (3, 0)]),     # EST
    ("2026-07-02T15:00", [(10, 0), (18, 0), (2, 0)]),     # EDT
])
def test_by_clock_fetch_slots_follow_daylight_time(now, slots):
    assert trigger.fetch_slots_utc(MINE, datetime.fromisoformat(now)) == slots


def test_a_triggered_fetch_takes_the_daily_sources_on_the_first_run_only(pipeline, monkeypatch):
    monkeypatch.setattr(profile_loader, "active", lambda: {"delivery": MINE})
    enabled = main._enabled(main.DAILY_SOURCES)
    ss = {"shards": main.FETCH_CYCLE_SLOTS, "last_success": {}, "daily_sources": {n: "2026-12-01T11:01:00" for n in enabled}}
    # 06:00 EST = 11:00 UTC: the first fetch of the day, the daily sources are due.
    shard, daily, slot = main._pick_fetch_plan(ss, "auto", by_clock=True, now=datetime(2026, 12, 2, 11, 0))
    assert slot == (11, 0) and daily == enabled and shard % 3 == 0
    ss["daily_sources"] = {n: "2026-12-02T11:01:00" for n in enabled}
    for now, run in ((datetime(2026, 12, 2, 19, 0), 1), (datetime(2026, 12, 3, 3, 0), 2)):   # 14:00 and 22:00 EST
        shard, daily, _ = main._pick_fetch_plan(ss, "auto", by_clock=True, now=now)
        assert daily == [] and shard % 3 == run


from tests.test_rev02_failure_alert import pipeline  # noqa: E402,F401  (fixture)


# --------------------------------------------------------------- payload and dry run

def test_job_payload_is_the_documented_job_object():
    job = trigger.trigger_jobs(MINE)[0]
    p = trigger.job_payload(job, "owner/repo", "TOKEN")
    assert p["url"] == "https://api.github.com/repos/owner/repo/actions/workflows/daily.yml/dispatches"
    assert (p["enabled"], p["saveResponses"], p["requestMethod"]) == (True, True, 1)
    assert p["schedule"] == {"timezone": "America/New_York", "expiresAt": 0, "hours": [8], "minutes": [0],
                             "mdays": [-1], "months": [-1], "wdays": [0, 1, 2, 3, 4, 5]}
    assert p["extendedData"] == {"headers": {"Authorization": "Bearer TOKEN", "Accept": "application/vnd.github+json",
                                             "Content-Type": "application/json"},
                                 "body": '{"ref": "main", "inputs": {"scheduled": "true"}}'}
    assert trigger.job_payload(trigger.trigger_jobs(MINE)[1], "o/r", "T")["schedule"]["wdays"] == [-1]


def test_dry_run_prints_the_jobs_and_calls_nothing(monkeypatch, capsys):
    monkeypatch.setattr(trigger, "_api", lambda *a, **k: pytest.fail("no API call in a dry run"))
    monkeypatch.setattr(trigger, "_gh", lambda *a, **k: pytest.fail("no gh call in a dry run"))
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(profile_loader, "active", lambda: {"delivery": MINE})
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    assert trigger.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "nothing is sent" in out and "owner/repo" in out and "EXTERNAL_TRIGGER=true" in out
    assert "JDA digest   daily.yml           08:00 America/New_York, Sun-Fri    next: " in out
    lines = [l for l in out.splitlines() if l.startswith("  JDA ")]
    assert len(lines) == 5 and len({l.index("next: ") for l in lines}) == 1      # one column
    assert "JDA fetch 3  fetch.yml           22:00 America/New_York, every day" in out
    assert "JDA weekly   weekly_summary.yml  09:00 America/New_York, Saturday" in out
    assert "Bearer <GH_DISPATCH_TOKEN>" in out


def test_next_run_skips_days_off():
    digest = trigger.trigger_jobs(MINE)[0]
    # Friday 2026-12-04 09:00 EST: the next digest is Sunday 08:00.
    nxt = trigger.next_run(digest, datetime(2026, 12, 4, 14, 0))
    assert f"{nxt:%a %H:%M}" == "Sun 08:00"


def test_bad_arguments_print_usage():
    with pytest.raises(SystemExit, match="usage"):
        trigger.main(["--now"])


# --------------------------------------------------------------- setup and remove

class FakeCron:
    def __init__(self, jobs=()):
        self.jobs = {j["jobId"]: dict(j) for j in jobs}
        self.calls = []
        self.next_id = 100

    def __call__(self, method, path, key, body=None):
        assert key == KEYS["CRONJOB_API_KEY"]
        self.calls.append((method, path))
        if method == "GET":
            return {"jobs": [dict(j, nextExecution=1764770400) for j in self.jobs.values()]}
        if method == "PUT":
            self.next_id += 1
            self.jobs[self.next_id] = dict(body["job"], jobId=self.next_id)
            return {"jobId": self.next_id}
        jid = int(path.rsplit("/", 1)[1])
        if method == "PATCH":
            self.jobs[jid].update(body["job"])
        elif method == "DELETE":
            del self.jobs[jid]
        return {}


def _gh_ok(log):
    def gh(args):
        log.append(("gh", *args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    return gh


def test_setup_updates_existing_jobs_in_place_and_creates_the_rest(capsys):
    cron = FakeCron([{"jobId": 1, "title": "JDA digest", "url": "x", "enabled": True},
                     {"jobId": 2, "title": "JDA fetch 1", "url": "x", "enabled": True},
                     {"jobId": 9, "title": "unrelated", "url": "https://example.com", "enabled": True}])
    log, sleeps = [], []
    trigger.setup(MINE, "owner/repo", environ=KEYS, api=cron, gh=_gh_ok(log), sleep=sleeps.append, out=lambda s: log.append(s))
    titles = sorted(j["title"] for j in cron.jobs.values())
    assert titles == ["JDA digest", "JDA fetch 1", "JDA fetch 2", "JDA fetch 3", "JDA weekly", "unrelated"]
    assert [c for c in cron.calls if c[0] == "PATCH"] == [("PATCH", "/jobs/1"), ("PATCH", "/jobs/2")]
    assert len([c for c in cron.calls if c[0] == "PUT"]) == 3
    assert sleeps.count(trigger.CREATE_INTERVAL_SECS) == 2          # 5 creations a minute
    assert cron.jobs[1]["schedule"]["hours"] == [8] and cron.jobs[1]["requestMethod"] == 1
    gh_calls = [x for x in log if isinstance(x, tuple)]
    assert gh_calls == [("gh", "variable", "set", "EXTERNAL_TRIGGER", "--body", "true", "--repo", "owner/repo")]
    # Jobs first, variable after: never a moment with the variable set and no jobs.
    assert log.index(gh_calls[0]) > max(i for i, x in enumerate(log) if isinstance(x, str) and "JDA" in x)
    assert not any(KEYS["GH_DISPATCH_TOKEN"] in str(x) or KEYS["CRONJOB_API_KEY"] in str(x) for x in log)


def test_setup_refuses_a_duplicate_title():
    cron = FakeCron([{"jobId": 1, "title": "JDA digest", "url": "x"}, {"jobId": 2, "title": "JDA digest", "url": "x"}])
    with pytest.raises(trigger.TriggerError, match="two cron-job.org jobs are titled 'JDA digest'"):
        trigger.setup(MINE, "o/r", environ=KEYS, api=cron, gh=_gh_ok([]), sleep=lambda s: None, out=lambda s: None)
    assert [c[0] for c in cron.calls] == ["GET"]


def test_setup_warns_about_another_job_dispatching_the_repo():
    url = "https://api.github.com/repos/o/r/actions/workflows/daily.yml/dispatches"
    cron = FakeCron([{"jobId": 5, "title": "my old digest", "url": url}])
    out = []
    trigger.setup(MINE, "o/r", environ=KEYS, api=cron, gh=_gh_ok([]), sleep=lambda s: None, out=out.append)
    assert any("job 5 'my old digest' also dispatches o/r" in line for line in out)


@pytest.mark.parametrize("missing", ["CRONJOB_API_KEY", "GH_DISPATCH_TOKEN"])
def test_a_missing_key_is_named_and_nothing_is_called(missing):
    env = {k: v for k, v in KEYS.items() if k != missing}
    with pytest.raises(trigger.TriggerError, match=f"^{missing} is not set"):
        trigger.setup(MINE, "o/r", environ=env, api=lambda *a, **k: pytest.fail("called"), gh=_gh_ok([]))


def test_remove_unsets_the_variable_then_deletes_only_our_jobs():
    cron = FakeCron([{"jobId": 1, "title": "JDA digest", "url": "x"}, {"jobId": 9, "title": "unrelated", "url": "y"}])
    log = []
    trigger.remove(MINE, "o/r", environ=KEYS, api=cron, gh=_gh_ok(log), sleep=lambda s: None, out=log.append)
    assert log[0] == ("gh", "variable", "delete", "EXTERNAL_TRIGGER", "--repo", "o/r")
    assert list(cron.jobs) == [9] and ("DELETE", "/jobs/1") in cron.calls


def test_a_variable_failure_after_the_jobs_says_so():
    def gh(args):
        return SimpleNamespace(returncode=1, stdout="", stderr="HTTP 403")
    with pytest.raises(trigger.TriggerError, match="the jobs are set up, but gh variable set EXTERNAL_TRIGGER failed"):
        trigger.setup(MINE, "o/r", environ=KEYS, api=FakeCron(), gh=gh, sleep=lambda s: None, out=lambda s: None)


# --------------------------------------------------------------- doctor

def _listed(next_local, enabled=True, drop=None):
    ts = int(datetime.fromisoformat(next_local).timestamp())
    jobs = [{"title": j["title"], "enabled": enabled, "nextExecution": ts} for j in trigger.trigger_jobs(MINE)]
    return [j for j in jobs if j["title"] != drop]


def test_doctor_warns_without_the_trigger():
    [r] = doctor.external_trigger(variable="", delivery=MINE)
    assert r["status"] == doctor.WARN
    assert r["reason"].startswith("Digests run on GitHub's scheduler, which has been arriving hours late; "
                                  "run trigger-setup for on-time delivery (10 minutes, free)")


def test_doctor_passes_when_the_jobs_match_the_profile():
    [r] = doctor.external_trigger(variable="true", delivery=MINE,
                                  list_jobs=lambda: _listed("2026-12-03T08:00:00-05:00"))
    assert r["status"] == doctor.PASS and "next digest run Thu 03 Dec 08:00 EST" in r["reason"]


@pytest.mark.parametrize("listed, why", [
    (lambda: _listed("2026-12-03T02:17:00-05:00"), "not 08:00 America/New_York"),
    (lambda: _listed("2026-12-05T08:00:00-05:00"), "not 08:00"),                 # a Saturday
    (lambda: _listed("2026-12-03T08:00:00-05:00", drop="JDA fetch 2"), "missing: JDA fetch 2"),
    (lambda: _listed("2026-12-03T08:00:00-05:00", enabled=False), "disabled: JDA digest"),
])
def test_doctor_fails_when_the_jobs_do_not_match(listed, why):
    [r] = doctor.external_trigger(variable="true", delivery=MINE, list_jobs=listed)
    assert r["status"] == doctor.FAIL and why in r["reason"]


def test_doctor_skips_without_the_api_key(monkeypatch):
    monkeypatch.delenv("CRONJOB_API_KEY", raising=False)
    [r] = doctor.external_trigger(variable="true", delivery=MINE)
    assert r["status"] == doctor.SKIP and "CRONJOB_API_KEY" in r["reason"]


# --------------------------------------------------------------- workflows

@pytest.mark.parametrize("name", ["daily.yml", "fetch.yml", "weekly_summary.yml"])
def test_each_workflow_keeps_its_schedule_and_skips_it_with_the_trigger(name):
    import yaml
    text = (WORKFLOWS / name).read_text()
    wf = yaml.safe_load(text)
    on = wf[True]                                       # YAML reads the key `on` as True
    assert on["schedule"] and "workflow_dispatch" in on
    slot = wf["jobs"]["slot"]
    guard = next(s for s in slot["steps"] if s.get("id") == "guard")
    assert guard["env"]["EXTERNAL_TRIGGER"] == "${{ vars.EXTERNAL_TRIGGER }}"
    first = guard["run"].split("fi\n")[0]
    assert '"${{ github.event_name }}" = "schedule" ] && [ "$EXTERNAL_TRIGGER" = "true" ]' in first
    assert "External trigger is set up; skipping GitHub's scheduled run" in first and "exit 0" in first
    for step in slot["steps"]:
        if step is not guard:                           # no checkout or setup before the check
            assert "vars.EXTERNAL_TRIGGER != 'true'" in step.get("if", "")
    work = [j for k, j in wf["jobs"].items() if k != "slot"][0]
    assert work["needs"] == "slot" and work["if"] == "needs.slot.outputs.run == 'true'"
    assert "concurrency" not in wf and "concurrency" not in slot
