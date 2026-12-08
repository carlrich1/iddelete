"""Broker opt-out directory — the knowledge base for the removal engine.

Each entry describes HOW to get a person removed from a specific data
broker. Three channels:

* ``email``  – broker accepts CCPA/deletion requests at a privacy email
               address. These can be sent automatically by
               :mod:`backend.removal_engine` (gated by ``EY_LIVE_REQUESTS``).
* ``form``   – broker requires their own web form. The admin queue
               pre-fills what it can and links the operator straight to it.
* ``manual`` – no reliable self-serve channel; operator judgment needed.

``verified`` means a human has confirmed the channel works recently.
Anything unverified renders with a "verify first" hint in the admin UI.

Keep slugs in sync with ``scanners/mock.py`` (without the ``mock-`` prefix).
"""

from __future__ import annotations

from typing import Optional

# search_url templates may use {first} {last} {city} {state} (lowercased,
# hyphenated where the site expects it).

BROKER_DIRECTORY: dict[str, dict] = {
    "spokeo": {
        "name": "Spokeo",
        "method": "form",
        "opt_out_url": "https://www.spokeo.com/optout",
        "opt_out_email": "privacy@spokeo.com",
        "search_url": "https://www.spokeo.com/{first}-{last}/{state}/{city}",
        "notes": "Form needs the exact profile URL; confirmation link sent to submitter email.",
        "verified": False,
    },
    "whitepages": {
        "name": "WhitePages",
        "method": "form",
        "opt_out_url": "https://www.whitepages.com/suppression-requests",
        "opt_out_email": "support@whitepages.com",
        "search_url": "https://www.whitepages.com/name/{first}-{last}/{city}-{state}",
        "notes": "Suppression flow may require an automated phone verification call.",
        "verified": False,
    },
    "beenverified": {
        "name": "BeenVerified",
        "method": "form",
        "opt_out_url": "https://www.beenverified.com/app/optout/search",
        "opt_out_email": "privacy@beenverified.com",
        "notes": "Same parent covers PeopleLooker / NeighborWho / Ownerly — one request may clear all.",
        "verified": False,
    },
    "peoplelooker": {
        "name": "PeopleLooker",
        "method": "form",
        "opt_out_url": "https://www.beenverified.com/app/optout/search",
        "opt_out_email": "privacy@beenverified.com",
        "notes": "BeenVerified network — use the BeenVerified opt-out.",
        "verified": False,
    },
    "intelius": {
        "name": "Intelius",
        "method": "form",
        "opt_out_url": "https://suppression.peopleconnect.us/login",
        "opt_out_email": "privacy@peopleconnect.us",
        "notes": "PeopleConnect Suppression Center (also TruthFinder, InstantCheckmate, USSearch, ZabaSearch, PeopleSmart, Classmates). Requires email + DOB verification.",
        "verified": False,
    },
    "truthfinder": {
        "name": "TruthFinder",
        "method": "form",
        "opt_out_url": "https://suppression.peopleconnect.us/login",
        "opt_out_email": "privacy@peopleconnect.us",
        "notes": "PeopleConnect network — one suppression covers all their sites.",
        "verified": False,
    },
    "instantcheckmate": {
        "name": "InstantCheckmate",
        "method": "form",
        "opt_out_url": "https://suppression.peopleconnect.us/login",
        "opt_out_email": "privacy@peopleconnect.us",
        "notes": "PeopleConnect network.",
        "verified": False,
    },
    "ussearch": {
        "name": "USSearch",
        "method": "form",
        "opt_out_url": "https://suppression.peopleconnect.us/login",
        "opt_out_email": "privacy@peopleconnect.us",
        "notes": "PeopleConnect network.",
        "verified": False,
    },
    "zabasearch": {
        "name": "ZabaSearch",
        "method": "form",
        "opt_out_url": "https://suppression.peopleconnect.us/login",
        "opt_out_email": "privacy@peopleconnect.us",
        "notes": "PeopleConnect network.",
        "verified": False,
    },
    "peoplesmart": {
        "name": "PeopleSmart",
        "method": "form",
        "opt_out_url": "https://suppression.peopleconnect.us/login",
        "opt_out_email": "privacy@peopleconnect.us",
        "notes": "PeopleConnect network.",
        "verified": False,
    },
    "peopleconnect": {
        "name": "PeopleConnect",
        "method": "form",
        "opt_out_url": "https://suppression.peopleconnect.us/login",
        "opt_out_email": "privacy@peopleconnect.us",
        "notes": "Parent company suppression center.",
        "verified": False,
    },
    "classmates": {
        "name": "ClassMates",
        "method": "form",
        "opt_out_url": "https://suppression.peopleconnect.us/login",
        "opt_out_email": "privacy@peopleconnect.us",
        "notes": "PeopleConnect network.",
        "verified": False,
    },
    "peoplefinder": {
        "name": "PeopleFinder",
        "method": "form",
        "opt_out_url": "https://www.peoplefinders.com/opt-out",
        "opt_out_email": "privacy@peoplefinders.com",
        "notes": "PeopleFinders network also covers PrivateEye.",
        "verified": False,
    },
    "privateeye": {
        "name": "PrivateEye",
        "method": "form",
        "opt_out_url": "https://www.peoplefinders.com/opt-out",
        "opt_out_email": "privacy@peoplefinders.com",
        "notes": "PeopleFinders network — opt out there.",
        "verified": False,
    },
    "radaris": {
        "name": "Radaris",
        "method": "form",
        "opt_out_url": "https://radaris.com/control/privacy",
        "opt_out_email": "support@radaris.com",
        "search_url": "https://radaris.com/p/{first}/{last}/",
        "notes": "Historically requires phone verification; email channel slower but works for CCPA demands.",
        "verified": False,
    },
    "mylife": {
        "name": "MyLife",
        "method": "email",
        "opt_out_url": "https://www.mylife.com/ccpa/index.pubview",
        "opt_out_email": "privacy@mylife.com",
        "notes": "Email deletion request; they also take removals at (888) 704-1900.",
        "verified": False,
    },
    "fastpeoplesearch": {
        "name": "FastPeopleSearch",
        "method": "form",
        "opt_out_url": "https://www.fastpeoplesearch.com/removal",
        "search_url": "https://www.fastpeoplesearch.com/name/{first}-{last}_{city}-{state}",
        "notes": "Self-serve removal with email confirmation; usually clears within 72h.",
        "verified": False,
    },
    "truepeoplesearch": {
        "name": "TruePeopleSearch",
        "method": "form",
        "opt_out_url": "https://www.truepeoplesearch.com/removal",
        "search_url": "https://www.truepeoplesearch.com/results?name={first}%20{last}&citystatezip={city}%2C%20{state}",
        "notes": "Self-serve removal; email confirmation loop.",
        "verified": False,
    },
    "searchpeoplefree": {
        "name": "SearchPeopleFREE",
        "method": "form",
        "opt_out_url": "https://www.searchpeoplefree.com/opt-out",
        "notes": "",
        "verified": False,
    },
    "publicrecordsnow": {
        "name": "PublicRecordsNow",
        "method": "form",
        "opt_out_url": "https://www.publicrecordsnow.com/static/view/optout/",
        "notes": "",
        "verified": False,
    },
    "peekyou": {
        "name": "PeekYou",
        "method": "form",
        "opt_out_url": "https://www.peekyou.com/about/contact/optout/",
        "notes": "Needs the profile's unique ID from its URL.",
        "verified": False,
    },
    "acxiom": {
        "name": "Acxiom",
        "method": "form",
        "opt_out_url": "https://isapps.acxiom.com/optout/optout.aspx",
        "opt_out_email": "consumeradvo@acxiom.com",
        "notes": "Marketing-data giant; opt-out is straightforward but takes weeks to propagate.",
        "verified": False,
    },
    "lexisnexis": {
        "name": "LexisNexis",
        "method": "manual",
        "opt_out_url": "https://optout.lexisnexis.com/",
        "notes": "Information suppression request; may require identity documentation and qualifies only under certain conditions.",
        "verified": False,
    },
    "epsilon": {
        "name": "Epsilon",
        "method": "email",
        "opt_out_url": "https://legal.epsilon.com/dsr/",
        "opt_out_email": "privacy@epsilon.com",
        "notes": "Data-services request portal or privacy email.",
        "verified": False,
    },
    "oracle-data-cloud": {
        "name": "Oracle Data Cloud",
        "method": "manual",
        "opt_out_url": "https://www.oracle.com/legal/privacy/",
        "notes": "Oracle exited the advertising-data business in 2024 — listing likely stale; verify before acting.",
        "verified": False,
    },
    "experian-marketing": {
        "name": "Experian Marketing",
        "method": "form",
        "opt_out_url": "https://www.experian.com/privacy/opting-out",
        "notes": "Marketing-list opt-out (separate from credit files, which cannot be deleted).",
        "verified": False,
    },
    "infotracer": {
        "name": "InfoTracer",
        "method": "form",
        "opt_out_url": "https://infotracer.com/optout/",
        "notes": "",
        "verified": False,
    },
    "usphonebook": {
        "name": "USPhoneBook",
        "method": "form",
        "opt_out_url": "https://www.usphonebook.com/opt-out",
        "notes": "",
        "verified": False,
    },
    "nuwber": {
        "name": "Nuwber",
        "method": "form",
        "opt_out_url": "https://nuwber.com/removal/link",
        "notes": "Paste the profile URL; email confirmation loop.",
        "verified": False,
    },
    "checkpeople": {
        "name": "CheckPeople",
        "method": "form",
        "opt_out_url": "https://www.checkpeople.com/opt-out",
        "notes": "",
        "verified": False,
    },
    "thatsthem": {
        "name": "ThatsThem",
        "method": "form",
        "opt_out_url": "https://thatsthem.com/optout",
        "notes": "",
        "verified": False,
    },
    "advancedbackgroundchecks": {
        "name": "AdvancedBackgroundChecks",
        "method": "form",
        "opt_out_url": "https://www.advancedbackgroundchecks.com/removal",
        "notes": "",
        "verified": False,
    },
    "familytreenow": {
        "name": "FamilyTreeNow",
        "method": "form",
        "opt_out_url": "https://www.familytreenow.com/optout",
        "notes": "",
        "verified": False,
    },
    "searchquarry": {
        "name": "SearchQuarry",
        "method": "form",
        "opt_out_url": "https://www.searchquarry.com/opt-out-form/",
        "opt_out_email": "support@searchquarry.com",
        "notes": "",
        "verified": False,
    },
    "cubib": {
        "name": "Cubib",
        "method": "form",
        "opt_out_url": "https://cubib.com/optout.php",
        "notes": "",
        "verified": False,
    },
    "peoplebyname": {
        "name": "PeopleByName",
        "method": "form",
        "opt_out_url": "https://www.peoplebyname.com/remove.php",
        "notes": "",
        "verified": False,
    },
    "pipl": {
        "name": "Pipl",
        "method": "email",
        "opt_out_url": "https://pipl.com/personal-information-removal-request",
        "opt_out_email": "privacy@pipl.com",
        "notes": "B2B people-search; email CCPA request.",
        "verified": False,
    },
    "mylife-alt": {  # kept for forward-compat; not a mock slug
        "name": "MyLife (alt)",
        "method": "email",
        "opt_out_email": "privacy@mylife.com",
        "notes": "",
        "verified": False,
    },
    "yasni": {
        "name": "Yasni",
        "method": "manual",
        "opt_out_url": "https://www.yasni.com",
        "notes": "Meta-search engine — indexes other sites rather than storing profiles; remove sources first.",
        "verified": False,
    },
    "publicdata": {
        "name": "PublicData",
        "method": "manual",
        "opt_out_url": "https://publicdata.com",
        "notes": "Verify current opt-out channel manually.",
        "verified": False,
    },
    "opencorporates": {
        "name": "OpenCorporates",
        "method": "manual",
        "opt_out_url": "https://opencorporates.com",
        "notes": "Corporate registry data (usually officers/directors); different legal basis — handle case-by-case.",
        "verified": False,
    },
    "blockshopper": {
        "name": "BlockShopper",
        "method": "manual",
        "opt_out_url": "https://blockshopper.com",
        "notes": "Property records; historically resistant to removals — CCPA demand letter via their contact form.",
        "verified": False,
    },
    "courtcasefinder": {
        "name": "CourtCaseFinder",
        "method": "manual",
        "opt_out_url": "https://www.courtcasefinder.com",
        "notes": "Verify current opt-out channel manually.",
        "verified": False,
    },
    "backgroundreport360": {
        "name": "BackgroundReport360",
        "method": "manual",
        "opt_out_url": "https://www.backgroundreport360.com",
        "notes": "Verify current opt-out channel manually.",
        "verified": False,
    },
    "411info": {
        "name": "411.info",
        "method": "manual",
        "opt_out_url": "https://411.info",
        "notes": "Verify current opt-out channel manually.",
        "verified": False,
    },
    "anywho": {
        "name": "AnyWho",
        "method": "manual",
        "opt_out_url": "https://www.anywho.com",
        "notes": "Directory sourced from Whitepages data — suppressing Whitepages usually clears it.",
        "verified": False,
    },
}


def normalize_slug(slug: str) -> str:
    """Map scanner slugs (incl. ``mock-`` prefixed) onto directory keys."""
    return slug[5:] if slug.startswith("mock-") else slug


def broker_info(slug: str) -> Optional[dict]:
    return BROKER_DIRECTORY.get(normalize_slug(slug))


def build_search_url(slug: str, user: dict) -> Optional[str]:
    info = broker_info(slug)
    if not info or not info.get("search_url"):
        return None
    name = (user.get("name") or "").strip().lower()
    parts = name.split(" ", 1)
    first = parts[0] if parts else ""
    last = parts[1].replace(" ", "-") if len(parts) > 1 else ""
    try:
        return info["search_url"].format(
            first=first, last=last,
            city=(user.get("city") or "").strip().lower().replace(" ", "-"),
            state=(user.get("state") or "").strip().lower(),
        )
    except Exception:
        return None
