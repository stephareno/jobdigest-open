"""CUT-01 / PUB-25: Workday boards fetched on your own computer.

With sources.workday.fetch_on computer the collector writes one inbox file;
the GitHub-hosted tiers skip Workday; the fetch run scores the inbox like any
other source and deletes the files once queued. No network access.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
import shutil

import pytest
from datetime import timezone

# First: it sets the env vars and module stubs everything below needs.
from test_fil10_cross_source_dedup import _job, pipeline  # noqa: F401  isort: skip

import fetch_budget  # noqa: E402
import main  # noqa: E402
import state  # noqa: E402
import workday_runner  # noqa: E402
from sources import ats, startups, watchlist  # noqa: E402
from sources.ats import BoardResult  # noqa: E402


FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def runner_mode(monkeypatch):
    """Undo conftest's default: sources.workday.fetch_on is computer."""
    monkeypatch.setattr(workday_runner, "fetch_on", lambda: workday_runner.COMPUTER)


def _wd(url, title="Director of IT", company="Acme"):
    return {"title": title, "company": company, "location": "Remote, US", "work_model": "remote",
            "apply_link": url, "description": "desc", "ats": "workday", "is_dream_company": True}


# ------------------------------------------------------- collect (computer)

def test_collect_writes_one_inbox_file_with_each_tiers_tags(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    seen_url = "https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/old"
    (tmp_path / state.STATE_FILE).write_text(json.dumps({state.job_hash(seen_url): "2026-11-01T00:00:00"}))

    def board(tier, jobs, error=None):
        def fetch(skip):
            kept = [j for j in jobs if not skip(j["apply_link"])]
            return BoardResult(kept, postings=len(jobs), error=error)
        return tier, "Acme", fetch

    boards = [
        board("ats", [_wd("https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/new")]),
        board("startups", [_wd("https://b.wd1.myworkdayjobs.com/en-US/S/job/1", company="Beta"),
                           _wd(seen_url)]),
        board("watchlist", [], error=RuntimeError("boom")),
    ]
    path, ok, failed = workday_runner.collect(boards, now=datetime(2026, 12, 3, 3, 40), pause=0)

    assert path == workday_runner.INBOX_DIR / "20261203T034000Z.json"
    data = json.loads(path.read_text())
    assert (ok, failed) == (2, 1)
    assert [j["company"] for j in data["jobs"]["ats"]] == ["Acme"]
    [startup_job] = data["jobs"]["startups"]
    assert startup_job["source"] == "startups" and startup_job["tier"] == "startup"
    assert startup_job["is_dream_company"] is False
    assert data["stats"]["startups"]["already_seen"] == 1
    assert data["failures"] == [["watchlist", "Acme", "RuntimeError"]]


def test_collect_with_nothing_found_still_writes_the_heartbeat_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / state.STATE_FILE).write_text("{}")
    path, ok, failed = workday_runner.collect([], now=datetime(2026, 12, 3), pause=0)
    assert path.exists() and (ok, failed) == (0, 0)


# ------------------------------------------------------- GitHub-hosted tiers

def test_the_hosted_tiers_skip_workday_in_runner_mode(runner_mode, monkeypatch, capsys):
    fetched = []
    monkeypatch.setattr(startups, "fetch_one_board", lambda *a, **k: fetched.append(a[0]) or BoardResult())
    monkeypatch.setattr(startups, "load_boards", lambda: [
        {"company": "W", "ats": "workday", "slug": "w:S", "board_url": "w.wd1.myworkdayjobs.com/S"},
        {"company": "G", "ats": "greenhouse", "slug": "g", "board_url": "https://boards-api.greenhouse.io/g"}])
    monkeypatch.setattr(startups, "BOARD_DELAY", 0)
    startups.fetch_all(budget_secs=30, workers=1)
    assert fetched == ["G"]

    monkeypatch.setattr(ats, "_load_boards", lambda: [{"name": "W", "ats": "workday", "slug": "w:S",
                                                        "board_url": "w.wd1.myworkdayjobs.com/S"}])
    monkeypatch.setattr(ats, "fetch_one_board", lambda *a, **k: fetched.append(a[0]) or BoardResult())
    monkeypatch.setattr(ats, "BOARD_DELAY", 0)
    ats.fetch_all()

    monkeypatch.setattr(watchlist, "WORKDAY_TENANTS", {"W": {"host": "h", "tenant": "t", "site": "s"}})
    monkeypatch.setattr(watchlist, "DREAM_COMPANY_CAREER_URLS", {})
    monkeypatch.setattr(watchlist, "_unresolved_companies", lambda: ["W"])
    monkeypatch.setattr(watchlist, "_parked_keys", lambda: set())
    monkeypatch.setattr(watchlist, "_fetch_workday", lambda *a, **k: fetched.append(a[0]) or BoardResult())
    watchlist.fetch_all()

    assert fetched == ["G"]
    out = capsys.readouterr().out
    assert "[Startup] 1 Workday boards not fetched here" in out
    assert "[ATS] 1 Workday boards not fetched here" in out
    assert "[Watchlist] 1 Workday tenants not fetched here" in out


# ------------------------------------------------------------ the fetch run

def _inbox_file(collected, jobs):
    workday_runner.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    path = workday_runner.INBOX_DIR / f"{collected:%Y%m%dT%H%M%S}Z.json"
    path.write_text(json.dumps({"collected_at": collected.isoformat(), "stats": {}, "failures": [],
                                "jobs": jobs}))
    return path


def test_the_fetch_run_scores_the_inbox_and_removes_it(pipeline, runner_mode):
    calls, _ = pipeline
    startup = {**_wd("https://b.wd1.myworkdayjobs.com/en-US/S/job/1", company="Beta"),
               "source": "startups", "tier": "startup", "is_dream_company": False}
    dream = {**_wd("https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/2"), "source": "ats"}
    path = _inbox_file(datetime.utcnow(), {"startups": [startup], "ats": [dream], "watchlist": []})

    main.fetch_run(shard=None)

    assert sorted(calls["scored"]) == ["Acme|Director of IT", "Beta|Director of IT"]
    assert not path.exists()
    assert state.is_seen(startup["apply_link"])
    assert not any(n == "workday" for n, _ in main.SOURCE_WARNINGS)


def test_an_empty_inbox_is_warned_about(pipeline, runner_mode):
    main.fetch_run(shard=None)
    assert any(n == "workday" and "no Workday batch" in line for n, line in main.SOURCE_WARNINGS)


def test_a_stale_batch_is_warned_about_and_a_bad_file_set_aside(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    now = datetime(2026, 12, 3, 12)
    _inbox_file(now - timedelta(hours=40), {"ats": [], "watchlist": [], "startups": []})
    (workday_runner.INBOX_DIR / "broken.json").write_text("{not json")
    inbox = workday_runner.read_inbox(now=now)
    assert "over 30h ago" in inbox.warning
    assert "broken.json could not be read" in inbox.warning
    assert (workday_runner.INBOX_DIR / "broken.bad").exists()
    assert len(inbox.files) == 1 and inbox.batches == []


# ------------------------------------------ PUB-25: the move kept the batch format

def test_a_batch_written_by_the_cut01_maintainer_code_is_scored_and_removed(pipeline, runner_mode):
    """tests/fixtures/workday_inbox_cut01.json was written by
    maintainer/workday_runner.py at v2 main 18986c8 (before PUB-25 moved it),
    from fake boards with the fields real postings carry: three postings, one
    per tier, and one failed board."""
    calls, _ = pipeline
    workday_runner.INBOX_DIR.mkdir(parents=True, exist_ok=True)
    path = workday_runner.INBOX_DIR / "20261203T012058Z.json"
    shutil.copy(FIXTURES / "workday_inbox_cut01.json", path)
    inbox = workday_runner.read_inbox(now=datetime(2026, 12, 3, 2, 0))
    assert [(name, gate, len(jobs)) for name, gate, jobs in inbox.batches] == [
        ("workday runner: ats", "ats", 1), ("workday runner: watchlist", "watchlist", 1),
        ("workday runner: startups", "startups", 1)]
    assert inbox.warning == "" and inbox.newest == datetime(2026, 12, 3, 1, 20, 58)

    main.fetch_run(shard=None)

    assert sorted(calls["scored"]) == ["Example Dream Co|Director of IT", "Example Startup|Head of IT",
                                       "Example Watch Co|VP, Information Technology"]
    assert not path.exists()
    runs = fetch_budget.load()["workday_runs"]
    assert runs[-1]["mode"] == "computer" and runs[-1]["batches"] == 1
    assert runs[-1]["newest"] == "2026-12-03T01:20:58+00:00"


def test_github_mode_reads_no_inbox_and_the_tiers_fetch_workday(pipeline):
    calls, _ = pipeline
    path = _inbox_file(datetime.utcnow(), {"ats": [], "watchlist": [], "startups": [
        {**_wd("https://b.wd1.myworkdayjobs.com/en-US/S/job/9", company="Beta"), "source": "startups"}]})
    main.fetch_run(shard=None)
    assert calls["scored"] == [] and path.exists()
    assert workday_runner.skip_here() == ""
    assert not any(n == "workday" for n, _ in main.SOURCE_WARNINGS)


def test_computer_mode_skip_reason(runner_mode):
    assert "fetch_on is computer" in workday_runner.skip_here()


def test_is_workday_link():
    assert workday_runner.is_workday_link("https://acme.wd5.myworkdayjobs.com/en-US/C/job/1")
    assert workday_runner.is_workday_link("https://wd3.myworkdaysite.com/recruiting/acme/x")
    assert not workday_runner.is_workday_link("https://boards.greenhouse.io/acme/jobs/1")
    assert not workday_runner.is_workday_link("https://myworkdayjobs.com.evil.example/x")


# ------------------------------------------------- PUB-25: the two-day notices

def _at(h):
    return datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(hours=h)


def test_refused_for_two_days_is_flagged_with_boards_and_postings_a_week(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for h in (0, 8):
        fetch_budget.record_workday(False, 0, 6, now=_at(h))
    for h in (16, 24, 32, 40, 48, 56, 64):
        fetch_budget.record_workday(True, 296, 0, now=_at(h))
    assert fetch_budget.workday_refused(now=_at(16 + 47)) is None          # not two days yet
    info = fetch_budget.workday_refused(now=_at(16 + 48))
    assert info == {"since": _at(16), "runs": 7, "boards": 299, "per_week": 126}   # 6 a run * 3 * 7
    line = workday_runner.refused_notice(info, repo="o/r")
    assert "about 299 Workday job boards a run are not being checked" in line
    assert "about 126 new postings a week" in line
    assert "Mac only for now" in line
    assert "https://github.com/o/r/blob/main/docs/SETUP_GUIDE.md#workday-from-your-computer" in line


def test_one_answered_run_clears_it_and_too_few_runs_never_flag(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fetch_budget.record_workday(True, 10, 0, now=_at(0))
    fetch_budget.record_workday(True, 10, 0, now=_at(50))
    assert fetch_budget.workday_refused(now=_at(60)) is None               # two runs only
    fetch_budget.record_workday(True, 10, 0, now=_at(58))
    assert fetch_budget.workday_refused(now=_at(60))["per_week"] is None   # never answered
    assert "postings a week" not in workday_runner.refused_notice(fetch_budget.workday_refused(now=_at(60)))
    fetch_budget.record_workday(False, 0, 2, now=_at(66))
    assert fetch_budget.workday_refused(now=_at(200)) is None
    assert fetch_budget.workday_inbox_stale(now=_at(200)) is None           # github runs only


def test_computer_mode_flags_two_days_without_a_batch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fetch_budget.record_workday_inbox(1, datetime(2026, 12, 1, 5), now=_at(6))
    fetch_budget.record_workday_inbox(0, None, now=_at(14))
    fetch_budget.record_workday_inbox(0, None, now=_at(22))
    assert fetch_budget.workday_inbox_stale(now=_at(5 + 47)) is None
    info = fetch_budget.workday_inbox_stale(now=_at(5 + 48))
    assert info == {"since": _at(5), "never": False}
    assert "probably off or asleep" in workday_runner.stale_notice(info)
    fetch_budget.record_workday_inbox(1, datetime(2026, 12, 3, 9), now=_at(58))
    assert fetch_budget.workday_inbox_stale(now=_at(60)) is None


def test_computer_mode_that_never_got_a_batch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fetch_budget.record_workday_inbox(0, None, now=_at(0))
    fetch_budget.record_workday_inbox(0, None, now=_at(49))
    info = fetch_budget.workday_inbox_stale(now=_at(49))
    assert info == {"since": _at(0), "never": True}
    assert "since fetch runs started looking" in workday_runner.stale_notice(info)


def test_the_digest_notice_repeats_weekly_and_a_new_streak_is_new(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    k1 = state.workday_notice_key(_at(0), now=_at(48))
    assert state.workday_notice_due(k1)
    state.mark_workday_notice_reported(k1)
    assert not state.workday_notice_due(state.workday_notice_key(_at(0), now=_at(48 + 24 * 4)))
    assert state.workday_notice_due(state.workday_notice_key(_at(0), now=_at(24 * 7)))     # a week on
    assert state.workday_notice_due(state.workday_notice_key(_at(100), now=_at(150)))     # a new streak


def test_a_github_fetch_run_records_workday_only_when_it_asked(pipeline, monkeypatch):
    import workday_guard
    main.fetch_run(shard=None)
    assert fetch_budget.load()["workday_runs"] == []
    monkeypatch.setattr(workday_guard, "asked", lambda: True)
    monkeypatch.setattr(workday_guard, "tripped", lambda: True)
    monkeypatch.setattr(workday_guard, "skipped", lambda: 40)
    main.fetch_run(shard=None)
    [run] = fetch_budget.load()["workday_runs"]
    assert (run["mode"], run["refused"], run["skipped"]) == ("github", True, 40)


def test_doctor_workday_check(tmp_path, monkeypatch, runner_mode):
    import doctor
    monkeypatch.chdir(tmp_path)
    [r] = doctor.workday()
    assert r["status"] == doctor.PASS
    fetch_budget.record_workday_inbox(0, None, now=datetime.now(timezone.utc) - timedelta(hours=60))
    [r] = doctor.workday()
    assert r["status"] == doctor.WARN and "off or asleep" in r["reason"]


# ------------------------------------------------ PUB-25: safety and setup

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "fetch_workday.yml"


def test_the_runner_workflow_starts_only_by_schedule_or_dispatch_and_uses_no_secrets():
    import yaml
    text = WORKFLOW.read_text()
    wf = yaml.safe_load(text)
    assert set(wf[True]) == {"schedule", "workflow_dispatch"}           # PyYAML reads `on:` as True
    assert "secrets." not in text
    assert wf["permissions"] == {}
    collect = wf["jobs"]["collect"]
    assert collect["needs"] == "slot" and collect["runs-on"] == ["self-hosted", "macOS", "workday"]
    slot = wf["jobs"]["slot"]
    assert slot["runs-on"] == "ubuntu-latest"
    mode = next(st for st in slot["steps"] if st.get("id") == "mode")["run"]
    assert "python main.py slot workday" in mode and ".private" in mode and "exit 1" in mode
    assert any(".private" in (st.get("run") or "") for st in collect["steps"])


def test_slot_workday_follows_the_profile(monkeypatch, capsys):
    import cli
    import profile_loader
    real = profile_loader.active
    for mode, want in (("github", "run=false"), ("computer", "run=true")):
        monkeypatch.setattr(profile_loader, "active",
                            lambda m=mode: {**real(), "sources": {**real()["sources"], "workday": {"fetch_on": m}}})
        monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
        assert cli.early(["slot", "workday"]) == 0
        assert want in capsys.readouterr().out


def test_workday_setup_refuses_a_public_repo_or_another_computer(monkeypatch):
    import doctor
    lines = []
    assert workday_runner.setup([], visibility=lambda: (doctor.FAIL, "public"), system=lambda: "Darwin",
                                out=lines.append) == 1
    assert "anyone who opens a pull request" in "\n".join(lines)
    lines.clear()
    assert workday_runner.setup([], visibility=lambda: (doctor.WARN, "gh not installed"),
                                system=lambda: "Darwin", out=lines.append) == 1     # fails closed
    lines.clear()
    assert workday_runner.setup([], visibility=lambda: (doctor.PASS, "private"), system=lambda: "Linux",
                                out=lines.append) == 1
    assert "Mac only for now" in "\n".join(lines)


def test_workday_setup_on_a_private_mac_reports_the_runner(runner_mode, monkeypatch):
    import doctor
    import subprocess
    import trigger
    monkeypatch.setattr(trigger, "repo_slug", lambda: "o/r")
    ok = lambda *a, **k: subprocess.CompletedProcess(a, 0, "mac\tonline\tself-hosted,macOS,workday\n", "")
    lines = []
    assert workday_runner.setup([], visibility=lambda: (doctor.PASS, "private"), system=lambda: "Darwin",
                                run=ok, out=lines.append) == 0
    assert any(l.startswith("Ready.") for l in lines)


def test_trigger_setup_adds_the_workday_job_an_hour_before_each_fetch():
    import trigger
    delivery = {"timezone": "America/New_York", "digest_time_local": "08:00",
                "digest_days": ["Monday"], "weekly_summary_day": "Saturday"}
    assert [j["title"] for j in trigger.wanted_jobs(delivery)][-1] == "JDA weekly"
    job = trigger.wanted_jobs(delivery, workday=True)[-1]
    assert (job["title"], job["workflow"]) == ("JDA workday", "fetch_workday.yml")
    p = trigger.job_payload(job, "o/r", "T")
    assert p["schedule"]["hours"] == [5, 13, 21] and p["schedule"]["minutes"] == [0]
    assert p["extendedData"]["body"] == '{"ref": "main"}'
    assert trigger.next_run(job, datetime(2026, 12, 3, 19, 30)).hour == 21            # 14:30 EST -> 21:00


def test_profile_rejects_an_unknown_fetch_on(tmp_path):
    import profile_loader
    import yaml
    data = yaml.safe_load((Path(__file__).resolve().parent.parent / "profile.example.yaml").read_text())
    data["sources"]["workday"] = {"fetch_on": "laptop"}
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(profile_loader.ProfileError) as e:
        profile_loader.load(str(path))
    assert any("sources.workday.fetch_on: must be one of github, computer" in x for x in e.value.errors)
