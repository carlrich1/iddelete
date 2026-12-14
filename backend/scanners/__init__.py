"""Scanner registry and dispatcher.

Each scanner is a subclass of ``BaseScanner`` registered via ``register()``.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Iterable, Type

from .base import BaseScanner, ScannerError
from ..db import standalone_connection, now

log = logging.getLogger(__name__)

_REGISTRY: list[Type[BaseScanner]] = []


def register(cls: Type[BaseScanner]) -> Type[BaseScanner]:
    if cls.slug in (c.slug for c in _REGISTRY):
        log.warning("Scanner with slug %r already registered; replacing", cls.slug)
        _REGISTRY[:] = [c for c in _REGISTRY if c.slug != cls.slug]
    _REGISTRY.append(cls)
    return cls


def registered() -> list[Type[BaseScanner]]:
    return list(_REGISTRY)


# Detection mode
# ---------------
# * BRAVE_SEARCH_API_KEY set  -> REAL detection via a public search index
#   (scanners/search_index.py). Mock scanners are NOT registered, so
#   customers only ever see listings that were actually found.
# * otherwise                 -> mock scanners (demo data for development).
REAL_DETECTION = bool(os.environ.get("BRAVE_SEARCH_API_KEY"))

if REAL_DETECTION:
    from . import search_index  # noqa: E402
    search_index.register_all()
else:
    from . import mock  # noqa: E402,F401


def detection_mode() -> str:
    return "search_index" if REAL_DETECTION else "mock"


# Legacy direct-to-broker skeletons (do not work; kept dormant).
if os.environ.get("EY_REAL_SCANNERS") == "1" and not REAL_DETECTION:
    try:
        from . import whitepages  # noqa: F401
        from . import spokeo      # noqa: F401
        from . import beenverified  # noqa: F401
    except Exception as e:
        log.exception("Failed to load real scanners: %s", e)


def _identifiers_for(user_row) -> dict:
    name = (user_row["name"] or "").strip()
    parts = name.split(" ", 1)
    return {
        "name": name,
        "first_name": parts[0] if parts else "",
        "last_name": parts[1] if len(parts) > 1 else "",
        "email": user_row["email"],
        "phone": user_row["phone"] or "",
        "city": user_row["city"] or "",
        "state": user_row["state"] or "",
        "dob": user_row["dob"] or "",
        # First address on file (the profile stores it in prev_addresses).
        "address": _first_address(user_row["prev_addresses"]),
    }


def _first_address(raw) -> str:
    if not raw:
        return ""
    raw = str(raw).strip()
    if raw.startswith("["):
        try:
            items = json.loads(raw)
            return str(items[0]) if items else ""
        except Exception:
            return ""
    return raw.splitlines()[0] if raw else ""


def run_full_scan(user_id: int) -> None:
    """Run every registered scanner for a single user, recording results."""
    with standalone_connection() as conn:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            log.warning("run_full_scan: user %d not found", user_id)
            return

        ident = _identifiers_for(user)
        if REAL_DETECTION:
            # Drop any demo (mock) exposures left from before real detection
            # was switched on, so the report only contains real findings.
            conn.execute(
                "DELETE FROM exposures WHERE user_id = ? AND broker_slug LIKE 'mock-%'",
                (user_id,),
            )
        run = conn.execute(
            "INSERT INTO scan_runs(user_id, started_at, status) VALUES (?,?,?)",
            (user_id, now(), "running"),
        )
        scan_run_id = run.lastrowid
        conn.commit()

        new_count = 0
        candidate_count = 0
        scan_started = now()
        clean_slugs: list[str] = []   # scanners that finished without error
        scanners = registered()
        log.info("Scanning user %d across %d brokers", user_id, len(scanners))

        for cls in scanners:
            scanner = cls()
            try:
                matches = scanner.search(ident)
            except ScannerError as e:
                log.warning("[%s] search failed: %s", scanner.slug, e)
                continue
            except Exception as e:
                log.exception("[%s] unexpected error: %s", scanner.slug, e)
                continue

            for m in matches:
                exposed_json = json.dumps(m.get("exposed_fields", []))
                status = m.get("status", "found")   # "found" or "candidate"
                try:
                    conn.execute(
                        "INSERT INTO exposures(user_id, broker_slug, broker_name, profile_url, "
                        "exposed_fields, match_confidence, status, last_checked_at, created_at, "
                        "kind, title, snippet) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (user_id, scanner.slug, scanner.name, m.get("profile_url"),
                         exposed_json, m.get("match_confidence", 0.9), status, now(), now(),
                         "listing", m.get("title"), m.get("snippet")),
                    )
                    if status == "candidate":
                        candidate_count += 1
                    else:
                        new_count += 1
                except Exception:
                    # Already on file. Refresh it, and promote a candidate to
                    # "found" if this scan turned up hard evidence. A listing
                    # the customer dismissed, or one already in the removal
                    # flow, keeps its status.
                    conn.execute(
                        "UPDATE exposures SET last_checked_at = ?, title = ?, snippet = ?, "
                        "exposed_fields = CASE WHEN status = 'candidate' THEN ? ELSE exposed_fields END, "
                        "match_confidence = CASE WHEN status = 'candidate' THEN ? ELSE match_confidence END, "
                        "status = CASE WHEN status = 'candidate' AND ? = 'found' THEN 'found' ELSE status END "
                        "WHERE user_id = ? AND broker_slug = ? AND kind = 'listing' "
                        "AND COALESCE(profile_url,'') = COALESCE(?,'')",
                        (now(), m.get("title"), m.get("snippet"), exposed_json,
                         m.get("match_confidence", 0.9), status,
                         user_id, scanner.slug, m.get("profile_url")),
                    )
            clean_slugs.append(scanner.slug)
            time.sleep(scanner.rate_limit_seconds)

        if REAL_DETECTION and clean_slugs:
            # Listings we reported before but no longer find — and have not
            # yet sent a removal request for — are dropped, so the report
            # always reflects the latest real scan. Sites whose search
            # errored this run are left untouched.
            marks = ",".join("?" * len(clean_slugs))
            conn.execute(
                f"DELETE FROM exposures WHERE user_id = ? AND kind = 'listing' "
                f"AND status IN ('found','manual','candidate') "
                f"AND last_checked_at < ? AND broker_slug IN ({marks})",
                (user_id, scan_started, *clean_slugs),
            )

        conn.execute(
            "UPDATE scan_runs SET finished_at = ?, brokers_scanned = ?, "
            "new_exposures = ?, status = ? WHERE id = ?",
            (now(), len(scanners), new_count, "complete", scan_run_id),
        )
        conn.commit()
        log.info("Scan for user %d complete: %d confirmed, %d candidates",
                 user_id, new_count, candidate_count)

        # Authorized customers also get a deletion request filed with every
        # broker channel, whether or not a listing was located.
        try:
            from ..removal_engine import ensure_blanket_requests
            ensure_blanket_requests(conn, user_id)
            conn.commit()
        except Exception:
            log.exception("ensure_blanket_requests failed for user %d", user_id)

        try:
            from ..mailer import notify, site_url
            notify(
                user_id=user_id, user_email=user["email"], kind="scan_complete",
                short_body=(f"Scan complete - {new_count} confirmed listing(s), "
                            f"{candidate_count} possible match(es) to review."),
                template="scan_complete",
                context={"brokers_scanned": len(scanners), "found_count": new_count,
                         "candidate_count": candidate_count,
                         "dashboard_url": f"{site_url()}/dashboard.html"},
                conn=conn,
            )
            conn.commit()
        except Exception:
            log.exception("scan_complete notify failed")


def schedule_full_scan(user_id: int) -> None:
    t = threading.Thread(target=run_full_scan, args=(user_id,), daemon=True)
    t.start()


def list_scanners() -> list[dict]:
    """Public-safe metadata about all registered scanners (for /api/brokers)."""
    out = []
    for cls in registered():
        out.append({
            "slug": cls.slug,
            "name": cls.name,
            "homepage": cls.homepage,
            "removal_url": cls.removal_url,
        })
    return out
