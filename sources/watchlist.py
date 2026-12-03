# ============================================================
# sources/watchlist.py — Fallback for unresolved dream companies
# ============================================================
#
# Companies with a resolved ATS board are fetched by sources/ats.py; this
# source covers only the unresolved: bucket of data/companies.yaml, two ways:
#   1. Known Workday tenants (pinned.workday in data/companies.yaml) —
#      fetched via the Workday CXS JSON endpoint, preferred over scraping.
#   2. Everything else with a career URL (pinned.careers_pages in
#      data/companies.yaml) — HTML scrape of the career page.
# Both are hand-maintained (PUB-04, moved from config.py): keys are names
# exactly as in the dream-company list; tools/resolve_ats.py never touches
# pinned:. Careers URLs for currently resolved companies are dormant backups
# in case an ATS migration drops one back to unresolved. Workday tenants were
# verified live (name-phrase checked against a job detail to rule out
# same-slug impostors). A dead tenant or URL is parked in
# sourcing/parked_boards.csv by a reviewed change, never deleted.
# By design no company is fetched by both this source and ats.py — URL dedup
# in main.py stays as the backstop (PRD §2.7).
#
# Entries parked in sourcing/parked_boards.csv are skipped: a career URL as
# ats=careers_page keyed by company name, a Workday tenant as ats=workday keyed
# by "tenant:site". tools/probe_parked_boards.py re-probes them monthly.

import requests
import yaml
from bs4 import BeautifulSoup
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from pathlib import Path
import time
import workday_runner
import profile_loader
import workday_guard
from sheet_dates import normalize_posted
from sources.ats import BoardResult, error_kind, title_passes_for, _strip_html, _work_model

COMPANIES_YAML = Path(__file__).resolve().parent.parent / "data" / "companies.yaml"


def load_pinned(path=COMPANIES_YAML):
    """(Workday tenants {company: {host, tenant, site}}, careers pages
    {company: url}) from the pinned: section of data/companies.yaml."""
    with Path(path).open() as fh:
        pinned = (yaml.safe_load(fh) or {}).get("pinned") or {}
    return dict(pinned.get("workday") or {}), dict(pinned.get("careers_pages") or {})


WORKDAY_TENANTS, DREAM_COMPANY_CAREER_URLS = load_pinned()

# PUB-04: the search and link terms are the profile's roles.watchlist_gate_terms.
_GATE_TERMS = profile_loader.active()["roles"]["watchlist_gate_terms"]
# Workday CXS search terms — full-text queries that surface leadership roles;
# results still pass the title pre-filter before being kept.
WORKDAY_SEARCH_TERMS = list(_GATE_TERMS["workday_search_terms"])
WORKDAY_PAGE_SIZE = 20
WORKDAY_MAX_PAGES = 10  # per search term, safety cap

# CUT-01: a 429 is retried up to len(WORKDAY_429_BACKOFF_SECS) times. The wait
# is the response's Retry-After (seconds or an HTTP date), capped at
# WORKDAY_RETRY_AFTER_MAX_SECS so a board can never hold a worker past the
# startup tier's budget; with no Retry-After, the backoff below. Any other
# error fails the board at once, as before.
WORKDAY_429_BACKOFF_SECS = (5, 15)
WORKDAY_RETRY_AFTER_MAX_SECS = 30

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

# Careers-page links: kept when the link text contains a seniority term; a
# function term only tags the role "IT" rather than "other".
SENIORITY_KEYWORDS = list(_GATE_TERMS["careers_page_seniority"])
IT_KEYWORDS = list(_GATE_TERMS["careers_page_function"])


def _parked_keys():
    """(ats, board_token) of every parked entry. Imported lazily: startups imports ats."""
    from sources.startups import read_parked
    return set(read_parked())


def workday_key(cfg):
    return ("workday", f"{cfg['tenant']}:{cfg['site']}")


def careers_key(company):
    return ("careers_page", company)


def _unresolved_companies():
    """Names from the unresolved: bucket of data/companies.yaml."""
    with COMPANIES_YAML.open() as fh:
        data = yaml.safe_load(fh) or {}
    return [e["name"] for e in (data.get("unresolved") or []) if e.get("name")]


def _workday_location(info):
    """Human-readable location, with the country name attached.

    Workday's own `location` field is frequently a bare internal facility
    code with no city or country in it at all (Vantage Data Centers' Dublin
    site posts as "DUB11") — location.py's international check has nothing to
    match, so the role passes as domestic (FIL-08). The country name Workday
    never puts in `location` lives in a separate `country.descriptor` field on
    the same posting; append it whenever it is not already part of the string.
    """
    location = info.get("location", "") or ""
    country = ((info.get("country") or {}).get("descriptor") or "").strip()
    # Only non-US countries actually change the classification (location.py's
    # US-signal check already treats a spelled-out US state/city as domestic
    # by default); skip "United States" so domestic postings stay uncluttered.
    if country and country.lower() != "united states" and country.lower() not in location.lower():
        return f"{location}, {country}" if location else country
    return location


def _workday_detail(base, tenant, site, external_path):
    """Fetch one posting's detail JSON: (description, location, work_model_hint, start_date).

    start_date is Workday's startDate, the posting's first-posted date (the list's
    postedOn is only relative text such as "Posted 30+ Days Ago")."""
    try:
        resp = requests.get(f"{base}/wday/cxs/{tenant}/{site}{external_path}",
                            headers=HEADERS, timeout=15)
        resp.raise_for_status()
        info = resp.json().get("jobPostingInfo") or {}
        return (
            _strip_html(info.get("jobDescription", "")),
            _workday_location(info),
            (info.get("remoteType") or "").lower(),
            info.get("startDate") or "",
        )
    except Exception:
        return "", "", "", ""


def _retry_after_secs(resp):
    """Seconds a 429's Retry-After asks for (a number or an HTTP date), or None."""
    value = (resp.headers.get("Retry-After") or "").strip()
    if not value:
        return None
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, (when - datetime.now(timezone.utc)).total_seconds())


def _post_search(jobs_url, body, company, label):
    """One CXS search request; a 429 is retried (see WORKDAY_429_BACKOFF_SECS).
    Returns the response; raises like raise_for_status on a final failure."""
    for attempt, backoff in enumerate((*WORKDAY_429_BACKOFF_SECS, None), start=1):
        if workday_guard.tripped():           # no further request or retry this run
            raise workday_guard.WorkdaySkipped()
        resp = requests.post(jobs_url, json=body, headers=HEADERS, timeout=15)
        if getattr(resp, "status_code", None) != 429 or backoff is None:
            resp.raise_for_status()
            return resp
        asked = _retry_after_secs(resp)
        wait = backoff if asked is None else min(asked, WORKDAY_RETRY_AFTER_MAX_SECS)
        print(f"[Workday] 429 for {company} ({label}), attempt {attempt}: waiting {wait:.0f}s "
              f"({'Retry-After ' + resp.headers.get('Retry-After', '') if asked is not None else 'no Retry-After'})")
        time.sleep(wait)


def _fetch_workday(company, cfg, source="watchlist", skip_link=None):
    """Pull leadership roles from a Workday tenant via the CXS JSON endpoint.

    Returns a BoardResult. If any search request fails, the board is failed for
    this run: .error is set and no rows are returned. Never raises. Once
    workday_guard has tripped (Workday refusing this machine), the board is not
    asked: .skipped is set. Its first search request's outcome is reported to
    the guard.
    skip_link(apply_link) -> True leaves that posting out without loading its
    detail page (a caller that already holds it, such as a seen URL).
    """
    base = f"https://{cfg['host']}"
    tenant, site = cfg["tenant"], cfg["site"]
    jobs_url = f"{base}/wday/cxs/{tenant}/{site}/jobs"
    if workday_guard.tripped():
        workday_guard.note_skipped()
        return BoardResult(skipped=True)
    first_request = True
    seen_paths = set()
    postings = set()
    jobs = []

    for term in WORKDAY_SEARCH_TERMS:
        for page in range(WORKDAY_MAX_PAGES):
            body = {"appliedFacets": {}, "limit": WORKDAY_PAGE_SIZE,
                    "offset": page * WORKDAY_PAGE_SIZE, "searchText": term}
            try:
                data = _post_search(jobs_url, body, company, f"{term!r} p{page}").json()
            except workday_guard.WorkdaySkipped:
                workday_guard.note_skipped()
                return BoardResult(postings=len(postings), skipped=True)
            except Exception as e:
                if first_request:
                    workday_guard.record(f"{cfg['host']}/{tenant}", refused=error_kind(e) == "429")
                print(f"[Watchlist] Workday error for {company} ({term!r} p{page}) "
                      f"[{error_kind(e)}]: {e} — board failed for this run")
                return BoardResult(postings=len(postings), error=e)
            if first_request:
                workday_guard.record(f"{cfg['host']}/{tenant}", refused=False)
                first_request = False
            page_postings = data.get("jobPostings") or []
            for p in page_postings:
                path = p.get("externalPath", "")
                title = p.get("title", "")
                if path:
                    postings.add(path)
                if not path or path in seen_paths or not title_passes_for(source, title):
                    continue
                seen_paths.add(path)
                apply_link = f"{base}/en-US/{site}{path}"
                if skip_link is not None and skip_link(apply_link):
                    continue
                description, detail_loc, remote_type, start_date = _workday_detail(base, tenant, site, path)
                date_posted, posted_precision = normalize_posted(start_date)
                location = detail_loc or p.get("locationsText", "")
                work_model = "remote" if "remote" in remote_type else _work_model(location)
                jobs.append({
                    "title": title,
                    "company": company,
                    "location": location,
                    "work_model": work_model,
                    "comp": "",
                    "apply_link": apply_link,
                    "description": description,
                    "date_posted": date_posted,
                    "posted_precision": posted_precision,
                    "ats": "workday",
                    "source": source,
                    "watchlist_role_type": "IT",
                    "is_dream_company": True,
                })
                time.sleep(0.2)
            if len(page_postings) < WORKDAY_PAGE_SIZE:
                break
            time.sleep(0.3)
    return BoardResult(jobs, postings=len(postings))


def fetch_workday(company, host, tenant, site, source="ats", skip_link=None):
    """Fetch a resolved Workday board by host/tenant/site.

    Public entry point for sources/ats.py: a company resolved to Workday has no
    JSON board to GET, so it comes through the same CXS search path used for
    unresolved dream companies with a known tenant.
    """
    return _fetch_workday(company, {"host": host, "tenant": tenant, "site": site},
                          source=source, skip_link=skip_link)


def fetch_all():
    jobs = []
    unresolved = _unresolved_companies()
    parked = _parked_keys()
    parked_names = [c for c in unresolved
                    if (c in WORKDAY_TENANTS and workday_key(WORKDAY_TENANTS[c]) in parked)
                    or (c not in WORKDAY_TENANTS and careers_key(c) in parked)]
    workday = [c for c in unresolved if c in WORKDAY_TENANTS and c not in parked_names]
    scraped = [c for c in unresolved if c not in WORKDAY_TENANTS and c not in parked_names
               and DREAM_COMPANY_CAREER_URLS.get(c)]
    uncovered = [c for c in unresolved
                 if c not in workday and c not in scraped and c not in parked_names]
    if parked_names:
        print(f"[Watchlist] {len(parked_names)} parked, not fetched — see "
              f"sourcing/parked_boards.csv: {', '.join(parked_names)}")
    if uncovered:
        print(f"[Watchlist] {len(uncovered)} unresolved companies have neither a Workday "
              f"tenant nor a career URL (not monitored): {', '.join(uncovered)}")

    # PUB-25: sources.workday.fetch_on computer moves Workday to your computer.
    elsewhere = workday_runner.skip_here()
    if elsewhere and workday:
        print(f"[Watchlist] {len(workday)} Workday tenants not fetched here: {elsewhere}")
        workday = []

    failed = skipped = 0
    for company in workday:
        found = _fetch_workday(company, WORKDAY_TENANTS[company])
        if found.skipped:
            skipped += 1          # counted in the run's one workday_guard line
            continue
        if found.error is not None:
            failed += 1
            print(f"[Watchlist] Workday {company}: FAILED [{error_kind(found.error)}] — no rows this run")
        else:
            print(f"[Watchlist] Workday {company}: {found.postings} postings fetched, "
                  f"{len(found)} title-matched roles")
            jobs.extend(found)
        time.sleep(1)

    for company in scraped:
        found = _check_company(company, DREAM_COMPANY_CAREER_URLS[company])
        jobs.extend(found)
        time.sleep(2)

    print(f"[Watchlist] Found {len(jobs)} roles ({len(workday)} Workday tenants, "
          f"{failed} failed, {skipped} skipped; {len(scraped)} scraped career pages)")
    return jobs


def _check_company(company, careers_url):
    jobs = []
    try:
        resp = requests.get(careers_url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        base = "/".join(careers_url.split("/")[:3])

        for link in soup.find_all("a", href=True):
            text = link.get_text(strip=True)
            href = link.get("href", "")

            if not text or len(text) < 5 or len(text) > 120:
                continue

            text_lower = text.lower()
            is_senior = any(kw in text_lower for kw in SENIORITY_KEYWORDS)
            is_it = any(kw in text_lower for kw in IT_KEYWORDS)

            if is_senior:
                full_url = href if href.startswith("http") else f"{base}{href}"
                jobs.append({
                    "title": text,
                    "company": company,
                    "location": "",
                    "work_model": "",
                    "comp": "",
                    "apply_link": full_url,
                    "description": "",
                    "date_posted": "",  # a scraped career page has no reliable date
                    "posted_precision": "",
                    "source": "watchlist",
                    "watchlist_role_type": "IT" if is_it else "other",
                    "is_dream_company": True,
                })
    except Exception as e:
        print(f"[Watchlist] Error checking {company}: {e}")
    return jobs
