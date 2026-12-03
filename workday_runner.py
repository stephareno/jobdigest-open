# workday_runner.py — Workday boards fetched from your own computer (PUB-25)
#
# Workday can refuse GitHub's servers outright: from 2026-11-16 it answered
# GitHub-hosted runners with HTTP 429 on the first request of every run,
# however slowly it was asked, while the same requests from a home computer
# succeeded. With sources.workday.fetch_on: computer in profile.yaml the
# Workday boards of all three tiers (dream ATS, watchlist tenants, startup
# tier) are fetched on your own computer instead:
#
#   1. fetch_workday.yml runs on a GitHub self-hosted runner on your computer
#      (label `workday`; SETUP_GUIDE.md, "Workday from your computer") and
#      calls `python workday_runner.py collect`. It fetches every Workday board
#      one at a time, leaves out postings whose URL is already in
#      seen_jobs.json, writes ONE file to state/workday_inbox/ (also when it
#      found nothing: the file is the heartbeat) and commits it. It needs no
#      secret: only the repository and Workday's public endpoints.
#   2. fetch.yml's next run reads every inbox file (main.fetch_run), puts the
#      postings through the same title gate, dedup, location filter and
#      scoring as every other source, and deletes the files once their
#      postings are queued and marked seen (inbox.done()).
#
# The GitHub-hosted tiers skip Workday while skip_here() says so. With
# fetch_on: github (the default) none of this runs, and fetch_budget.py's
# workday_refused() tells the digest when Workday has refused GitHub for two
# days. Run standalone: python workday_runner.py collect

import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

INBOX_DIR = Path("state") / "workday_inbox"
TIERS = ("ats", "watchlist", "startups")
BOARD_PAUSE_SECS = 1.0                # between boards; one board at a time
COLLECT_BUDGET_SECS = 40 * 60         # stop picking up boards after this (fetch_workday.yml: 50 min)
STALE_AFTER = timedelta(hours=30)     # a newest batch older than this is warned about


GITHUB, COMPUTER = "github", "computer"


def fetch_on():
    """sources.workday.fetch_on: "github" (default) or "computer"."""
    import profile_loader
    return (profile_loader.active()["sources"].get("workday") or {}).get("fetch_on") or GITHUB


def skip_here():
    """Why the GitHub-hosted tiers leave Workday out, or "" when they fetch it."""
    if fetch_on() != COMPUTER:
        return ""
    return ("sources.workday.fetch_on is computer: fetched on your computer "
            "(fetch_workday.yml -> state/workday_inbox/)")


GUIDE_ANCHOR = "docs/SETUP_GUIDE.md#workday-from-your-computer"


def guide_link(repo=None):
    """The setup guide's Workday section on GitHub, or its path when the
    repository is unknown (a local run)."""
    import os
    repo = repo or os.environ.get("GITHUB_REPOSITORY")
    return f"https://github.com/{repo}/blob/main/{GUIDE_ANCHOR}" if repo else GUIDE_ANCHOR


def refused_notice(info, tz=None, repo=None):
    """fetch_on github: the digest's and doctor's line for fetch_budget.workday_refused()."""
    since = info["since"].astimezone(tz) if tz else info["since"]
    missed = (f" (about {info['per_week']} new posting{'s' if info['per_week'] != 1 else ''} a week passed "
              f"your title filter when Workday last answered)" if info.get("per_week") else "")
    return (f"Workday has refused this agent's requests from GitHub since {since:%a %d %b} "
            f"({info['runs']} fetch runs in a row): about {info['boards']} Workday job boards a run are not "
            f"being checked{missed}. Workday sometimes blocks GitHub's servers for days at a time. To check "
            f"them anyway, run the Workday step on your own Mac (Mac only for now): \"Workday from your "
            f"computer\" in the setup guide, {guide_link(repo)}")


def stale_notice(info, tz=None):
    """fetch_on computer: the line for fetch_budget.workday_inbox_stale()."""
    since = info["since"].astimezone(tz) if tz else info["since"]
    what = ("No Workday batch has arrived from your computer since fetch runs started looking for one "
            f"on {since:%a %d %b}" if info["never"]
            else f"No Workday batch has arrived from your computer since {since:%a %d %b %H:%M}")
    return (f"{what}: it was probably off or asleep (or its runner stopped), so Workday's job boards have not "
            f"been checked. It catches up by itself the next time the computer is on and awake for about "
            f"half an hour.")


def is_workday_link(url):
    """A posting on a Workday-hosted board (myworkdayjobs.com, myworkdaysite.com)."""
    from urllib.parse import urlparse
    host = (urlparse(url or "").hostname or "").lower()
    return host.endswith((".myworkdayjobs.com", ".myworkdaysite.com"))


# ------------------------------------------------------------ collect (computer)

def workday_boards():
    """[(tier, company, fetch(skip_link) -> BoardResult)] for every Workday board
    the three tiers carry, parked ones left out as the tiers do."""
    from sources import ats, startups, watchlist

    out = []
    for e in ats._load_boards():
        if e.get("ats") == "workday" and e.get("name") and e.get("board_url"):
            out.append(("ats", e["name"], lambda skip, e=e: ats.fetch_one_board(
                e["name"], "workday", e.get("slug"), e["board_url"], source="ats", skip_link=skip)))
    parked = watchlist._parked_keys()
    for company in watchlist._unresolved_companies():
        cfg = watchlist.WORKDAY_TENANTS.get(company)
        if cfg and watchlist.workday_key(cfg) not in parked:
            out.append(("watchlist", company, lambda skip, c=company, cfg=cfg: watchlist._fetch_workday(
                c, cfg, source="watchlist", skip_link=skip)))
    for b in startups.load_boards():
        if b["ats"] == "workday":
            out.append(("startups", b["company"], lambda skip, b=b: ats.fetch_one_board(
                b["company"], "workday", b["slug"], b["board_url"], source="startups", skip_link=skip)))
    return out


def _tag(job, tier):
    """The tags each tier's own fetch_all gives its rows."""
    if tier == "startups":
        job["source"] = "startups"
        job["tier"] = "startup"
        job["is_dream_company"] = False
    return job


def collect(boards=None, now=None, budget_secs=COLLECT_BUDGET_SECS, pause=BOARD_PAUSE_SECS):
    """Fetch every Workday board once and write one inbox file. Returns (path, ok, failed)."""
    import state
    from sources.ats import error_kind

    import workday_guard

    now = now or datetime.utcnow()
    boards = workday_boards() if boards is None else boards
    workday_guard.reset()
    seen = state.load_url_index()
    stats = {t: {"boards": 0, "ok": 0, "failed": 0, "postings": 0, "new": 0, "already_seen": 0,
                 "not_started": 0, "skipped": 0} for t in TIERS}
    jobs = {t: [] for t in TIERS}
    failures = []
    deadline = time.monotonic() + budget_secs
    print(f"[Workday runner] {len(boards)} Workday boards: "
          + ", ".join(f"{t} {sum(1 for b in boards if b[0] == t)}" for t in TIERS))

    for tier, company, fetch in boards:
        s = stats[tier]
        s["boards"] += 1
        if time.monotonic() >= deadline:
            s["not_started"] += 1
            continue

        def skip(url, s=s):
            if state.job_hash(url) in seen:
                s["already_seen"] += 1
                return True
            return False

        try:
            result = fetch(skip)
            error = getattr(result, "error", None)
        except Exception as e:                       # noqa: BLE001  one board never stops the rest
            result, error = None, e
        if getattr(result, "skipped", False):
            s["skipped"] += 1
        elif error is not None:
            s["failed"] += 1
            failures.append([tier, company, error_kind(error)])
            print(f"[Workday runner] FAILED {company} ({tier}) [{error_kind(error)}]: {error}")
        else:
            s["ok"] += 1
            s["postings"] += result.postings or 0
            s["new"] += len(result)
            jobs[tier].extend(_tag(j, tier) for j in result)
        time.sleep(pause)

    for t in TIERS:
        s = stats[t]
        budget_note = f" not started (budget)={s['not_started']}" if s["not_started"] else ""
        budget_note += f" skipped (Workday refusing)={s['skipped']}" if s["skipped"] else ""
        print(f"[Workday runner] {t:<9} boards={s['boards']:<4} ok={s['ok']:<4} failed={s['failed']:<4}"
              f"{budget_note} postings fetched={s['postings']:<6} passed title gate={s['new'] + s['already_seen']}"
              f" (new {s['new']}, already seen {s['already_seen']})")

    INBOX_DIR.mkdir(parents=True, exist_ok=True)
    path = INBOX_DIR / f"{now.strftime('%Y%m%dT%H%M%S')}Z.json"
    payload = {"collected_at": now.isoformat(), "stats": stats, "failures": failures, "jobs": jobs}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=1))
    tmp.replace(path)
    ok = sum(s["ok"] for s in stats.values())
    failed = sum(s["failed"] for s in stats.values())
    if workday_guard.summary_line():
        print(f"[Workday runner] {workday_guard.summary_line()}")
    print(f"[Workday runner] wrote {path} ({sum(len(v) for v in jobs.values())} new postings; "
          f"{ok} boards ok, {failed} failed)")
    return path, ok, failed


# ------------------------------------------------------------ read (fetch run)

class Inbox:
    """What main.fetch_run takes from the inbox: .batches [(name, gate_as, jobs)],
    .warning ("" when none) and .done(), which deletes the files read."""

    def __init__(self, batches, files, warning="", newest=None):
        self.batches = batches
        self.files = files
        self.warning = warning
        self.newest = newest           # when the newest file read was collected (UTC, naive)

    def done(self):
        for f in self.files:
            f.unlink(missing_ok=True)
        if self.files:
            print(f"[Workday runner] {len(self.files)} inbox files consumed and removed")


def read_inbox(now=None):
    now = now or datetime.utcnow()
    files, newest, problems = [], None, []
    by_tier = {t: [] for t in TIERS}
    for f in sorted(INBOX_DIR.glob("*.json")):
        try:
            data = json.loads(f.read_text())
            collected = datetime.fromisoformat(data["collected_at"])
            batch = {t: list((data.get("jobs") or {}).get(t) or []) for t in TIERS}
        except (OSError, ValueError, KeyError, TypeError) as e:
            bad = f.with_suffix(".bad")
            f.replace(bad)
            problems.append(f"{f.name} could not be read ({type(e).__name__}); renamed {bad.name}")
            continue
        files.append(f)
        newest = collected if newest is None or collected > newest else newest
        for t in TIERS:
            by_tier[t].extend(batch[t])

    print(f"[Workday runner] inbox: {len(files)} files"
          f"{f', newest collected {newest:%Y-%m-%d %H:%M} UTC' if newest else ''}; postings "
          + ", ".join(f"{t} {len(by_tier[t])}" for t in TIERS))
    if newest is None:
        problems.append("no Workday batch from your computer since the last fetch run "
                        "(is it awake and its runner online?)")
    elif now - newest > STALE_AFTER:
        problems.append(f"the newest Workday batch was collected {newest:%Y-%m-%d %H:%M} UTC, "
                        f"over {STALE_AFTER.total_seconds() / 3600:.0f}h ago")
    for p in problems:
        print(f"[Workday runner] WARNING: {p}")
    batches = [(f"workday runner: {t}", t, by_tier[t]) for t in TIERS if by_tier[t]]
    return Inbox(batches, files, "; ".join(problems), newest)


# ------------------------------------------------- setup check (your computer)

PUBLIC_REFUSAL = (
    "This repository is not private (or its visibility could not be confirmed), so workday-setup stops here.\n"
    "A self-hosted runner gives the repository's workflows a way to run commands on your computer. In a\n"
    "public repository, anyone who opens a pull request could add a workflow that runs on it. Make the\n"
    "repository private (GitHub > Settings > General > Danger Zone > Change visibility), then run\n"
    "python main.py workday-setup again. Or keep sources.workday.fetch_on: github and skip this option.")


def _runners(repo, run):
    """[(name, status, labels)] of the repository's self-hosted runners, or None if gh cannot list them."""
    import subprocess
    try:
        out = run(["gh", "api", f"repos/{repo}/actions/runners", "--jq",
                   '.runners[] | [.name, .status, ([.labels[].name] | join(","))] | @tsv'],
                  capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    return [tuple(line.split("\t")) for line in out.stdout.splitlines() if line.strip()]


def setup(argv=None, run=None, system=None, visibility=None, out=print):
    """`python main.py workday-setup`: the checks before and after installing
    the runner. Exit 1, changing nothing, unless the repository is private and
    this is a Mac. Then reports the profile switch and the runner."""
    import platform
    import subprocess

    import doctor
    import trigger
    run = run or subprocess.run
    if argv:
        raise SystemExit("usage: python main.py workday-setup")
    status, reason = (visibility or (lambda: doctor._repo_visibility(allow=False)))()
    if status != doctor.PASS:
        out(f"Repository: {reason}")
        out(PUBLIC_REFUSAL)
        return 1
    out("Repository: private, not a fork. OK.")
    if (system or platform.system)() != "Darwin":
        out("This computer is not a Mac. Running Workday on your own computer is Mac only for now: the\n"
            "workflow uses the Mac runner's label and has not been tested on Windows or Linux. Keep\n"
            "sources.workday.fetch_on: github.")
        return 1
    out("Computer: a Mac. OK.")
    mode = fetch_on()
    out(f"Profile: sources.workday.fetch_on is {mode}." + ("" if mode == COMPUTER else
        " Set it to computer in profile.yaml, commit and push, once the runner below is online."))
    repo = trigger.repo_slug()
    runners = _runners(repo, run)
    ready = False
    if runners is None:
        out("Runner: gh could not list this repository's runners (run gh auth login). Check GitHub >\n"
            "Settings > Actions > Runners for one with the label workday, shown as Idle.")
    else:
        ours = [r for r in runners if "workday" in r[2].split(",")]
        for name, state_, labels in ours:
            out(f"Runner: {name} is {state_} (labels {labels}).")
        ready = any(r[1] == "online" for r in ours)
        if not ours:
            out("Runner: none with the label workday yet. Install one: SETUP_GUIDE.md, \"Workday from your\n"
                "computer\", steps 3 to 5.")
        elif not ready:
            out("Runner: not online. Is the Mac awake, and was it started as a service (./svc.sh start)?")
    if ready and mode == COMPUTER:
        out("Ready. Next: python main.py trigger-setup adds the cron-job.org job that starts it an hour before\n"
            "each fetch run, or start one now: gh workflow run fetch_workday.yml")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["collect"]:
        sys.exit("usage: python workday_runner.py collect")
    _, ok, failed = collect()
    if ok == 0 and failed:
        print("::error::Every Workday board failed on this computer too")
        sys.exit(1)
