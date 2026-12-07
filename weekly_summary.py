# weekly_summary.py — the Saturday summary of the week's job search (DEL-12)
#
# Every number and list is computed here from the Google Sheet main index:
# new postings and their score split, applications, rejections and interview
# activity dated in the week, the pipeline to date, declines and rows that
# need fixing by hand. Claude writes one short paragraph, and only when a
# Declined row in the week carries Notes: a reading of the recurring reasons.
# It produces no counts and no scoring advice.
#
# DEL-12 follow-up (Dec 2026): the summary opens with delivery — digests sent
# of those scheduled (read from Sent Mail) and how many arrived after noon
# local — and every source error of the week by source and day (fetch-owned
# fetch_budget.json per run, failed fetch runs and alert-only emails from
# skip_state.json); "No source errors." when there were none. Before reading
# the Sheet it runs the digest's inbox passes (Applied-seed, status tracking),
# since no digest runs on the summary day. "Hiring activity this week" lists
# rows moved to Interviewing and the week's assessments, scheduling,
# interviews and recruiter correspondence from the status-email activity log;
# an application email dates its row's application; one application logged on
# two rows is counted once. "Closed by company" is its own pipeline line.
#
# Rejected (the company passed) and Declined (the candidate passed) are separate
# statuses and are never merged in a count or a list.
#
#   python weekly_summary.py                    # build, email, reset the skip counter
#   python weekly_summary.py --dry-run          # print the email body; send and reset nothing
#   python weekly_summary.py --dry-run --as-of 2026-10-10   # as if run that day
#   python weekly_summary.py --scheduled        # the workflow's schedule: run (PUB-08 slot guard)

import extras
import argparse
import html
import imaplib
import os
import re
import smtplib
import sys
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import config
import profile_loader
import schedule
import state
from prompt_template import render_file
from sheets import _get_sheet
from sheet_dates import parse_sheet_date

# How far back the new-postings count reaches, in days, from the run date.
#
# The summary covers the week that ends the day before delivery.weekly_summary_day
# (committed profile: Saturday, so the Saturday–Friday week that just ended). It used to run
# on Friday at 12:00 UTC, seven days back, which put the inclusive cutoff on
# the previous Friday. GAP-08 moved the run to Saturday — the one day with no
# digest — so eight days back keeps the cutoff on that same previous Friday and
# the window does not shift with the later run.
#
# The extra day is not slack: rows carry the fetch date, and Friday's 12:17 and
# 20:17 fetches only reach the Sheet in Sunday's digest. A seven-day window from
# Saturday would cut off at the previous Saturday and lose those rows in both
# the run that is too early to see them and the run that is too late.
LOOKBACK_DAYS = 8

# date.weekday() of the week's last day: the day before the weekly summary day
# (PUB-05, profile delivery.weekly_summary_day; Friday for a Saturday summary).
FRIDAY = (profile_loader.WEEKDAYS.index(profile_loader.active()["delivery"]["weekly_summary_day"]) - 1) % 7

STATUS_APPLIED = config.STATUS_APPLIED
STATUS_INTERVIEWING = config.STATUS_INTERVIEWING
STATUS_REJECTED = "Rejected"  # company passed; never a Declined
STATUS_DECLINED = config.STATUS_DECLINED  # the candidate passed; never a Rejected
STATUS_VALUES = {config.STATUS_NEW, config.STATUS_INTERESTED, STATUS_APPLIED,
                 STATUS_INTERVIEWING, STATUS_REJECTED, STATUS_DECLINED,
                 config.STATUS_CLOSED, config.STATUS_NO_ACTION}

LATEST_REJECTED_SHOWN = 3
# PUB-04: scoring.summary_model when the profile sets one, else scoring.model.
READING_MODEL = (profile_loader.active()["scoring"].get("summary_model")
                 or profile_loader.active()["scoring"]["model"])


# --- the week ----------------------------------------------------------------

def week_bounds(run_date):
    """(Saturday, Friday) of the week the run reports: the last full Saturday–
    Friday week before run_date. A Saturday run reports the week ending yesterday."""
    back = (run_date.weekday() - FRIDAY) % 7 or 7
    end = run_date - timedelta(days=back)
    return end - timedelta(days=6), end


def postings_cutoff(run_date):
    """First Date First Seen counted as a new posting. On the scheduled Saturday
    run this is run_date - LOOKBACK_DAYS, the Friday before the week (GAP-08)."""
    _, end = week_bounds(run_date)
    return end + timedelta(days=1) - timedelta(days=LOOKBACK_DAYS)


def week_label(start, end):
    """"Week of Oct 3 to Oct 9, 2026"; both years when the week spans two."""
    left = f"{start:%b} {start.day}" + (f", {start.year}" if start.year != end.year else "")
    return f"Week of {left} to {end:%b} {end.day}, {end.year}"


# --- row fields --------------------------------------------------------------

def _text(row, name):
    return str(row.get(name, "") or "").strip()


def score_of(row):
    """The Score cell as an int, or None when blank or not a number."""
    value = row.get("Score", "")
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def event_date(row):
    """When a status-tracked row belongs to a week: Status Date; if blank,
    Applied Date; if both blank, Date First Seen. The last fallback is what
    dates the Applied rows written before Status Date existed (DEL-12)."""
    for name in ("Status Date", "Applied Date", "Date First Seen"):
        d = parse_sheet_date(row.get(name))
        if d is not None:
            return d
    return None


def status_date_of(row):
    """Status Date only. Rejections and interview activity are dated by it alone."""
    return parse_sheet_date(row.get("Status Date"))


def needs_fixing(row):
    """True for a row a maintainer-only reader wrote whose Company and Title
    need fixing by hand (extras.py). Never true in the public template."""
    return extras.get("weekly_needs_fixing", lambda *a: False)(row, STATUS_VALUES, _text, config.source_key)


def _who(row):
    return f"{_text(row, 'Company')}, {_text(row, 'Job Title')}"


def _in(d, start, end):
    return d is not None and start <= d <= end


# --- delivery, source errors, hiring activity (DEL-12 follow-up) ----------------

ACTIVITY_LABELS = {"application": "application", "assessment": "assessment",
                   "scheduling": "scheduling", "interview": "interview",
                   "correspondence": "correspondence"}
STATUS_CLOSED_BY_COMPANY = config.STATUS_CLOSED_BY_COMPANY
# Applied or past it: rows whose application can be dated by an activity entry.
APPLIED_OR_LATER = {STATUS_APPLIED, STATUS_INTERVIEWING, STATUS_REJECTED, STATUS_CLOSED_BY_COMPANY}
# US zones by their everyday name; any other zone reads "local time".
ZONE_NAMES = {"America/New_York": "Eastern", "America/Detroit": "Eastern",
              "America/Chicago": "Central", "America/Denver": "Mountain",
              "America/Phoenix": "Mountain", "America/Los_Angeles": "Pacific",
              "America/Anchorage": "Alaska", "Pacific/Honolulu": "Hawaii"}
NOON = 12
DIGEST_SUBJECT_PREFIX = "Job digest — "   # emailer.send_digest; alerts use "Job digest: "


def zone_name(tz_name):
    return ZONE_NAMES.get(tz_name, "local time")


def _day(iso):
    return date.fromisoformat(iso) if isinstance(iso, str) else iso


def _short(d):
    d = _day(d)
    return f"{d:%b} {d.day}"


def _span(days):
    """"Dec 1 to Dec 3", or "Dec 1" for one day."""
    days = sorted(_day(d) for d in days)
    if not days:
        return ""
    return _short(days[0]) if days[0] == days[-1] else f"{_short(days[0])} to {_short(days[-1])}"


def _plural(n, word, plural=None):
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def scheduled_digest_days(start, end, delivery=None):
    """The days start..end the profile schedules a digest (delivery.digest_days)."""
    delivery = delivery or profile_loader.active()["delivery"]
    names = set(delivery["digest_days"])
    days, d = [], start
    while d <= end:
        if profile_loader.WEEKDAYS[d.weekday()] in names:
            days.append(d)
        d += timedelta(days=1)
    return days


def delivery_line(start, end, digests, delivery=None, fallback_sent=None):
    """The plain delivery statement. digests: the local send times (aware
    datetimes in delivery.timezone) of the digests sent, or None when they
    could not be read; fallback_sent then gives a count without times."""
    delivery = delivery or profile_loader.active()["delivery"]
    scheduled = scheduled_digest_days(start, end, delivery)
    zone = zone_name(delivery["timezone"])
    if digests is None:
        sent = "unknown" if fallback_sent is None else fallback_sent
        return (f"Digests sent: {sent} of {len(scheduled)} scheduled. "
                f"Arrival times could not be read this week.")
    first = {}
    for t in digests:
        if start <= t.date() <= end and (t.date() not in first or t < first[t.date()]):
            first[t.date()] = t
    late = sorted(d for d, t in first.items() if t.hour >= NOON)
    line = f"Digests sent: {len(first)} of {len(scheduled)} scheduled. {len(late)} arrived after noon {zone}"
    if late:
        line += " (" + ", ".join(f"{_short(d)} {first[d]:%-I:%M %p}" for d in late) + ")"
    return line + "."


def source_error_lines(by_source, failed_run_days=(), alert_days=()):
    """The error list by source and day. by_source: fetch_budget.source_error_runs.
    failed_run_days: one local day per failed fetch run a sent email reported.
    alert_days: one local day per alert-only email. Empty: ["No source errors."]."""
    lines = []
    for source in sorted(by_source):
        runs = by_source[source]
        line = f"{source}: errors on {_plural(len(runs), 'run')}, {_span(r['day'] for r in runs)}"
        if source == "LinkedIn":
            failed = sum(r["failed"] for r in runs)
            unavailable = sum(r["unavailable"] for r in runs)
            detail = f"{_plural(failed, 'page')} blocked or unreadable"
            if unavailable:
                detail += (f"; {_plural(unavailable, 'job')} moved to Disqualified as "
                           f"\"LinkedIn page unavailable\"")
            line += f" ({detail})"
        elif source == "Workday":
            line += " (Workday refused the runner; its boards were skipped)"
        lines.append(line + ".")
    if failed_run_days:
        lines.append(f"Fetch runs: {_plural(len(failed_run_days), 'run')} failed, {_span(failed_run_days)}.")
    if alert_days:
        lines.append(f"Alert emails: {len(alert_days)} sent with no postings "
                     f"(fetch runs or Sheet write failed), {_span(alert_days)}.")
    return lines or ["No source errors."]


def _title_words(title):
    return set(re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).split()) - {"and", "of", "the"}


def _same_application(a, b):
    """Two rows applied in the same week that are one application: the same
    employer (state.company_key, via tail ignored) and one title's words
    within the other's ("Head of IT" in "Head of IT & Security"). Their days
    may differ: a row set by hand or by a reader is dated when it was set, the
    confirmation email by when it came."""
    if state.company_key(state.employer_name(_text(a["row"], "Company"))) != \
            state.company_key(state.employer_name(_text(b["row"], "Company"))):
        return False
    wa, wb = _title_words(_text(a["row"], "Job Title")), _title_words(_text(b["row"], "Job Title"))
    return bool(wa) and bool(wb) and (wa <= wb or wb <= wa)


def dedupe_applications(items):
    """items: [{"n": sheet row, "row": record, "day": date}]. Returns (kept,
    merged): one item per application, the most specific title (most words,
    then a scored row) kept; merged: [(kept item, [dropped items])]."""
    order = sorted(items, key=lambda it: (-len(_title_words(_text(it["row"], "Job Title"))),
                                         score_of(it["row"]) is None, it["n"]))
    kept, merged = [], []
    for it in order:
        home = next((k for k in kept if _same_application(k, it)), None)
        if home is None:
            kept.append(it)
            merged.append((it, []))
        else:
            next(m for m in merged if m[0] is home)[1].append(it)
    return kept, [m for m in merged if m[1]]


def _activity_for(entry, rows):
    """The Sheet record an activity entry names, checked by company: rows may
    have been re-sorted since. None when it no longer matches."""
    n = entry.get("row")
    if not isinstance(n, int) or not 2 <= n < len(rows) + 2:
        return None
    r = rows[n - 2]
    same = state.company_key(state.employer_name(_text(r, "Company"))) == \
        state.company_key(state.employer_name(entry.get("company", "")))
    return r if same else None


# --- the summary -------------------------------------------------------------

def build_summary(rows, run_date, skip_stats=(0, 0), read_declines=None, alert_emails=0,
                  digests=None, source_errors=None, failed_run_days=(), alert_days=None,
                  activity=None, delivery=None):
    """The email body as plain text. rows: main-index records (get_all_records).
    skip_stats: (skipped, run_days) from state.get_skip_stats, the digest count
    when digests is None. digests: local send times of this week's digests (see
    delivery_line), or None. source_errors: fetch_budget.source_error_runs for
    the week. failed_run_days / alert_days: state.failed_fetch_run_days and the
    alert-only email days (alert_days defaults to alert_emails undated: their
    count). activity: status-email activity entries dated in the week, or None
    when status tracking is off. read_declines: called with
    [{company, title, notes}] only when a Declined row in the week has Notes;
    returns the paragraph. Nothing else here calls Claude."""
    start, end = week_bounds(run_date)
    cutoff = postings_cutoff(run_date)
    delivery = delivery or profile_loader.active()["delivery"]
    out = [week_label(start, end), ""]
    if alert_days is None:
        alert_days = [end] * alert_emails

    # Delivery and source errors.
    skipped, run_days = skip_stats
    out.append("Delivery")
    out.append(delivery_line(start, end, digests, delivery,
                             fallback_sent=(run_days - skipped) if run_days else None))
    errors = source_error_lines(source_errors or {}, failed_run_days, alert_days)
    if errors == ["No source errors."]:
        out.append("No source errors.")
    else:
        out.append("Source errors:")
        out.extend(f"  {line}" for line in errors)
    out.append("")

    # This week: new postings by Date First Seen over the GAP-08 window.
    new = [r for r in rows if _in(parse_sheet_date(r.get("Date First Seen")), cutoff, end)]
    scores = [score_of(r) for r in new]
    out.append("This week")
    out.append(f"{len(new)} new postings logged.")
    out.append(
        f"Score 7+: {sum(1 for s in scores if s is not None and s >= 7)}"
        f" | 5 to 6: {sum(1 for s in scores if s is not None and 5 <= s <= 6)}"
        f" | 1 to 4: {sum(1 for s in scores if s is not None and s <= 4)}"
        f" | unscored: {sum(1 for s in scores if s is None)}")
    out.append("")

    # Applied this week. A row's application day is its earliest dated
    # evidence: an "application" email (activity log), else Status Date ->
    # Applied Date -> Date First Seen. The email date catches a row written to
    # the Sheet after the week ended (no Saturday digest) and keeps it out of
    # the next week. One application logged on two rows is counted once.
    applied_email_day = {}
    for e in (activity or []):
        if e.get("activity") == "application":
            r = _activity_for(e, rows)
            if r is not None:
                n = e["row"]
                d = _day(e["day"])
                applied_email_day[n] = min(d, applied_email_day.get(n, d))
    items = []
    for i, r in enumerate(rows):
        n, status = i + 2, _text(r, "Status")
        if status == STATUS_APPLIED or (n in applied_email_day and status in APPLIED_OR_LATER):
            days = [d for d in (event_date(r) if status == STATUS_APPLIED else None,
                                applied_email_day.get(n)) if d]
            day = min(days) if days else None
            if _in(day, start, end):
                items.append({"n": n, "row": r, "day": day})
    kept, merged = dedupe_applications(items)
    applied = [it["row"] for it in kept]
    applied.sort(key=lambda r: (score_of(r) is None, -(score_of(r) or 0), _who(r).lower()))
    out.append(f"Applied this week: {len(applied)}")
    for r in applied:
        s = score_of(r)
        out.append(f"  {_who(r)} ({s if s is not None else 'no score'})")
    # PUB-23: the maintainer's legend for an unscored Applied row (extras.py); none in the public template.
    unscored_note = extras.get("WEEKLY_UNSCORED_NOTE", None)
    if unscored_note and any(score_of(r) is None for r in applied):
        out.append(unscored_note)
    out.append("")

    # Rejections: Status Date only.
    hits = [r for r in rows if _text(r, "Status") == STATUS_REJECTED and _in(status_date_of(r), start, end)]
    out.append(f"Rejections this week: {len(hits)}" if hits else "Rejections this week: none recorded.")
    out.extend(f"  {_who(r)}" for r in hits)
    out.append("")

    # Hiring activity: rows moved to Interviewing this week (Status Date) and
    # the week's assessments, scheduling, interviews and correspondence from
    # the status-email activity log, one line per job.
    jobs = {}
    for i, r in enumerate(rows):
        if _text(r, "Status") == STATUS_INTERVIEWING and _in(status_date_of(r), start, end):
            jobs.setdefault(i + 2, {"row": r, "kinds": {}, "moved": status_date_of(r)})
    for e in (activity or []):
        kind = e.get("activity")
        r = _activity_for(e, rows)
        if kind not in ACTIVITY_LABELS or kind == "application" or r is None:
            continue
        job = jobs.setdefault(e["row"], {"row": r, "kinds": {}, "moved": None})
        job["kinds"].setdefault(kind, []).append(_day(e["day"]))
    out.append(f"Hiring activity this week: {_plural(len(jobs), 'role')}" if jobs
               else "Hiring activity this week: none recorded.")
    for n in sorted(jobs, key=lambda n: _who(jobs[n]["row"]).lower()):
        job, parts = jobs[n], []
        if job["moved"]:
            parts.append(f"moved to Interviewing {_short(job['moved'])}")
        for kind in ("assessment", "interview", "scheduling", "correspondence"):
            days = job["kinds"].get(kind)
            if days:
                count = f", {_plural(len(days), 'email')}" if len(days) > 1 else ""
                parts.append(f"{ACTIVITY_LABELS[kind]}{count} ({_span(days)})")
        out.append(f"  {_who(job['row'])}: " + "; ".join(parts))
    if activity is None:
        out.append("  Status tracking is off: only Interviewing changes made in the Sheet are counted.")
    out.append("")

    # Pipeline to date.
    interviewing = [r for r in rows if _text(r, "Status") == STATUS_INTERVIEWING]
    closed = [r for r in rows if _text(r, "Status") == STATUS_CLOSED_BY_COMPANY]
    rejected = [(i, r) for i, r in enumerate(rows) if _text(r, "Status") == STATUS_REJECTED]
    rejected.sort(key=lambda ir: (event_date(ir[1]) or date.min, ir[0]), reverse=True)
    out.append("Pipeline to date")
    out.append(f"  Interviewing: {len(interviewing)}")
    out.extend(f"    {_who(r)}" for r in interviewing)
    if closed:
        out.append(f"  Closed by company: {len(closed)}")
        out.extend(f"    {_who(r)}" for r in closed)
    line = f"  Rejected to date: {len(rejected)}"
    if rejected:
        latest = ", ".join(_text(r, "Company") for _, r in rejected[:LATEST_REJECTED_SHOWN])
        line += f" (latest: {latest})"
    out.append(line)
    out.append("")

    # Declined by the candidate this week. Same date fallback as Applied: Declined
    # is set by hand, so most rows have no Status Date.
    declined = [r for r in rows if _text(r, "Status") == STATUS_DECLINED and _in(event_date(r), start, end)]
    noted = [r for r in declined if _text(r, "Notes")]
    out.append(f"Declined by you this week: {len(declined)}")
    if noted:
        out.extend(f"  {_who(r)}: {_text(r, 'Notes')}" for r in noted)
        if read_declines is not None:
            paragraph = read_declines([{"company": _text(r, "Company"), "title": _text(r, "Job Title"),
                                        "notes": _text(r, "Notes")} for r in noted])
            out.extend(["", paragraph])
    out.append("")

    # Needs a look: rows to fix by hand (to date; maintainer-only, extras.py),
    # one application on two rows (this week) and unscored Applied rows (this week).
    broken = [(i + 2, r) for i, r in enumerate(rows) if needs_fixing(r)]
    unscored = sum(1 for r in applied if score_of(r) is None)
    if broken or unscored or merged:
        out.append("Needs a look")
        if broken:
            label = extras.get("WEEKLY_NEEDS_FIXING_LABEL", "row")
            out.append(f"  {len(broken)} {label}{'s' if len(broken) != 1 else ''} did not parse "
                       "and need fixing by hand:")
            out.extend(f'    Row {n}: "{_text(r, "Company")} | {_text(r, "Job Title")}"' for n, r in broken)
        for home, dropped in merged:
            others = ", ".join(f'row {d["n"]} "{_text(d["row"], "Job Title")}"' for d in dropped)
            out.append(f"  One application on two rows, counted once: row {home['n']} "
                       f"\"{_text(home['row'], 'Job Title')}\" at {_text(home['row'], 'Company')} and {others}. "
                       "Set the extra row's Status by hand if it is not a second application.")
        if unscored:
            out.append(f"  {unscored} Applied row{'s' if unscored != 1 else ''} this week "
                       f"{'have' if unscored != 1 else 'has'} no score.")
        out.append("")

    return "\n".join(out).rstrip() + "\n"


def declines_prompt(profile, listing):
    """PUB-02: prompts/weekly_declines.txt rendered from the profile, with the
    week's Declined notes in place of {{listing}}."""
    return render_file("weekly_declines.txt", profile, listing=listing).rstrip("\n")


def read_declines_with_claude(declines):
    """One short paragraph on recurring reasons in this week's Declined notes."""
    import llm
    listing = "\n".join(f"- {d['title']} at {d['company']}: {d['notes']}" for d in declines)
    prompt = declines_prompt(profile_loader.active(), listing)
    text, _ = llm.complete(READING_MODEL, None, [{"role": "user", "content": prompt}], 300,
                           purpose="weekly summary call")
    print(f"[WeeklySummary] Claude read {len(declines)} Declined note(s)")
    return text.strip()


# --- delivery ----------------------------------------------------------------

def _send_summary(subject, heading, summary_text):
    # An unset GitHub Actions secret renders as "", which .get() would return
    # as-is — so treat empty/whitespace as missing and fall back to config.
    recipient = (os.environ.get("RECIPIENT_EMAIL", "").strip()
                 or profile_loader.active()["delivery"]["email_to"])
    gmail_address = os.environ["GMAIL_ADDRESS"].strip()
    gmail_app_password = os.environ["GMAIL_APP_PASSWORD"].strip()
    html_doc = f"""<!DOCTYPE html>
<html>
<head><meta charset="UTF-8"></head>
<body style="margin:0;padding:0;background:#f5f5f3;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;">
  <div style="max-width:600px;margin:0 auto;padding:24px 16px;">
    <div style="margin-bottom:24px;">
      <div style="font-size:11px;font-weight:600;color:#888;text-transform:uppercase;letter-spacing:0.08em;margin-bottom:4px;">Job Digest Agent — Weekly Summary</div>
      <div style="font-size:22px;font-weight:700;color:#1a1a1a;">{html.escape(heading)}</div>
    </div>
    <div style="background:#ffffff;border:1px solid #e8e8e8;border-radius:10px;padding:20px 24px;white-space:pre-wrap;font-size:14px;color:#333;line-height:1.6;">{html.escape(summary_text)}</div>
    <div style="margin-top:24px;font-size:11px;color:#aaa;text-align:center;">
      Job Digest Agent · weekly summary · computed from your Google Sheet
    </div>
  </div>
</body>
</html>"""
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = gmail_address
    msg["To"] = recipient
    msg.attach(MIMEText(html_doc, "html"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
        server.login(gmail_address, gmail_app_password)
        server.sendmail(gmail_address, recipient, msg.as_string())
    print(f"[WeeklySummary] Sent: {subject}")


SENT_MAILBOXES = ('"[Gmail]/Sent Mail"', '"[Google Mail]/Sent Mail"', "INBOX")


def read_digest_times(start, end, tz_name=None):
    """Local send times of the digests sent start..end, read from the sending
    Gmail account's Sent Mail (IMAP, read only): messages from GMAIL_ADDRESS
    whose subject starts "Job digest — " (alert-only emails and dry runs are
    not digests). None when the mailbox cannot be read; never raises."""
    import email
    from email.header import decode_header, make_header
    from email.utils import parsedate_to_datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(tz_name or profile_loader.active()["delivery"]["timezone"])
    address = os.environ.get("GMAIL_ADDRESS", "").strip()
    password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    if not address or not password:
        print("[WeeklySummary] GMAIL_ADDRESS / GMAIL_APP_PASSWORD not set: digest arrival times not read")
        return None
    try:
        mail = imaplib.IMAP4_SSL(config.GMAIL_IMAP_SERVER, config.GMAIL_IMAP_PORT)
        mail.login(address, password)
        for box in SENT_MAILBOXES:
            if mail.select(box, readonly=True)[0] == "OK":
                break
        else:
            raise RuntimeError("no Sent Mail folder")
        # One day either side: IMAP dates are the server's, the week is local.
        since = (start - timedelta(days=1)).strftime("%d-%b-%Y")
        before = (end + timedelta(days=2)).strftime("%d-%b-%Y")
        _, data = mail.uid("search", None, f'(FROM "{address}" SUBJECT "Job digest" '
                                           f'SINCE {since} BEFORE {before})')
        times = []
        for uid in (data[0] or b"").split():
            _, parts = mail.uid("fetch", uid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT DATE)])")
            msg = email.message_from_bytes(parts[0][1])
            subject = str(make_header(decode_header(msg.get("Subject", ""))))
            if not subject.startswith(DIGEST_SUBJECT_PREFIX):
                continue
            sent = parsedate_to_datetime(msg.get("Date")).astimezone(tz)
            if start <= sent.date() <= end:
                times.append(sent)
        mail.logout()
        print(f"[WeeklySummary] {len(times)} digests in Sent Mail, {start} to {end}")
        return sorted(times)
    except Exception as e:
        print(f"::warning title=Digest arrival times unavailable::{type(e).__name__}: {e}")
        return None


def inbox_pass(run_date, dry_run):
    """Bring the Sheet up to date before it is read: the Applied-seed and
    status tracking the digest runs, so applications and replies since
    Friday's digest count this week (no digest runs on the summary day).
    Returns ({row: new status} for a dry run's in-memory view, {key: entry}
    activity a dry run found, not written). A real run writes the Sheet, the
    status cache and the activity log as the digest would."""
    sources = profile_loader.active()["sources"]
    if not dry_run:
        import main as pipeline
        pipeline.run_inbox_readers(sources)
        return {}, {}
    if not sources["status_tracking"]["enabled"]:
        return {}, {}
    from sources.status_email import check_status_emails
    start, _ = week_bounds(run_date)
    days = (profile_loader.local_today() - start).days + 1
    result = check_status_emails(dry_run=True, lookback_days=max(days, 1))
    return {n: u["new"] for n, u in result["updates"].items()}, result["activity"]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Weekly job search summary (DEL-12)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the email body; send nothing, write nothing (the inbox pass "
                             "runs as a dry run)")
    parser.add_argument("--as-of", help="run date YYYY-MM-DD (default: today in delivery.timezone)")
    parser.add_argument("--no-inbox", action="store_true",
                        help="skip the Applied-seed and status-tracking pass before reading the Sheet")
    parser.add_argument("--scheduled", action="store_true",
                        help="started by the schedule: trigger; exit 0 unless this is the intended slot (PUB-08)")
    args = parser.parse_args(argv)

    # PUB-08: every cron line of a DST zone fires; the DST twin exits here,
    # before the Sheet is read or the skip counter touched.
    if args.scheduled and not schedule.slot_guard(
            "weekly", profile_loader.active()["delivery"], config.CRON_LEAD_MINUTES,
            config.SLOT_GUARD_MINUTES, cron=os.environ.get("SCHEDULED_CRON") or None,
            off_the_hour=config.CRON_OFF_THE_HOUR_MINUTES):
        return

    print("=== Weekly Summary starting ===")
    profile = profile_loader.active()
    run_date = (datetime.strptime(args.as_of, "%Y-%m-%d").date() if args.as_of
                else profile_loader.local_today())
    start, end = week_bounds(run_date)
    pending_status, dry_activity = ({}, {}) if args.no_inbox else inbox_pass(run_date, args.dry_run)
    rows = _get_sheet().get_all_records()
    for n, status in pending_status.items():   # a dry run's would-be writes, in memory only
        if 2 <= n < len(rows) + 2:
            rows[n - 2] = {**rows[n - 2], "Status": status,
                           "Status Date": profile_loader.local_today().isoformat()}
    print(f"[WeeklySummary] {len(rows)} main-index rows; week {start} to {end}; "
          f"new postings from {postings_cutoff(run_date)}")

    import fetch_budget
    activity = None
    if profile["sources"]["status_tracking"]["enabled"]:
        from sources.status_email import activity_between
        activity = activity_between(start, end, entries=dry_activity)
        print(f"[WeeklySummary] {len(activity)} hiring-activity emails in the week")
    alert_days = [d for d in state.alert_email_days() if start.isoformat() <= d <= end.isoformat()]
    summary = build_summary(
        rows, run_date, state.get_skip_stats(), read_declines=read_declines_with_claude,
        digests=read_digest_times(start, end),
        source_errors=fetch_budget.source_error_runs(start, end),
        failed_run_days=state.failed_fetch_run_days(start, end),
        alert_days=alert_days, activity=activity)
    heading = week_label(start, end)
    subject = f"Weekly job search summary — {heading}"

    if args.dry_run:
        print(f"--- DRY RUN: not sent, skip counter not reset ---\nSubject: {subject}\n")
        print(summary)
        return
    _send_summary(subject, heading, summary)
    state.reset_skip_stats()
    print("Skipped-day counter reset")
    print("=== Done ===")


if __name__ == "__main__":
    main(sys.argv[1:])
