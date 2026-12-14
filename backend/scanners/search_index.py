"""Real detection via a public search index — no broker scraping.

Instead of fetching people-search sites directly (their Terms forbid
automated access, and they block bots), we ask a licensed web-search API
which profile pages those sites have *published to the open web* for this
person. One query per site::

    "First Last" City ST site:spokeo.com

A result counts as a match only when the page's title / URL / snippet
contains the person's first AND last name and — when the customer gave us a
city or state — their location too. That keeps a "John Smith" in another
state out of the report.

Honest limits (keep these in mind when reading results):

* It only sees pages the search engine has indexed. A listing can exist on
  a broker without being indexed, so "not found" means "no public indexed
  page", not "the broker has nothing".
* Brokers with no public profile pages at all (Acxiom, LexisNexis, Epsilon,
  Oracle, Experian) cannot be detected this way and are deliberately not in
  ``SITES``. Those are handled by blanket deletion requests / DROP instead.

Enabled by setting ``BRAVE_SEARCH_API_KEY``. When enabled, the mock
scanners are NOT registered (see ``scanners/__init__.py``).
"""

from __future__ import annotations

import logging
import os
import re
from urllib.parse import urlparse

import requests

from .base import BaseScanner, ScannerError
from . import register
from ..brokers import broker_info

log = logging.getLogger(__name__)

API_URL = "https://api.search.brave.com/res/v1/web/search"
API_KEY_ENV = "BRAVE_SEARCH_API_KEY"
TIMEOUT_SECONDS = 15
RESULTS_PER_QUERY = 10
MAX_MATCHES_PER_SITE = 2

# (directory slug, domain that hosts public profile pages)
# Slugs MUST be keys of brokers.BROKER_DIRECTORY so the removal engine and
# admin queue know how to opt out of whatever we detect here.
SITES: list[tuple[str, str]] = [
    ("spokeo", "spokeo.com"),
    ("whitepages", "whitepages.com"),
    ("beenverified", "beenverified.com"),
    ("peoplelooker", "peoplelooker.com"),
    ("intelius", "intelius.com"),
    ("truthfinder", "truthfinder.com"),
    ("instantcheckmate", "instantcheckmate.com"),
    ("ussearch", "ussearch.com"),
    ("zabasearch", "zabasearch.com"),
    ("peoplesmart", "peoplesmart.com"),
    ("classmates", "classmates.com"),
    ("peoplefinder", "peoplefinders.com"),
    ("privateeye", "privateeye.com"),
    ("radaris", "radaris.com"),
    ("mylife", "mylife.com"),
    ("fastpeoplesearch", "fastpeoplesearch.com"),
    ("truepeoplesearch", "truepeoplesearch.com"),
    ("searchpeoplefree", "searchpeoplefree.com"),
    ("publicrecordsnow", "publicrecordsnow.com"),
    ("peekyou", "peekyou.com"),
    ("infotracer", "infotracer.com"),
    ("usphonebook", "usphonebook.com"),
    ("nuwber", "nuwber.com"),
    ("checkpeople", "checkpeople.com"),
    ("thatsthem", "thatsthem.com"),
    ("advancedbackgroundchecks", "advancedbackgroundchecks.com"),
    ("familytreenow", "familytreenow.com"),
    ("searchquarry", "searchquarry.com"),
    ("cubib", "cubib.com"),
    ("peoplebyname", "peoplebyname.com"),
    ("blockshopper", "blockshopper.com"),
    ("411info", "411.info"),
    ("anywho", "anywho.com"),
]

STATE_NAMES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas",
    "CA": "california", "CO": "colorado", "CT": "connecticut", "DE": "delaware",
    "FL": "florida", "GA": "georgia", "HI": "hawaii", "ID": "idaho",
    "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas",
    "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland",
    "MA": "massachusetts", "MI": "michigan", "MN": "minnesota",
    "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska",
    "NV": "nevada", "NH": "new hampshire", "NJ": "new jersey",
    "NM": "new mexico", "NY": "new york", "NC": "north carolina",
    "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon",
    "PA": "pennsylvania", "RI": "rhode island", "SC": "south carolina",
    "SD": "south dakota", "TN": "tennessee", "TX": "texas", "UT": "utah",
    "VT": "vermont", "VA": "virginia", "WA": "washington",
    "WV": "west virginia", "WI": "wisconsin", "WY": "wyoming",
    "DC": "district of columbia",
}
_NAME_TO_ABBR = {v: k for k, v in STATE_NAMES.items()}

# Words in a result snippet -> the field label we show the customer.
_FIELD_HINTS = [
    ("Home address", ("address", "lives at", "lives in", "resides")),
    ("Phone number", ("phone", "cell", "landline")),
    ("Email", ("email", "e-mail")),
    ("Age", ("age ", "age:", "years old", "born")),
    ("Relatives", ("relative", "family member", "related to", "associates")),
    ("Property records", ("property", "home value")),
]


def enabled() -> bool:
    return bool(os.environ.get(API_KEY_ENV))


# ---------------------------------------------------------------------------
# Pure helpers (unit-testable, no network)
# ---------------------------------------------------------------------------

def _norm(text: str) -> str:
    """Lowercase, strip tags, turn every run of non-alphanumerics into a space."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    return " " + re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() + " "


def split_name(full_name: str) -> tuple[str, str]:
    """('William Carl Richards') -> ('william', 'richards'). Drops suffixes."""
    parts = [p for p in re.sub(r"[^A-Za-z' -]", " ", full_name or "").split() if p]
    parts = [p for p in parts if p.lower().strip(".") not in {"jr", "sr", "ii", "iii", "iv"}]
    if len(parts) < 2:
        return ("", "")
    return (parts[0].lower(), parts[-1].lower())


def state_forms(state: str) -> tuple[str, str]:
    """Return (abbr_lower, full_name_lower) for 'TX' or 'Texas'; ('','') if unknown."""
    s = (state or "").strip()
    if not s:
        return ("", "")
    if s.upper() in STATE_NAMES:
        return (s.lower(), STATE_NAMES[s.upper()])
    if s.lower() in _NAME_TO_ABBR:
        return (_NAME_TO_ABBR[s.lower()].lower(), s.lower())
    return ("", "")


def build_query(first: str, last: str, city: str, state: str, domain: str) -> str:
    bits = [f'"{first.title()} {last.title()}"']
    if city:
        bits.append(city.strip())
    abbr, _ = state_forms(state)
    if abbr:
        bits.append(abbr.upper())
    bits.append(f"site:{domain}")
    return " ".join(bits)


def _host_matches(url: str, domain: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == domain or host.endswith("." + domain)


def evaluate_result(result: dict, *, first: str, last: str, city: str,
                    state: str, domain: str) -> dict | None:
    """Decide whether one search result is this person's listing.

    Returns a match dict (BaseScanner shape) or None.
    """
    url = result.get("url") or ""
    if not url or not _host_matches(url, domain):
        return None
    title = result.get("title") or ""
    desc = result.get("description") or ""
    hay = _norm(f"{title} {url} {desc}")
    head = _norm(f"{title} {url}")

    # Name: both tokens must appear as whole words.
    if f" {first} " not in hay or f" {last} " not in hay:
        return None
    name_in_head = f" {first} " in head and f" {last} " in head

    # Location: required whenever the customer told us where they live.
    abbr, full = state_forms(state)
    city_n = _norm(city).strip()
    city_hit = bool(city_n) and f" {city_n} " in hay
    state_hit = bool(abbr) and (f" {abbr} " in hay or f" {full} " in hay)
    has_location = bool(city_n or abbr)
    if has_location and not (city_hit or state_hit):
        return None

    if city_hit and name_in_head:
        confidence = 0.95
    elif city_hit:
        confidence = 0.85
    elif state_hit and name_in_head:
        confidence = 0.75
    elif state_hit:
        confidence = 0.65
    else:  # customer gave no location; name-only match
        confidence = 0.5

    fields = ["Full name"]
    if city_hit or state_hit:
        fields.append("City / state")
    low = f"{title} {desc}".lower()
    for label, needles in _FIELD_HINTS:
        if any(n in low for n in needles):
            fields.append(label)

    return {"profile_url": url, "exposed_fields": fields,
            "match_confidence": confidence}


def pick_matches(results: list[dict], **who) -> list[dict]:
    """Best few distinct matches from one site's results."""
    seen, out = set(), []
    for r in results:
        m = evaluate_result(r, **who)
        if not m:
            continue
        key = m["profile_url"].split("?")[0].rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        out.append(m)
    out.sort(key=lambda m: m["match_confidence"], reverse=True)
    # Always keep the best match; keep extras only when they are city-level
    # matches, so state-wide "people named X" index pages don't pad the report.
    return [m for i, m in enumerate(out[:MAX_MATCHES_PER_SITE])
            if i == 0 or m["match_confidence"] >= 0.85]


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------

def brave_search(query: str) -> list[dict]:
    key = os.environ.get(API_KEY_ENV)
    if not key:
        raise ScannerError("search API key not configured")
    try:
        resp = requests.get(
            API_URL,
            headers={"X-Subscription-Token": key, "Accept": "application/json"},
            params={"q": query, "count": RESULTS_PER_QUERY, "country": "us",
                    "safesearch": "off", "text_decorations": "false"},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException as e:
        raise ScannerError(f"search request failed: {e}") from e
    if resp.status_code == 429:
        raise ScannerError("search API rate limit hit")
    if resp.status_code in (401, 403):
        raise ScannerError(f"search API rejected the key (HTTP {resp.status_code})")
    if resp.status_code != 200:
        raise ScannerError(f"search API HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as e:
        raise ScannerError("search API returned non-JSON") from e
    return (data.get("web") or {}).get("results") or []


# ---------------------------------------------------------------------------
# Scanner classes — one per site, slug == broker directory key
# ---------------------------------------------------------------------------

class SearchIndexScanner(BaseScanner):
    domain: str = ""
    rate_limit_seconds = 1.1          # stay under the API's per-second cap
    manual_removal_only = True        # removals go via the removal engine/queue

    def search(self, identifiers: dict) -> list[dict]:
        first, last = split_name(identifiers.get("name", ""))
        if not first or not last:
            return []                 # can't search safely without a full name
        city = identifiers.get("city", "") or ""
        state = identifiers.get("state", "") or ""
        query = build_query(first, last, city, state, self.domain)
        results = brave_search(query)
        return pick_matches(results, first=first, last=last, city=city,
                            state=state, domain=self.domain)


def _make(slug: str, domain: str):
    info = broker_info(slug)
    if not info:
        log.warning("search_index: %r is not in the broker directory; skipped", slug)
        return None
    cls = type(f"SearchIndex_{slug.replace('-', '_')}", (SearchIndexScanner,), {
        "slug": slug,
        "name": info["name"],
        "domain": domain,
        "homepage": f"https://www.{domain}",
        "removal_url": info.get("opt_out_url") or f"https://www.{domain}",
    })
    return cls


def register_all() -> int:
    n = 0
    for slug, domain in SITES:
        cls = _make(slug, domain)
        if cls is not None:
            register(cls)
            n += 1
    log.info("search_index: %d real detection scanners registered", n)
    return n
