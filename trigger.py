# trigger.py — on-time runs through an external scheduler (REV-11, REV-12)
#
# GitHub's scheduler starts this repository's cron lines hours late (2 to 11 h
# observed in November 2026) and sometimes skips one. cron-job.org (free) can
# instead call the workflow_dispatch API at the right minute with
# inputs.scheduled=true.
#
#   python main.py trigger-setup             # create or update the five jobs, set EXTERNAL_TRIGGER=true
#   python main.py trigger-setup --dry-run   # print them; no API calls
#   python main.py trigger-setup --remove    # unset EXTERNAL_TRIGGER, delete the jobs
#
# GitHub's cron lines stay in the workflows as the zero-setup fallback. With
# the repository variable EXTERNAL_TRIGGER=true each workflow's slot job skips
# the runs they start; workflow_dispatch runs are never skipped.
#
# Three kinds of run (RUN_KIND, set by the workflows):
#   schedule  a cron line started it
#   trigger   workflow_dispatch with scheduled=true: counted as the scheduled run
#   manual    any other workflow_dispatch (a test or a catch-up run)
# Unset (a local run) reads as schedule, the behaviour before REV-11.

import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
WORKFLOW_DIR = ROOT / ".github" / "workflows"

RUN_KINDS = ("schedule", "trigger", "manual")
LAG_WARN_MINUTES = 60
LAG_WARNING = "GitHub's scheduler is late; python main.py trigger-setup sets up on-time runs"


def run_kind(env=None):
    """schedule | trigger | manual, from RUN_KIND (default schedule)."""
    kind = ((env if env is not None else os.environ).get("RUN_KIND") or "schedule").strip().lower()
    if kind not in RUN_KINDS:
        raise ValueError(f"RUN_KIND must be one of {', '.join(RUN_KINDS)}, not {kind!r}")
    return kind


def counts_as_scheduled(env=None):
    """A cron run or an external trigger: the run the skip counter and the
    alert-only email are about. A manual dispatch is not."""
    return run_kind(env) != "manual"


# --- Fetch: the cycle slot by the clock -------------------------------------------

def _circular_gap(a, b, period=24 * 60):
    d = abs(a - b) % period
    return min(d, period - d)


def clock_run_of_day(now, slots_utc):
    """Index of the fetch slot (config.FETCH_SLOTS_UTC, (hour, minute) UTC)
    nearest the time of day of UTC datetime `now`. A trigger fires on time, so
    the nearest slot is the one it was set up for, even an hour off in
    daylight time or a few minutes early."""
    minutes = now.hour * 60 + now.minute
    gaps = [_circular_gap(minutes, h * 60 + m) for h, m in slots_utc]
    return gaps.index(min(gaps))


def clock_shard(shard_state, now, slots_utc):
    """The startup cycle slot an on-time scheduled run takes at `now`: of the
    cycle slots that share this time of day's position (r, r + runs a day,
    ...), the one with the oldest last success. Daily vendors' boards are
    split by slot % runs-a-day (sources/startups.in_slot), so each time of day
    always fetches its own third of them."""
    runs_per_day = len(slots_utc)
    r = clock_run_of_day(now, slots_utc)
    last = shard_state["last_success"]
    candidates = range(r, shard_state["shards"], runs_per_day)
    return min(candidates, key=lambda i: (last.get(str(i), ""), i))


# --- trigger-setup (REV-12) ------------------------------------------------------
#
# Five cron-job.org jobs, derived from the profile, each a POST to a workflow's
# dispatch endpoint with scheduled=true. Once they exist the repository
# variable EXTERNAL_TRIGGER=true makes each workflow's slot job skip the runs
# GitHub's own scheduler starts; unset, those runs go ahead as before (the
# zero-setup fallback). The two keys are read from the environment and are
# never printed:
#   CRONJOB_API_KEY    cron-job.org > Settings > API > Create API key
#   GH_DISPATCH_TOKEN  a fine-grained GitHub token for this repository only,
#                      Actions: Read and write; cron-job.org stores it in the
#                      jobs' Authorization header.

CRONJOB_API = "https://api.cron-job.org"
KEY_VARS = ("CRONJOB_API_KEY", "GH_DISPATCH_TOKEN")
VARIABLE = "EXTERNAL_TRIGGER"
JOB_PREFIX = "JDA"
# Fetch runs: the first this long before the digest (it takes the once-a-day
# sources, so they are two hours old at most when the digest reads the queue),
# then every FETCH_EVERY_MINUTES.
FETCH_LEAD_MINUTES = 120
FETCH_EVERY_MINUTES = 8 * 60
FETCH_RUNS = 3
# With no delivery.weekly_summary_time_local: Saturday, this long after the digest time.
WEEKLY_DEFAULT_DAY = "Saturday"
WEEKLY_AFTER_DIGEST_MINUTES = 60
# cron-job.org: job creation is limited to 5 a minute (1 a second); the rest to 5 a second.
CREATE_INTERVAL_SECS = 13
CALL_INTERVAL_SECS = 0.25
BODY = '{"ref": "main", "inputs": {"scheduled": "true"}}'
DAY = 24 * 60


class TriggerError(Exception):
    """A step of trigger-setup failed; the message says which and what to do."""


def repo_slug(run=subprocess.run):
    """owner/repo from GITHUB_REPOSITORY or the git remote origin, else a placeholder."""
    if os.environ.get("GITHUB_REPOSITORY"):
        return os.environ["GITHUB_REPOSITORY"]
    try:
        out = run(["git", "remote", "get-url", "origin"], cwd=ROOT, capture_output=True, text=True, timeout=10)
        m = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?/?$", out.stdout.strip())
        if m:
            return m.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    return "OWNER/REPO"


def _hhmm(text):
    h, m = (int(x) for x in text.split(":"))
    return h * 60 + m


def _fmt(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def fetch_minutes(delivery):
    """Local minutes past midnight of the fetch runs, first (the daily-sources
    run) first: digest - 2 h, then every 8 h."""
    first = (_hhmm(delivery["digest_time_local"]) - FETCH_LEAD_MINUTES) % DAY
    return [(first + i * FETCH_EVERY_MINUTES) % DAY for i in range(FETCH_RUNS)]


WORKDAY_LEAD_MINUTES = 60          # PUB-25: the Workday job, this long before each fetch run
WORKDAY_BODY = '{"ref": "main"}'     # fetch_workday.yml takes no inputs
WORKDAY_VARIABLE = "WORKDAY_EXTERNAL_TRIGGER"


def workday_job(delivery):
    """PUB-25: one job, three times a day, WORKDAY_LEAD_MINUTES before each
    fetch run (they share a minute past the hour, being eight hours apart)."""
    times = sorted((m - WORKDAY_LEAD_MINUTES) % DAY for m in fetch_minutes(delivery))
    import schedule
    return {"title": f"{JOB_PREFIX} workday", "workflow": "fetch_workday.yml", "minutes": times[0],
            "times": times, "days": list(schedule.CRON_DAYS), "tz": delivery["timezone"], "body": WORKDAY_BODY}


def wanted_jobs(delivery, workday=False):
    """trigger_jobs, plus the Workday job when sources.workday.fetch_on is computer."""
    return trigger_jobs(delivery) + ([workday_job(delivery)] if workday else [])


def _times(job):
    return job.get("times") or [job["minutes"]]


def trigger_jobs(delivery):
    """The five jobs, in the profile's zone: [{title, workflow, minutes, days, tz}].
    days are CRON_DAYS names, Sunday first."""
    import schedule
    tz = delivery["timezone"]
    digest = _hhmm(delivery["digest_time_local"])
    weekly_at = delivery.get("weekly_summary_time_local")
    weekly = _hhmm(weekly_at) if weekly_at else (digest + WEEKLY_AFTER_DIGEST_MINUTES) % DAY
    every_day = list(schedule.CRON_DAYS)
    out = [{"title": f"{JOB_PREFIX} digest", "workflow": "daily.yml", "minutes": digest,
            "days": [d for d in schedule.CRON_DAYS if d in delivery["digest_days"]], "tz": tz}]
    for i, at in enumerate(fetch_minutes(delivery), 1):
        out.append({"title": f"{JOB_PREFIX} fetch {i}", "workflow": "fetch.yml", "minutes": at,
                    "days": every_day, "tz": tz})
    out.append({"title": f"{JOB_PREFIX} weekly", "workflow": "weekly_summary.yml", "minutes": weekly,
                "days": [delivery.get("weekly_summary_day") or WEEKLY_DEFAULT_DAY], "tz": tz})
    return out


def fetch_slots_utc(delivery, now):
    """fetch_minutes as (hour, minute) UTC on the local date of UTC datetime
    `now`: what a by-clock fetch run (fetch.yml dispatched by the trigger)
    compares its start time with. The first is the daily-sources slot."""
    tz = ZoneInfo(delivery["timezone"])
    day = now.replace(tzinfo=timezone.utc).astimezone(tz).date()
    out = []
    for m in fetch_minutes(delivery):
        t = datetime(day.year, day.month, day.day, m // 60, m % 60, tzinfo=tz).astimezone(timezone.utc)
        out.append((t.hour, t.minute))
    return out


def dispatch_url(repo, workflow):
    return f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"


def _wdays(days):
    import schedule
    return [-1] if len(days) == 7 else [schedule.CRON_DAYS.index(d) for d in days]


def job_payload(job, repo, token):
    """The cron-job.org DetailedJob for one job (docs.cron-job.org/rest-api.html)."""
    return {"url": dispatch_url(repo, job["workflow"]), "enabled": True, "saveResponses": True,
            "title": job["title"], "requestMethod": 1,           # 1 = POST
            "schedule": {"timezone": job["tz"], "expiresAt": 0, "hours": sorted({t // 60 for t in _times(job)}),
                         "minutes": [job["minutes"] % 60], "mdays": [-1], "months": [-1],
                         "wdays": _wdays(job["days"])},
            "extendedData": {"headers": {"Authorization": f"Bearer {token}",
                                         "Accept": "application/vnd.github+json",
                                         "Content-Type": "application/json"},
                             "body": job.get("body", BODY)}}


def next_run(job, now):
    """The next local datetime after UTC datetime `now` that `job` fires at."""
    import schedule
    tz = ZoneInfo(job["tz"])
    local = now.replace(tzinfo=timezone.utc).astimezone(tz)
    for i in range(8):
        d = local.date() + timedelta(days=i)
        for m in _times(job):
            t = datetime(d.year, d.month, d.day, m // 60, m % 60, tzinfo=tz)
            if t > local and schedule.CRON_DAYS[(t.weekday() + 1) % 7] in job["days"]:
                return t
    return None


def _days_text(days):
    if len(days) == 7:
        return "every day"
    if len(days) == 1:
        return days[0]
    return f"{days[0][:3]}-{days[-1][:3]}" if _consecutive(days) else ", ".join(d[:3] for d in days)


def _consecutive(days):
    import schedule
    idx = [schedule.CRON_DAYS.index(d) for d in days]
    return idx == list(range(idx[0], idx[0] + len(idx)))


def jobs_text(jobs, nexts):
    """One line per job: title, workflow, time, days, next run (local datetimes or None)."""
    width = max(len(j["title"]) for j in jobs)
    sched = [f"{'/'.join(_fmt(t) for t in _times(j))} {j['tz']}, {_days_text(j['days'])}" for j in jobs]
    swidth = max(len(x) for x in sched)
    lines = []
    for j, s, nxt in zip(jobs, sched, nexts):
        when = f"{nxt:%a %d %b %H:%M %Z}" if nxt else "not scheduled"
        lines.append(f"  {j['title']:<{width}}  {j['workflow']:<18}  {s:<{swidth}}  next: {when}")
    return "\n".join(lines)


def dry_run_text(delivery, repo, now=None, workday=False):
    now = now or datetime.utcnow()
    jobs = wanted_jobs(delivery, workday)
    return "\n".join([
        f"trigger-setup --dry-run: nothing is sent to cron-job.org or GitHub.",
        f"Would create or update {len(jobs)} cron-job.org jobs for {repo}, then set the repository",
        f"variable {VARIABLE}=true so GitHub's own scheduled runs are skipped:",
        jobs_text(jobs, [next_run(j, now) for j in jobs]),
        "Each job:",
        f"  POST {dispatch_url(repo, '<workflow>')}",
        "  Headers: Authorization: Bearer <GH_DISPATCH_TOKEN>, Accept: application/vnd.github+json,",
        "           Content-Type: application/json",
        f"  Body:    {BODY}" + (f" ({WORKDAY_BODY} for {JOB_PREFIX} workday)" if workday else ""),
        "  Enabled, responses saved.",
    ] + ([f"Then {WORKDAY_VARIABLE}=true, so GitHub's own scheduled Workday runs are skipped too."]
         if workday else [])) + "\n"


def _api(method, path, key, body=None, opener=None):
    import json
    import urllib.error
    import urllib.request
    req = urllib.request.Request(CRONJOB_API + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=30) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        why = {401: "the API key was refused: check CRONJOB_API_KEY (cron-job.org > Settings > API)",
               403: "the API key may not do this, or this address is not on the key's IP allow list",
               404: "no such job", 409: "conflict", 429: "rate or daily limit reached: wait and run again"}
        raise TriggerError(f"cron-job.org {method} {path}: HTTP {e.code}, {why.get(e.code, 'see cron-job.org')}") from None
    except OSError as e:
        raise TriggerError(f"cron-job.org {method} {path}: no answer ({type(e).__name__})") from None
    return json.loads(raw) if raw.strip() else {}


def _gh(args, run=subprocess.run):
    env = {k: v for k, v in os.environ.items() if k not in KEY_VARS}
    try:
        return run(["gh", *args], cwd=ROOT, capture_output=True, text=True, timeout=30,
                   env=dict(env, GH_PROMPT_DISABLED="1"))
    except FileNotFoundError:
        raise TriggerError("gh (the GitHub CLI) is not installed: brew install gh, then gh auth login") from None


def _keys(environ=None):
    environ = os.environ if environ is None else environ
    missing = [n for n in KEY_VARS if not environ.get(n)]
    if missing:
        raise TriggerError(f"{' and '.join(missing)} {'is' if len(missing) == 1 else 'are'} not set: "
                           f"export {'it' if len(missing) == 1 else 'them'} (or add to .env) and run again. "
                           f"SETUP_GUIDE.md, 'Make it on time', says where each comes from.")
    return environ[KEY_VARS[0]], environ[KEY_VARS[1]]


def _ours(existing, jobs, repo):
    """{title: job} of the existing jobs with our titles; TriggerError on a
    title used twice. Also the other jobs that dispatch this repository."""
    titles = {j["title"] for j in jobs}
    found, others = {}, []
    for e in existing:
        if e.get("title") in titles:
            if e["title"] in found:
                raise TriggerError(f"two cron-job.org jobs are titled {e['title']!r} (ids {found[e['title']]['jobId']} "
                                   f"and {e['jobId']}): delete one at cron-job.org and run again.")
            found[e["title"]] = e
        elif f"/repos/{repo}/actions/workflows/" in (e.get("url") or ""):
            others.append(e)
    return found, others


def _existing_nexts(listed, jobs, tz_of):
    by_title = {e.get("title"): e for e in listed}
    out = []
    for j in jobs:
        ts = (by_title.get(j["title"]) or {}).get("nextExecution")
        out.append(datetime.fromtimestamp(ts, timezone.utc).astimezone(ZoneInfo(tz_of)) if ts else None)
    return out


def setup(delivery, repo, environ=None, api=_api, gh=_gh, sleep=None, out=print, workday=False):
    """Create or update the five jobs (six with the Workday job), then set
    EXTERNAL_TRIGGER=true (and WORKDAY_EXTERNAL_TRIGGER=true). Returns the
    jobs as cron-job.org lists them afterwards."""
    import time
    sleep = sleep or time.sleep
    key, token = _keys(environ)
    jobs = wanted_jobs(delivery, workday)
    found, others = _ours(api("GET", "/jobs", key).get("jobs", []), jobs, repo)
    created = 0
    for j in jobs:
        payload = job_payload(j, repo, token)
        if j["title"] in found:
            jid = found[j["title"]]["jobId"]
            sleep(CALL_INTERVAL_SECS)
            api("PATCH", f"/jobs/{jid}", key, {"job": payload})
            out(f"[trigger-setup] updated {j['title']} (job {jid})")
        else:
            if created:
                sleep(CREATE_INTERVAL_SECS)          # 5 creations a minute
            jid = api("PUT", "/jobs", key, {"job": payload})["jobId"]
            created += 1
            out(f"[trigger-setup] created {j['title']} (job {jid})")
    for e in others:
        out(f"[trigger-setup] WARNING: job {e['jobId']} {e.get('title')!r} also dispatches {repo}; "
            f"delete it at cron-job.org or that workflow runs twice.")
    res = gh(["variable", "set", VARIABLE, "--body", "true", "--repo", repo])
    if res.returncode != 0:
        raise TriggerError(f"the jobs are set up, but gh variable set {VARIABLE} failed "
                           f"({(res.stderr or '').strip()[:160]}): run gh auth login (repo scope) and run again. "
                           f"Until it is set, GitHub's late scheduled runs also go ahead.")
    out(f"[trigger-setup] repository variable {VARIABLE}=true on {repo}: GitHub's own scheduled runs now skip.")
    if workday:
        res = gh(["variable", "set", WORKDAY_VARIABLE, "--body", "true", "--repo", repo])
        if res.returncode != 0:
            raise TriggerError(f"gh variable set {WORKDAY_VARIABLE} failed ({(res.stderr or '').strip()[:160]}): "
                               f"run gh auth login (repo scope) and run again.")
        out(f"[trigger-setup] repository variable {WORKDAY_VARIABLE}=true on {repo}: GitHub's own scheduled "
            f"Workday runs now skip.")
    sleep(CALL_INTERVAL_SECS)
    listed = api("GET", "/jobs", key).get("jobs", [])
    return jobs, listed


def remove(delivery, repo, environ=None, api=_api, gh=_gh, sleep=None, out=print):
    """Unset EXTERNAL_TRIGGER first (GitHub's schedule takes over), then delete the jobs."""
    import time
    sleep = sleep or time.sleep
    environ = os.environ if environ is None else environ
    if not environ.get(KEY_VARS[0]):
        raise TriggerError(f"{KEY_VARS[0]} is not set: export it (or add to .env) and run again.")
    key = environ[KEY_VARS[0]]
    res = gh(["variable", "delete", VARIABLE, "--repo", repo])
    if res.returncode != 0 and "not found" not in (res.stderr or "").lower():
        raise TriggerError(f"gh variable delete {VARIABLE} failed ({(res.stderr or '').strip()[:160]}); "
                           f"nothing was deleted at cron-job.org. Run gh auth login and run again.")
    out(f"[trigger-setup] repository variable {VARIABLE} removed: GitHub's own schedule runs the workflows again.")
    res = gh(["variable", "delete", WORKDAY_VARIABLE, "--repo", repo])
    if res.returncode == 0:
        out(f"[trigger-setup] repository variable {WORKDAY_VARIABLE} removed.")
    jobs = wanted_jobs(delivery, workday=True)      # a Workday job is removed whatever the profile says
    found, _ = _ours(api("GET", "/jobs", key).get("jobs", []), jobs, repo)
    for j in jobs:
        if j["title"] in found:
            sleep(CALL_INTERVAL_SECS)
            api("DELETE", f"/jobs/{found[j['title']]['jobId']}", key)
            out(f"[trigger-setup] deleted {j['title']} (job {found[j['title']]['jobId']})")
    if not found:
        out("[trigger-setup] no jobs with these titles at cron-job.org.")
    return 0


USAGE = "usage: python main.py trigger-setup [--dry-run | --remove]"


def main(argv=None):
    import envfile
    import profile_loader
    argv = list(argv or [])
    if argv not in ([], ["--dry-run"], ["--remove"]):
        raise SystemExit(USAGE)
    envfile.load()
    delivery = profile_loader.active()["delivery"]
    import workday_runner
    workday = workday_runner.fetch_on() == workday_runner.COMPUTER
    repo = repo_slug()
    if argv == ["--dry-run"]:
        print(dry_run_text(delivery, repo, workday=workday), end="")
        return 0
    if repo == "OWNER/REPO":
        raise SystemExit("trigger-setup: no GitHub remote: run it in your clone (git remote get-url origin).")
    try:
        if argv == ["--remove"]:
            return remove(delivery, repo)
        jobs, listed = setup(delivery, repo, workday=workday)
    except TriggerError as e:
        raise SystemExit(f"trigger-setup: {e}")
    print(f"\nThe {len(jobs)} jobs at cron-job.org:")
    print(jobs_text(jobs, _existing_nexts(listed, jobs, delivery["timezone"])))
    print("\nTomorrow: the digest run shows in GitHub > Actions as \"Job Digest Agent (external trigger)\",\n"
          "started within a minute of its time; GitHub's own scheduled runs log\n"
          "\"External trigger is set up; skipping GitHub's scheduled run\". python main.py doctor checks the jobs.")
    return 0


# --- doctor: GitHub's scheduler lag ----------------------------------------------

def workflow_crons(path):
    """The cron lines of a workflow file."""
    return re.findall(r"^\s*-\s*cron:\s*['\"]([^'\"]+)['\"]", Path(path).read_text(), flags=re.M)


def _matches(cron, moment):
    """'M H * * DOW' with H and DOW as lists or ranges, M a number; the shapes
    the workflows carry ('17 4,12,20 * * *', '17 7 * * 0-5')."""
    minute, hour, _, _, dow = cron.split()

    def field(text, top):
        if text == "*":
            return set(range(top))
        vals = set()
        for part in text.split(","):
            lo, _, hi = part.partition("-")
            vals.update(range(int(lo), int(hi or lo) + 1))
        return vals
    return (moment.minute in field(minute, 60) and moment.hour in field(hour, 24)
            and (moment.weekday() + 1) % 7 in field(dow, 7))


def cron_instant(crons, started):
    """The latest minute at or before `started` that any of `crons` matches
    (within two days), or None."""
    t = started.astimezone(timezone.utc).replace(second=0, microsecond=0)
    for _ in range(2 * 24 * 60):
        if any(_matches(c, t) for c in crons):
            return t
        t -= timedelta(minutes=1)
    return None


def run_lags(runs, crons_by_path):
    """[(workflow name, started, lag minutes)] for scheduled runs (newest first).
    Lag = start time minus the latest cron minute at or before it. With more
    than one line a day (fetch's three, a DST twin) a run later than the gap
    to the next line reads as the nearer line: a floor, never an overstatement."""
    out = []
    for run in runs:
        crons = crons_by_path.get(run.get("path", ""))
        started = run.get("run_started_at") or run.get("created_at")
        if not crons or not started:
            continue
        started = datetime.fromisoformat(started.replace("Z", "+00:00"))
        fired = cron_instant(crons, started)
        if fired is None:
            continue
        out.append((run.get("name", run.get("path")), started, round((started - fired).total_seconds() / 60)))
    return out


def fetch_schedule_runs(run=subprocess.run, per_page=5):
    """The repository's last scheduled runs, through gh (list of run dicts)."""
    import json
    out = run(["gh", "api", f"repos/{repo_slug()}/actions/runs?event=schedule&per_page={per_page}"],
              cwd=ROOT, capture_output=True, text=True, timeout=20, env=dict(os.environ, GH_PROMPT_DISABLED="1"))
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip()[:160] or "no output")
    return json.loads(out.stdout).get("workflow_runs", [])


def crons_by_path():
    return {f".github/workflows/{p.name}": workflow_crons(p) for p in WORKFLOW_DIR.glob("*.yml")
            if workflow_crons(p)}
