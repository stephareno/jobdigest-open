# ============================================================
# sources/builtin.py — Scrapes Built In for IT leadership roles
# ============================================================

import json
import requests
from bs4 import BeautifulSoup
import time
from config import builtin_search_urls, title_matches
from sheet_dates import parse_relative_posted

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

# PUB-05: profile sources.builtin.search_urls, or built from its
# title_queries and the home metro's Built In site (config.builtin_search_urls).
SEARCH_URLS = builtin_search_urls()


def fetch_all():
    jobs = []
    seen_urls = set()

    for url in SEARCH_URLS:
        batch = _fetch_page(url)
        for job in batch:
            job_url = job.get("apply_link", "")
            if job_url and job_url not in seen_urls:
                seen_urls.add(job_url)
                jobs.append(job)
        time.sleep(1.5)

    matching = [j for j in jobs if _title_matches(j.get("title", ""))]
    print(f"[Built In] Fetched {len(matching)} matching jobs")
    return matching


def _fetch_page(url):
    jobs = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        # REV-10: one card per posting is div[data-id='job-card']. The old
        # fallback "[data-id]" matched every tagged element inside the cards.
        cards = soup.select("[data-id='job-card']") or soup.select("li[class*='job']") or soup.select("article")

        for card in cards[:50]:
            job = _parse_card(card)
            if job:
                jobs.append(job)
    except Exception as e:
        print(f"[Built In] Error fetching {url}: {e}")
    return jobs


def _parse_card(card):
    try:
        title_el = card.select_one("[data-id='job-card-title']") or card.select_one("h2, h3, [class*='title']")
        # REV-10: the company name is the link tagged data-id="company-title"
        # (its logo link carries no text); no element has "company" in its class.
        company_el = card.select_one("[data-id='company-title']") or card.select_one("[class*='company']")
        link_el = card.select_one("a[href*='/job/']") or card.select_one("a")

        title = title_el.get_text(strip=True) if title_el else ""
        company = company_el.get_text(strip=True) if company_el else ""
        location = card_location(card)
        href = link_el.get("href", "") if link_el else ""

        if not title or not href:
            return None

        url = href if href.startswith("http") else f"https://builtin.com{href}"
        # The card's relative age ("3 Hours Ago", "Yesterday"); "Reposted ..." gives nothing.
        date_posted, posted_precision = parse_relative_posted(card.get_text(" ", strip=True))

        work_model = card_work_model(card)

        return {
            "title": title, "company": company, "location": location,
            "work_model": work_model, "comp": "", "apply_link": url,
            "description": "", "date_posted": date_posted,
            "posted_precision": posted_precision, "source": "builtin",
        }
    except Exception:
        return None


# ---------------------------------------------------------------- REV-10: location and work model

# Built In ends each place with a three-letter country code ("Washington, DC,
# USA"; "Toronto, ON, CAN"). location.is_international reads country names,
# not codes, so a code is written out as its name. USA stays: it is a US signal.
COUNTRY_CODES = {
    "ARE": "UAE", "ARG": "Argentina", "AUS": "Australia", "AUT": "Austria", "BEL": "Belgium",
    "BRA": "Brazil", "CAN": "Canada", "CHE": "Switzerland", "CHL": "Chile", "CHN": "China",
    "COL": "Colombia", "CRI": "Costa Rica", "CZE": "Czech Republic", "DEU": "Germany", "DNK": "Denmark",
    "EGY": "Egypt", "ESP": "Spain", "FIN": "Finland", "FRA": "France", "GBR": "United Kingdom",
    "GRC": "Greece", "HKG": "Hong Kong", "HUN": "Hungary", "IDN": "Indonesia", "IND": "India",
    "IRL": "Ireland", "ISR": "Israel", "ITA": "Italy", "JPN": "Japan", "KEN": "Kenya",
    "KOR": "South Korea", "MEX": "Mexico", "MYS": "Malaysia", "NGA": "Nigeria", "NLD": "Netherlands",
    "NOR": "Norway", "NZL": "New Zealand", "PHL": "Philippines", "POL": "Poland", "PRT": "Portugal",
    "ROU": "Romania", "SAU": "Saudi Arabia", "SGP": "Singapore", "SWE": "Sweden", "THA": "Thailand",
    "TUR": "Turkey", "TWN": "Taiwan", "UKR": "Ukraine", "VNM": "Vietnam", "ZAF": "South Africa",
}


def _attribute_text(card, icon):
    """The text beside a card attribute's icon (fa-location-dot, fa-house-building)."""
    i = card.select_one(f"i.{icon}")
    row = i.find_parent("div") if i else None
    while row is not None and row.find("span") is None:
        row = row.find_parent("div")
    return row.find("span") if row is not None else None


def _place(text):
    text = " ".join(text.split())
    head, _, code = text.rpartition(", ")
    if head and code in COUNTRY_CODES:
        return f"{head}, {COUNTRY_CODES[code]}"
    return text


def card_location(card):
    """The card's location. One place is the span's text; "N Locations" lists
    every place in the span's tooltip (data-bs-title, one <div> each), joined
    with "; " as the ATS sources do, so location.py resolves each place and
    counts the most favourable (FIL-09)."""
    span = _attribute_text(card, "fa-location-dot")
    if span is None:
        return ""
    listed = span.get("data-bs-title")
    if listed:
        places = [d.get_text(" ", strip=True) for d in BeautifulSoup(listed, "html.parser").find_all("div")]
        places = [_place(p) for p in places if p]
        if places:
            return "; ".join(places)
    return _place(span.get_text(" ", strip=True))


def card_work_model(card):
    """Remote, Hybrid or In-office from the card's work-model line ("Remote",
    "Hybrid", "In-Office", "In-Office or Remote", "Remote or Hybrid"). With a
    choice, the most favourable counts, as with several locations: any remote
    option is Remote, else hybrid is Hybrid. No line: "" (unknown; the scoring
    call reads it from the description, FIL-08)."""
    span = _attribute_text(card, "fa-house-building")
    text = span.get_text(" ", strip=True).lower() if span is not None else ""
    if "remote" in text:
        return "Remote"
    if "hybrid" in text:
        return "Hybrid"
    if "office" in text or "site" in text:
        return "In-office"
    return ""


# ---------------------------------------------------------------- REV-10: posting pages

PAGE_PAUSE_SECS = 1.5     # between posting pages, the same pacing as the search pages above
DETAIL_OUTCOMES = ("fetched", "blocked", "error", "no_description", "no_company")


def fetch_detail(url):
    """(description, company, outcome) from the posting's own page. The
    description is the JobPosting JSON-LD's (as text), else the page's
    job-post-body; company is the JSON-LD hiringOrganization name. outcome is
    "fetched" or why it failed: "blocked" (a non-200 answer), "error" (the
    request raised) or "no_description" (the page parsed, but held none)."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
    except Exception as e:
        print(f"[Built In] posting page error: {url}: {e}")
        return "", "", "error"
    if resp.status_code != 200:
        print(f"[Built In] posting page answered HTTP {resp.status_code}: {url}")
        return "", "", "blocked"
    description, company = parse_detail(resp.text)
    return description, company, ("fetched" if description else "no_description")


def parse_detail(html):
    """(description text, hiring company) from a Built In posting page."""
    soup = BeautifulSoup(html, "html.parser")
    description = company = ""
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        items = data.get("@graph", [data]) if isinstance(data, dict) else data
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                description = _html_text(item.get("description") or "")
                org = item.get("hiringOrganization")
                company = (org.get("name") or "").strip() if isinstance(org, dict) else ""
                break
    if not description:
        body = soup.select_one("[id^='job-post-body']")
        description = _html_text(str(body)) if body else ""
    return description, company


def _html_text(html):
    text = BeautifulSoup(html, "html.parser").get_text("\n")
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def fill_details(jobs, sleep=time.sleep):
    """(jobs ready to score, counts). Called by main.py's fetch run (and
    calibrate) on the Built In postings that are new after the location,
    seen-jobs and scoring-cap checks, so a page is loaded only for a posting
    that is about to be scored. Each gets its description, and its company when
    the card gave none, from its own page. A posting whose page cannot be read,
    or that still has no company, is dropped from this run: not scored, not
    queued, not marked seen, so a later run that lists it tries again (the
    LinkedIn pattern, REV-07)."""
    counts = {name: 0 for name in DETAIL_OUTCOMES}
    ready = []
    for i, job in enumerate(jobs):
        if i:
            sleep(PAGE_PAUSE_SECS)
        url = job.get("apply_link", "")
        description, company, outcome = fetch_detail(url)
        if outcome != "fetched":
            counts[outcome] += 1
            print(f"[Built In] {job.get('title', '')!r}: posting page {outcome}; "
                  f"dropped unseen for a later run ({url})")
            continue
        job["description"] = description
        job["company"] = (job.get("company") or "").strip() or company
        if not job["company"]:
            counts["no_company"] += 1
            print(f"[Built In] {job.get('title', '')!r}: no company on the card or the posting page; "
                  f"dropped unseen for a later run ({url})")
            continue
        counts["fetched"] += 1
        ready.append(job)
    print(f"[Built In] {detail_summary(counts)}")
    return ready, counts


def detail_summary(counts):
    tried = sum(counts.values())
    return ("posting pages: " + ", ".join(f"{n.replace('_', ' ')} {counts.get(n, 0)}" for n in DETAIL_OUTCOMES)
            + f" (of {tried} tried)")


def _title_matches(title):
    # Shared PRD §3 gate — fixed phrases plus every "Head of <function>" variant.
    return title_matches(title)
