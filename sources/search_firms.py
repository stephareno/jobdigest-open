# ============================================================
# sources/search_firms.py — executive search firm open-role pages (SRC-22)
# ============================================================
#
# Retained search firms list their open client searches on their own sites.
# This source reads the firms the maintainer lists (extras hook SEARCH_FIRMS,
# kept in maintainer/search_firms.py, never exported). With no firms listed it
# does nothing: that is what the public template gets.
#
# A new module rather than a Bespoke mode, because the two disagree on the one
# thing Bespoke's design turns on. Bespoke reads one company's careers page and
# rejects any listing that belongs to another employer (listing_is_theirs); a
# search firm's page is nothing but other employers' roles. Bespoke also keys
# a rolling cursor and per-page state on ~11,900 companies and needs a model
# call to read each page; a firm's list page is structured, so it is read with
# CSS selectors and costs no model call. What is shared is Bespoke's fetching:
# its robots.txt cache, per-host throttle, User-Agent and visible-text reader.
#
# Per firm, each run (a daily source, config.DAILY_SOURCES):
#
#   1. fetch the list page, and its further pages when the firm paginates
#      (`pages`), pausing config.SEARCH_FIRM_PAGE_DELAY between requests to the
#      same host (longer when robots.txt sets a Crawl-delay) and honouring
#      robots.txt. A list may be HTML, HTML inside a JSON reply (`json_html`,
#      WP Job Manager's jm-ajax) or a JSON array of postings (`json_items`);
#   2. read each posting card: title, client, location, link;
#   3. apply the title gate here, so only gated titles cost anything further;
#   4. for a gated posting whose link is not yet in seen_jobs.json, read its
#      detail page for the description (a PDF brief is read by one
#      config.SEARCH_FIRM_PDF_MODEL call), up to SEARCH_FIRM_MAX_DETAILS a run.
#
# The employer is the firm's client, read from the posting, never the firm.
# Company reads "<client> (via <firm>)" (the FIL-13 form every company match
# already understands); posted_company is the client, so the FIL-10 content key
# matches the client's own posting from any other source. An unnamed or only
# described client is "Confidential (via <firm>)", flagged
# employer_confidential: the scoring call is told not to score company appeal
# or sector, and the dream-company and cool-company paths are off for it.
#
# Each firm runs under its own time limit (SEARCH_FIRM_TIME_LIMIT_SECS): a slow
# or failing firm returns what it has and never holds up the others. Every run
# logs one line per firm with its counts, so a firm that goes quiet shows.

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import config  # noqa: E402
import extras  # noqa: E402
import llm  # noqa: E402
import profile_loader  # noqa: E402
import state  # noqa: E402
from llm import ApiAccessError  # noqa: E402
from sources.ats import _title_passes, _work_model  # noqa: E402
from sources.bespoke import visible_text  # noqa: E402
from tools.resolve_ats import HostThrottle, RobotsCache, USER_AGENT  # noqa: E402

SOURCE = "search_firms"
CONFIDENTIAL = "Confidential"
DETAIL_MIN_CHARS = 400    # a detail-page container with less than this is not the description

# A detail page saying the search is over. Gated postings whose page says so
# are dropped before scoring, whatever the list page showed. Phrases are
# exact so "Open until filled" never matches. ExecSearches keeps archived
# postings on its lists with no marker; the posting page says "This search
# has closed" and "This archived page is not a current vacancy".
CLOSED_RE = re.compile(
    r"no longer accepting applications|this search (?:is|has been|has) (?:now )?"
    r"(?:closed|(?:successfully )?completed)|position (?:has been )?filled\b|application closed|"
    r"archived page is not a current vacancy",
    re.I)

# Keys a firm entry may carry. `name`, `url` and `card` are required.
FIRM_KEYS = {
    "name",          # the firm as shown after "via"
    "url",           # the list page
    "kind",          # "firm" (default) or "board": a job board that names the employer; no "via"
    "card",          # CSS selector matching one posting each (not used with json_items)
    "link",          # CSS selector for the posting link inside the card (default: the card if it is <a>, else "a[href]")
    "title",         # CSS selector for the title inside the card; "@link" = the link's text;
                     # any field selector may start "prev:" for the nearest element before the card,
                     # and may end "@attr" to read an attribute instead of text ("img@alt")
    "client",        # CSS selector for the client inside the card (none: from detail_client, else confidential)
    "location",      # CSS selector for the location inside the card
    "comp",          # CSS selector for a pay range inside the card; read, then removed before the other fields
    "split",         # {"from": "client", "sep": " · ", "to": ["client", "location"], "last": false}
    "unnamed_client",  # True: the firm never names clients (Charles Aris); every posting is Confidential
    "pages",         # {"param": "page", "first": 1, "max": 40}: further list pages, stopped by the first that adds nothing
    "detail_text",   # CSS selector for the description on the detail page (default: main, article, body)
    "detail_location",  # CSS selector for the location on the detail page, read when the card has none;
                        # {"css": "h2.hero__subtitle", "after": " | "} keeps the text after the last " | "
    "detail_client",  # CSS selector for the client on the detail page; "jsonld" = the page's
                      # JSON-LD JobPosting hiringOrganization.name (never the firm itself)
    "drop_params",   # query parameters to strip from posting links (a per-fetch token such as pcr-id)
    "closed_text",   # phrases marking a closed search on its card ("Application Closed"); such cards
                     # are skipped. A firm whose closed searches carry no words (DSG's data-active)
                     # excludes them in `card` instead
    "json_html",     # the list reply is JSON; the card HTML is under this key ("html")
    "json_items",    # the list reply is a JSON array of postings: {"path": "job_listings",
                     # "title": "job_title", "client": "", "location": "location",
                     # "link": "https://host/job/{id}", "description": "description"}
    "headers",       # extra request headers for this firm
    "notes",         # free text, never read
}

# A client value that describes rather than names: "Private Equity-Backed
# GovTech Company", "A leading national nonprofit", "Confidential".
_DESCRIBED_RE = re.compile(
    r"confidential|undisclosed|\bstealth\b|private[- ]equity|pe[- ]backed|-backed\b|"
    r"portfolio company|\bour client\b", re.I)

PDF_SYSTEM = """You read one executive search position brief (a PDF) and report the role.

Return ONLY a JSON object, no prose and no markdown fences:
{"title": "...", "client": "...", "location": "...", "description": "..."}

- "title": the role's title as the brief gives it.
- "client": the organisation that is hiring, as named in the brief. Never the
  search firm. "" if the brief does not name it.
- "location": as the brief gives it, else "".
- "description": the brief's account of the role, its responsibilities and the
  qualifications sought, in the brief's own words, at most 600 words.
"""


# ------------------------------------------------------------------ firm list

def load_firms(firms: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """The listed firms, each checked; a malformed entry is logged and skipped."""
    raw = list(extras.get("SEARCH_FIRMS", ()) if firms is None else firms)
    out = []
    for entry in raw:
        problem = firm_problem(entry)
        if problem:
            print(f"[SearchFirms] firm entry skipped: {problem}: {entry.get('name', entry)!r}")
            continue
        out.append(entry)
    return out


def firm_problem(entry: Any) -> str:
    """Why a firm entry cannot be used, or ""."""
    if not isinstance(entry, dict):
        return "not a mapping"
    for key in ("name", "url") if entry.get("json_items") else ("name", "url", "card"):
        if not str(entry.get(key) or "").strip():
            return f"no {key}"
    items = entry.get("json_items")
    if items is not None and not (isinstance(items, dict) and items.get("title") and items.get("link")):
        return "json_items needs title and link"
    if items is not None and entry.get("json_html"):
        return "json_items and json_html cannot both be set"
    unknown = set(entry) - FIRM_KEYS
    if unknown:
        return f"unknown keys {sorted(unknown)}"
    closed = entry.get("closed_text")
    if closed is not None and not (isinstance(closed, list) and all(isinstance(x, str) and x for x in closed)):
        return "closed_text must be a list of phrases"
    if entry.get("kind", "firm") not in ("firm", "board"):
        return f"kind must be firm or board, got {entry.get('kind')!r}"
    if not str(entry["url"]).startswith(("http://", "https://")):
        return "url is not http(s)"
    pages = entry.get("pages")
    if pages is not None and (not isinstance(pages, dict) or not pages.get("param")):
        return "pages needs a param"
    dloc = entry.get("detail_location")
    if dloc is not None and not (isinstance(dloc, str) and dloc.strip()
                                 or isinstance(dloc, dict) and dloc.get("css")):
        return "detail_location needs a CSS selector or {css, after}"
    split = entry.get("split")
    if split is not None and not (isinstance(split, dict) and split.get("from") and split.get("sep")
                                  and isinstance(split.get("to"), list) and len(split["to"]) == 2
                                  and split["from"] in ("title", "client", "location")
                                  and set(split["to"]) <= {"title", "client", "location", None}):
        return "split needs from, sep and two of title/client/location (or null to drop) in to"
    return ""


# ------------------------------------------------------------------- parsing

@dataclass
class Posting:
    firm: str
    title: str
    client: str
    location: str
    url: str
    kind: str = "firm"
    confidential: bool = False
    client_note: str = ""     # the firm's description of an unnamed client
    comp: str = ""
    description: str = ""
    passed_gate: bool = False
    read: str = ""            # how the description was read: html, pdf, seen, skipped, error
    closed: bool = False      # the detail page says the search is over


def _clean(text: str) -> str:
    # A leading "*" is how Ralph Andersen marks an open search; never part of a title.
    return " ".join((text or "").split()).strip(" |·-–—,*")


def _select_text(node, selector: str | None) -> str:
    """Text of the first match inside `node`; "prev:<css>" looks backwards
    from `node` instead (a heading above a paragraph that holds the link)."""
    if not selector:
        return ""
    attr = ""
    if "@" in selector and not selector.startswith("@"):
        selector, _, attr = selector.rpartition("@")
    if selector.startswith("prev:"):
        import soupsieve
        css = selector[len("prev:"):]
        found = next((el for el in node.find_all_previous()
                      if getattr(el, "name", None) and soupsieve.match(css, el)), None)
    else:
        found = node.select_one(selector)
    if found is None:
        return ""
    return _clean(str(found.get(attr) or "")) if attr else _clean(found.get_text(" "))


def _split(fields: dict[str, str], rule: dict[str, Any] | None) -> None:
    """Split one field into two at a separator: "Title - Client"."""
    if not rule:
        return
    text, sep = fields.get(rule["from"], ""), rule["sep"]
    if sep not in text:
        return
    head, _, tail = text.rpartition(sep) if rule.get("last") else text.partition(sep)
    first, second = rule["to"]
    fields[rule["from"]] = ""                 # a null target drops that part
    for name, value in ((first, head), (second, tail)):
        if name:
            fields[name] = _clean(value)


def parse_cards(html: str, base_url: str, firm: dict[str, Any]) -> list[Posting]:
    """Every posting card on one list page, in page order, one per link."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    out, seen = [], set()
    closed_text = [t.casefold() for t in firm.get("closed_text") or ()]
    for card in soup.select(firm["card"]):
        if closed_text and any(t in " ".join(card.get_text(" ").split()).casefold() for t in closed_text):
            continue                                  # a closed search left on the list
        if card.name == "a" and card.get("href") and not firm.get("link"):
            link = card
        else:
            link = card.select_one(firm.get("link") or "a[href]")
        if link is None or not link.get("href"):
            continue
        url = _drop_params(urljoin(base_url, link["href"].strip()), firm.get("drop_params"))
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        comp = ""
        if firm.get("comp"):
            node = card.select_one(firm["comp"])
            if node is not None:
                comp = _clean(node.get_text(" "))
                node.decompose()
        title_sel = firm.get("title") or "@link"
        fields = {
            "title": _clean(link.get_text(" ")) if title_sel == "@link" else _select_text(card, title_sel),
            "client": _select_text(card, firm.get("client")),
            "location": _select_text(card, firm.get("location")),
        }
        _split(fields, firm.get("split"))
        if not fields["title"]:
            continue
        seen.add(url)
        out.append(Posting(firm=firm["name"], title=fields["title"], client=fields["client"],
                           location=fields["location"], url=url, kind=firm.get("kind", "firm"), comp=comp))
    return out


def _drop_params(url: str, names) -> str:
    """The link without per-fetch tokens, so URL dedup holds across runs."""
    if not names:
        return url
    drop = {n.lower() for n in names}
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.lower() not in drop]
    return urlunsplit(parts._replace(query=urlencode(query)))


def _dig(obj: Any, path: str) -> Any:
    """obj["a"]["b"] for path "a.b"; "" is obj itself."""
    for part in [x for x in (path or "").split(".") if x]:
        obj = obj.get(part) if isinstance(obj, dict) else None
    return obj


def _field(item: dict[str, Any], key: str | None) -> str:
    """One posting field from a JSON item; a list is joined with "; "."""
    if not key:
        return ""
    value = _dig(item, key)
    if isinstance(value, list):
        return _clean("; ".join(str(v) for v in value if v not in (None, "")))
    return "" if value in (None, "None", "null") else _clean(str(value))


def _html_text(html: str) -> str:
    from bs4 import BeautifulSoup
    return " ".join(BeautifulSoup(html or "", "html.parser").get_text(" ").split())


def parse_items(data: Any, base_url: str, firm: dict[str, Any]) -> list[Posting]:
    """Every posting in a JSON list reply (`json_items`), in order, one per link."""
    spec = firm["json_items"]
    items = _dig(data, spec.get("path", ""))
    out, seen = [], set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            link = spec["link"].format(**{k: ("" if v is None else v) for k, v in item.items()})
        except (KeyError, IndexError, ValueError):
            continue
        url = _drop_params(urljoin(base_url, link), firm.get("drop_params"))
        fields = {name: _field(item, spec.get(name)) for name in ("title", "client", "location")}
        _split(fields, firm.get("split"))
        if not fields["title"] or url in seen or not url.startswith(("http://", "https://")):
            continue
        seen.add(url)
        description = _html_text(str(_dig(item, spec["description"]) or "")) if spec.get("description") else ""
        if len(description) < DETAIL_MIN_CHARS:
            description = ""                          # too short to score on; the detail page decides
        out.append(Posting(firm=firm["name"], title=fields["title"], client=fields["client"],
                           location=fields["location"], url=url, kind=firm.get("kind", "firm"),
                           description=description[:config.SEARCH_FIRM_MAX_DESCRIPTION_CHARS],
                           read="list" if description else ""))
    return out


def parse_list(text: str, base_url: str, firm: dict[str, Any]) -> list[Posting]:
    """One list page, whichever form the firm serves it in."""
    if firm.get("json_items") or firm.get("json_html"):
        try:
            data = json.loads(text)
        except ValueError:
            return []
        if firm.get("json_items"):
            return parse_items(data, base_url, firm)
        text = str(_dig(data, firm["json_html"]) or "")
    return parse_cards(text, base_url, firm)


def page_url(base: str, param: str, number: int) -> str:
    parts = urlsplit(base)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != param]
    query.append((param, str(number)))
    return urlunsplit(parts._replace(query=urlencode(query)))


_SMALL_WORDS = {"a", "an", "and", "of", "the", "for", "in", "on", "at", "to", "&"}


def _leading_article_description(client: str) -> bool:
    """"A leading national nonprofit" describes; "A Chance In Life" is a name:
    after a leading A/An, a description has a lowercase word."""
    words = client.split()
    if len(words) < 2 or words[0].lower() not in ("a", "an"):
        return False
    return any(w[:1].islower() for w in words[1:] if w.lower() not in _SMALL_WORDS)


def is_described(client: str) -> bool:
    """True when the client value describes an employer instead of naming one."""
    client = _clean(client)
    return (not client or bool(_DESCRIBED_RE.search(client)) or _leading_article_description(client)
            or not state._proper_name(client))


def settle_employer(p: Posting, firm: dict[str, Any]) -> None:
    """Confidential when the firm never names clients or this one is only described."""
    if p.kind == "board":
        return
    if firm.get("unnamed_client") or is_described(p.client):
        p.client_note = p.client if p.client and p.client.casefold() != CONFIDENTIAL.casefold() else ""
        p.client, p.confidential = "", True


# ------------------------------------------------------------------ fetching

@dataclass
class FirmResult:
    name: str
    postings: list[Posting] = field(default_factory=list)
    pages: int = 0
    note: str = ""            # ok, robots_disallow, http_403, fetch_error: ..., time_limit, ...
    seconds: float = 0.0
    details_read: int = 0
    details_seen: int = 0
    details_skipped: int = 0
    pdf_calls: int = 0
    closed: int = 0           # gated postings dropped because the detail page says the search is over
    no_description: int = 0   # gated postings dropped because their page carried no description

    @property
    def gated(self) -> list[Posting]:
        return [p for p in self.postings if p.passed_gate]


async def _get(client: httpx.AsyncClient, url: str, throttle: HostThrottle,
               robots: RobotsCache, headers: dict[str, str] | None = None):
    """(response, note): note is "" on a 200, else why there is nothing to read."""
    if not await robots.allows(client, url, throttle):
        return None, "robots_disallow"
    host = urlsplit(url).netloc
    throttle.at_least(host, robots.crawl_delay(url))
    await throttle.wait(host)
    try:
        response = await client.get(url, headers=headers or {}, timeout=config.SEARCH_FIRM_TIMEOUT)
    except Exception as exc:                          # noqa: BLE001
        return None, f"fetch_error: {type(exc).__name__}"
    if response.status_code != 200:
        return response, f"http_{response.status_code}"
    return response, ""


def _is_pdf(response: httpx.Response, url: str) -> bool:
    return ("pdf" in response.headers.get("content-type", "").lower()
            or urlsplit(url).path.lower().endswith(".pdf"))


def read_pdf(data: bytes, firm: str, url: str) -> dict[str, str]:
    """One model call over a PDF brief: {title, client, location, description}."""
    attachment = {"media_type": "application/pdf", "data": data}   # llm encodes it
    result, _ = llm.complete_json(
        config.SEARCH_FIRM_PDF_MODEL, PDF_SYSTEM,
        [{"role": "user", "content": f"Search firm: {firm}\nBrief URL: {url}"}], 2048,
        attachments=[attachment], purpose="search firm PDF brief",
        timeout=config.SEARCH_FIRM_PDF_TIMEOUT)
    return {k: _clean(str(result.get(k) or "")) if k != "description" else str(result.get(k) or "").strip()
            for k in ("title", "client", "location", "description")}


def _jsonld_posting(soup) -> dict[str, Any]:
    """The page's JSON-LD JobPosting object, or {}."""
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text() or "")
        except ValueError:
            continue
        nodes = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for node in nodes:
            kind = node.get("@type") if isinstance(node, dict) else None
            if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                return node
    return {}


def _detail_location(soup, rule) -> str:
    """The location a firm's detail page shows: "Harvard Business School |
    Boston, Massachusetts" with {"after": " | "} gives "Boston, Massachusetts"."""
    css, after = (rule, "") if isinstance(rule, str) else (rule["css"], rule.get("after", ""))
    text = _select_text(soup, css)
    if after:
        text = _clean(text.rpartition(after)[2]) if after in text else ""
    return text


def _jsonld_location(posting: dict[str, Any]) -> str:
    place = posting.get("jobLocation")
    place = place[0] if isinstance(place, list) and place else place
    address = place.get("address") if isinstance(place, dict) else None
    if not isinstance(address, dict):
        return ""
    parts = [address.get(k) for k in ("addressLocality", "addressRegion", "addressCountry")]
    return ", ".join(_clean(str(x.get("name") if isinstance(x, dict) else x)) for x in parts if x)


async def read_detail(client: httpx.AsyncClient, p: Posting, firm: dict[str, Any],
                      throttle: HostThrottle, robots: RobotsCache, use_model: bool) -> None:
    response, note = await _get(client, p.url, throttle, robots, firm.get("headers"))
    if note:
        p.read = f"error: {note}"
        return
    if _is_pdf(response, p.url):
        if not use_model:
            p.read = "skipped: pdf (no model)"
            return
        try:
            brief = await asyncio.to_thread(read_pdf, response.content, p.firm, p.url)
        except ApiAccessError:
            raise
        except Exception as exc:                      # noqa: BLE001
            p.read = f"error: pdf {type(exc).__name__}"
            return
        p.description = brief["description"]
        p.client = p.client or brief["client"]
        p.location = p.location or brief["location"]
        if brief["title"] and len(p.title) < 8:       # a link labelled "here"
            p.title = brief["title"]
        p.read = "pdf"
        return
    html = response.text[:config.SEARCH_FIRM_MAX_PAGE_BYTES]
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    posting_ld = _jsonld_posting(soup)
    if CLOSED_RE.search(visible_text(html)):        # page text, scripts excluded
        p.closed, p.read = True, "closed"
        return
    if not p.client and firm.get("detail_client") == "jsonld":
        org = posting_ld.get("hiringOrganization")
        name = _clean(str((org.get("name") if isinstance(org, dict) else org) or ""))
        if name and firm["name"].casefold() not in name.casefold():
            p.client = name                           # never the firm itself
    elif not p.client and firm.get("detail_client"):
        p.client = _select_text(soup, firm["detail_client"])
    # The firm's own selector, then the usual content containers; the first
    # holding real text wins (a page's <main> can be a two-word stub), else
    # the whole page's visible text.
    text = ""
    for selector in [firm.get("detail_text"), "main", "article", "[role=main]"]:
        node = soup.select_one(selector) if selector else None
        candidate = " ".join(node.get_text(" ").split()) if node is not None else ""
        if len(candidate) >= DETAIL_MIN_CHARS:
            text = candidate
            break
    # A script-rendered page (Crelate, ThriveApply) has an empty body; its
    # JSON-LD JobPosting still carries the description.
    if not text and len(_html_text(str(posting_ld.get("description") or ""))) >= DETAIL_MIN_CHARS:
        text = _html_text(str(posting_ld["description"]))
    p.description = (text or visible_text(html))[:config.SEARCH_FIRM_MAX_DESCRIPTION_CHARS]
    if not p.location and firm.get("detail_location"):
        p.location = _detail_location(soup, firm["detail_location"])
    if not p.location:
        p.location = _jsonld_location(posting_ld)
    p.read = "html"


async def read_firm(client: httpx.AsyncClient, firm: dict[str, Any], throttle: HostThrottle,
                    robots: RobotsCache, seen_urls: set[str], deadline: float,
                    details: bool = True, use_model: bool = True) -> FirmResult:
    """One firm's postings. Stops at `deadline` (loop time) with what it has."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    result = FirmResult(firm["name"])
    pages = firm.get("pages") or {}
    urls = [firm["url"]]
    if pages:
        first = int(pages.get("first", 1))
        last = first + int(pages.get("max", config.SEARCH_FIRM_MAX_PAGES)) - 1
        urls = [firm["url"]] + [page_url(firm["url"], pages["param"], n)
                                for n in range(first + 1, last + 1)]
    seen: set[str] = set()
    for i, url in enumerate(urls):
        if loop.time() > deadline:
            result.note = "time_limit"
            break
        response, note = await _get(client, url, throttle, robots, firm.get("headers"))
        if note:
            if i == 0:
                result.note = note
            break
        result.pages += 1
        found = [p for p in parse_list(response.text, str(response.url), firm) if p.url not in seen]
        if not found:
            break                                     # past the last page
        for p in found:
            seen.add(p.url)
            # A firm that names the client only on the detail page settles
            # the employer once that page is read.
            if p.client or not firm.get("detail_client"):
                settle_employer(p, firm)
            p.passed_gate = _title_passes(p.title)
            result.postings.append(p)
        if not pages:
            break

    for p in result.gated:
        if p.read == "list":
            continue                                  # the list reply carried the description
        if not details:
            p.read = "skipped"
            continue
        if state.job_hash(p.url) in seen_urls:
            p.read = "seen"
            result.details_seen += 1
            continue
        if result.details_read >= config.SEARCH_FIRM_MAX_DETAILS or loop.time() > deadline:
            p.read = "skipped: limit"
            result.details_skipped += 1
            continue
        await read_detail(client, p, firm, throttle, robots, use_model)
        result.details_read += 1
        result.pdf_calls += p.read == "pdf"
        if p.kind == "firm" and not p.confidential:
            settle_employer(p, firm)                  # the client the detail page supplied, or none
        # A title read from the brief is gated again.
        p.passed_gate = _title_passes(p.title)
        # A page that loads but carries no description (an archived stub, a
        # script shell) is never scored on its title alone.
        if p.read in ("html", "pdf") and len(p.description.strip()) < DETAIL_MIN_CHARS:
            p.read = "no description"
    closed = [p for p in result.postings if p.closed]
    if closed:
        result.closed = len(closed)
        result.postings = [p for p in result.postings if not p.closed]
    empty = [p for p in result.postings if p.read == "no description"]
    if empty:
        result.no_description = len(empty)
        result.postings = [p for p in result.postings if p.read != "no description"]
    result.note = result.note or "ok"
    result.seconds = round(loop.time() - started, 1)
    return result


async def read_all(firms: list[dict[str, Any]], seen_urls: set[str], details: bool = True,
                   use_model: bool = True, transport: httpx.AsyncBaseTransport | None = None
                   ) -> list[FirmResult]:
    """Every firm at once, each under SEARCH_FIRM_TIME_LIMIT_SECS."""
    throttle = HostThrottle(base_delay=config.SEARCH_FIRM_PAGE_DELAY)
    robots = RobotsCache()
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,application/pdf"}
    limit = config.SEARCH_FIRM_TIME_LIMIT_SECS
    async with httpx.AsyncClient(headers=headers, follow_redirects=True, transport=transport,
                                 timeout=config.SEARCH_FIRM_TIMEOUT) as client:
        loop = asyncio.get_running_loop()

        async def one(firm):
            try:
                # The deadline lets a firm stop between requests and keep what
                # it read; wait_for is the backstop for a request that hangs.
                return await asyncio.wait_for(
                    read_firm(client, firm, throttle, robots, seen_urls, loop.time() + limit,
                              details=details, use_model=use_model),
                    timeout=limit + config.SEARCH_FIRM_TIMEOUT + 5)
            except ApiAccessError:
                raise
            except asyncio.TimeoutError:
                return FirmResult(firm["name"], note="time_limit (nothing kept)", seconds=float(limit))
            except Exception as exc:                  # noqa: BLE001
                return FirmResult(firm["name"], note=f"failed: {type(exc).__name__}: {exc}")

        return list(await asyncio.gather(*(one(f) for f in firms)))


# ------------------------------------------------------------------ to jobs

def employer_of(p: Posting) -> str:
    """What Company shows for this posting."""
    if p.kind == "board":
        return p.client
    return f"{p.client or CONFIDENTIAL} (via {p.firm})"


def to_job(p: Posting, dream_names: set[str]) -> dict[str, Any]:
    description = p.description
    if p.confidential and p.client_note:
        description = f"Client as described by {p.firm}: {p.client_note}.\n\n{description}".strip()
    job = {
        "title": p.title,
        "company": employer_of(p),
        "location": p.location,
        "work_model": _work_model(p.location),
        "comp": p.comp,
        "apply_link": p.url,
        "description": description,
        "date_posted": "",
        "posted_precision": "",
        "source": SOURCE,
        "tier": SOURCE,
        "is_dream_company": bool(p.client) and p.client.casefold() in dream_names,
    }
    if p.kind == "firm":
        # posted_company is what the FIL-10 content key reads: the client, so
        # this posting matches the client's own; for an unnamed client the
        # firm, so two firms' confidential "COO" searches stay apart. Setting
        # it also makes state.name_employer leave Company as written here.
        job["posted_company"] = p.client or f"{CONFIDENTIAL} {p.firm}"
        job["via_firm"] = p.firm
        job["employer_confidential"] = p.confidential
        job["hiring_company"] = p.client
    return job


class FetchResult(list):
    """The jobs, plus the per-firm summary main.py prints in the fetch summary."""

    def __init__(self, jobs=(), summary: str = "") -> None:
        super().__init__(jobs)
        self.summary = summary


def summary_lines(results: list[FirmResult]) -> list[str]:
    lines = []
    for r in results:
        lines.append(f"[SearchFirms] {r.name}: {len(r.postings)} postings, {len(r.gated)} passed the title gate, "
                     f"{r.details_read} detail pages read ({r.pdf_calls} PDF), {r.details_seen} already seen"
                     f"{f', {r.details_skipped} left for the next run' if r.details_skipped else ''}"
                     f"{f', {r.closed} dropped as closed' if r.closed else ''}"
                     f"{f', {r.no_description} dropped with no description' if r.no_description else ''}; "
                     f"{r.pages} list pages in {r.seconds}s; {r.note}")
    return lines


def fetch_all(firms: list[dict[str, Any]] | None = None) -> FetchResult:
    firms = load_firms(firms)
    if not firms:
        print("[SearchFirms] no firms listed; nothing to fetch")
        return FetchResult()
    started = time.monotonic()
    seen_urls = state.load_url_index()
    results = asyncio.run(read_all(firms, seen_urls, use_model=llm.available()))
    for line in summary_lines(results):
        print(line)
    dreams = {n.casefold() for n in profile_loader.dream_companies()}
    jobs = [to_job(p, dreams) for r in results for p in r.gated
            if p.read not in ("seen",) and not p.read.startswith(("error", "skipped"))]
    total = sum(len(r.postings) for r in results)
    gated = sum(len(r.gated) for r in results)
    quiet = [r.name for r in results if not r.postings]
    print(f"[SearchFirms] {len(firms)} firms: {total} postings, {gated} passed the title gate, "
          f"{len(jobs)} new and read, in {time.monotonic() - started:.1f}s")
    summary = f"{len(firms)} firms, {total} postings, {gated} past the title gate, {len(jobs)} new"
    if quiet:
        print(f"[SearchFirms] no postings this run from: {', '.join(quiet)}")
        summary += f"; none from {', '.join(quiet)}"
    return FetchResult(jobs, summary)


# ------------------------------------------------------------------ dry run

def dry_run(firms: list[dict[str, Any]] | None = None, only: str = "", details: bool = True,
            use_model: bool = True, show: str = "all") -> list[FirmResult]:
    """Fetch and print; writes nothing (no state, no email, no Sheet)."""
    firms = load_firms(firms)
    if only:
        firms = [f for f in firms if only.casefold() in f["name"].casefold()]
    if not firms:
        print("[SearchFirms] no firms listed; nothing to fetch")
        return []
    seen_urls = state.load_url_index()
    results = asyncio.run(read_all(firms, seen_urls, details=details,
                                   use_model=use_model and llm.available()))
    for r in results:
        print(f"\n=== {r.name}: {len(r.postings)} postings, {len(r.gated)} pass the title gate "
              f"({r.pages} pages, {r.seconds}s, {r.note})")
        for p in r.postings:
            if show == "gated" and not p.passed_gate:
                continue
            mark = "PASS" if p.passed_gate else "    "
            print(f"  {mark} {employer_of(p)} | {p.title} | {p.location or '-'} | {p.url}"
                  f"{f' | read: {p.read}' if p.read else ''}")
    print()
    for line in summary_lines(results):
        print(line)
    return results


def _cli() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Search firm source (SRC-22): dry run, writes nothing")
    ap.add_argument("--dry-run", action="store_true", required=True)
    ap.add_argument("--firm", default="", help="only firms whose name contains this")
    ap.add_argument("--config", help="a JSON file of firm entries to try instead of the listed firms")
    ap.add_argument("--no-details", action="store_true", help="list pages only: no detail pages, no model call")
    ap.add_argument("--gated", action="store_true", help="print only postings that pass the title gate")
    args = ap.parse_args()
    firms = json.loads(Path(args.config).read_text()) if args.config else None
    dry_run(firms, only=args.firm, details=not args.no_details,
            show="gated" if args.gated else "all")


if __name__ == "__main__":
    _cli()
