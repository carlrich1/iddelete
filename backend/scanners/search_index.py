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


def middle_name(full_name: str) -> str:
    parts = [p for p in re.sub(r"[^A-Za-z' -]", " ", full_name or "").split() if p]
    parts = [p for p in parts if p.lower().strip(".") not in {"jr", "sr", "ii", "iii", "iv"}]
    return parts[1].lower() if len(parts) >= 3 else ""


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


# URL shapes that are never one person's profile (reunion lists, phone or
# property lookups). Address pages are handled separately by street match.
_NON_PROFILE_PATH = re.compile(r"/(reunions?|phone|property|properties|blog|help|faq|opt-?out|directory)(/|$)", re.I)
_ADDRESS_PATH = re.compile(r"/address(es)?/", re.I)


def street_key(address: str) -> str:
    """'2803 Cedar Lake, Richmond, Tx 77406' -> '2803 cedar lake'. '' if unusable."""
    first = (address or "").split(",")[0]
    key = _norm(first).strip()
    parts = key.split()
    if len(parts) < 2 or not parts[0].isdigit():
        return ""
    return key


def _other_state_in_url(url: str, abbr: str, full: str) -> bool:
    """True when the URL path names a US state that is not the customer's."""
    path = _norm(urlparse(url).path)
    for ab, name in STATE_NAMES.items():
        ab = ab.lower()
        if ab == abbr:
            continue
        if f" {name} " in path:
            return True
        # two-letter codes only count at the end of a path segment (…-OR, /ky/)
        if re.search(rf"[-_/]{ab}(/|$|\?)", urlparse(url).path.lower()):
            return True
    return False


def evaluate_result(result: dict, *, first: str, last: str, city: str,
                    state: str, domain: str, middle: str = "",
                    street: str = "", phone: str = "") -> dict | None:
    """Decide whether one search result is this person's listing.

    Deliberately strict — a wrong "we found you" is worse than a miss:

    * the page's own title or URL (not just the snippet) must carry the
      first AND last name;
    * when we know the customer's city, the title or URL must carry it too,
      and the URL must not point at a different state;
    * address / reunion / phone-lookup pages are rejected unless the page is
      for the customer's own street address.

    Returns a match dict (BaseScanner shape) or None.
    """
    url = result.get("url") or ""
    if not url or not _host_matches(url, domain):
        return None
    title = result.get("title") or ""
    desc = result.get("description") or ""
    head = _norm(f"{title} {url}")
    hay = _norm(f"{title} {url} {desc}")
    path = urlparse(url).path

    abbr, full = state_forms(state)
    city_n = _norm(city).strip()
    street_hit = bool(street) and f" {street} " in hay

    # --- the customer's own address page -----------------------------------
    if _ADDRESS_PATH.search(path):
        if not (street and f" {street} " in head):
            return None
        fields = ["Home address"]
        if f" {first} " in hay and f" {last} " in hay:
            fields.insert(0, "Full name")
        return {"profile_url": url, "exposed_fields": fields,
                "match_confidence": 0.95}

    if _NON_PROFILE_PATH.search(path):
        return None

    # --- name must be in the title or URL itself ---------------------------
    if f" {first} " not in head or f" {last} " not in head:
        return None

    # --- location -----------------------------------------------------------
    if abbr and _other_state_in_url(url, abbr, full):
        return None
    city_head = bool(city_n) and f" {city_n} " in head
    state_any = bool(abbr) and (f" {abbr} " in hay or f" {full} " in hay)
    if city_n:
        if not city_head:
            return None
        if abbr and not state_any:
            return None
    elif abbr:
        if not (f" {abbr} " in head or f" {full} " in head):
            return None

    # --- corroborating evidence --------------------------------------------
    digits = re.sub(r"\D", "", phone or "")
    phone_hit = len(digits) >= 10 and digits[-10:] in re.sub(r"\D", "", f"{title} {desc}")
    middle_hit = bool(middle) and (
        f" {first} {middle} {last} " in hay or f" {first} {middle[0]} {last} " in hay)

    if not (city_n or abbr):
        confidence = 0.5            # no location on file: name-only match
    elif street_hit or phone_hit:
        confidence = 0.97
    elif middle_hit:
        confidence = 0.9
    elif city_n:
        confidence = 0.8
    else:
        confidence = 0.6            # state-level only

    fields = ["Full name"]
    if city_n or abbr:
        fields.append("City / state")
    if street_hit and "Home address" not in fields:
        fields.append("Home address")
    if phone_hit:
        fields.append("Phone number")
    low = f"{title} {desc}".lower()
    for label, needles in _FIELD_HINTS:
        if label not in fields and any(n in low for n in needles):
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
    return out[:MAX_MATCHES_PER_SITE]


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
        name = identifiers.get("name", "")
        first, last = split_name(name)
        if not first or not last:
            return []                 # can't search safely without a full name
        city = identifiers.get("city", "") or ""
        state = identifiers.get("state", "") or ""
        street = street_key(identifiers.get("address", "") or "")
        who = dict(first=first, last=last, city=city, state=state,
                   domain=self.domain, middle=middle_name(name),
                   street=street, phone=identifiers.get("phone", "") or "")

        results = brave_search(build_query(first, last, city, state, self.domain))
        if street:
            # Second query: the customer's own street address on this site.
            import time as _t
            _t.sleep(self.rate_limit_seconds)
            abbr, _ = state_forms(state)
            q = f'"{street.title()}" {city} {abbr.upper()} site:{self.domain}'.replace("  ", " ")
            try:
                results = results + brave_search(q)
            except ScannerError as e:
                log.warning("[%s] address query failed: %s", self.slug, e)
        return pick_matches(results, **who)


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
