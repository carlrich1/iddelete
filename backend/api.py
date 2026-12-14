"""Public REST API for the dashboard."""

from __future__ import annotations

import json
import os
import time
from typing import Any

from flask import Blueprint, g, jsonify, request

from .auth import login_required, current_user
from .db import get_db, now
from .scanners import list_scanners, schedule_full_scan

bp = Blueprint("api", __name__, url_prefix="/api")

_FRONTEND_STATUS = {
    "found":  "found",
    "req":    "req",
    "gone":   "gone",
    # "manual" = waiting in the operator queue; nothing has been sent yet,
    # so the customer sees it as still listed / queued, not "in progress".
    "manual": "found",
}


def _exposure_to_dict(row) -> dict:
    return {
        "id": row["id"],
        "broker": row["broker_name"],
        "broker_slug": row["broker_slug"],
        "profileUrl": row["profile_url"],
        "exposed": json.loads(row["exposed_fields"] or "[]"),
        "confidence": row["match_confidence"],
        "status": _FRONTEND_STATUS.get(row["status"], row["status"]),
        "requestedAt": _ts(row["requested_at"]),
        "removedAt": _ts(row["removed_at"]),
        "kind": row["kind"],
        "title": row["title"],
        "snippet": row["snippet"],
    }


def _ts(v):
    if not v:
        return None
    return time.strftime("%Y-%m-%d", time.gmtime(float(v)))


# ----- Profile -------------------------------------------------------------

@bp.patch("/profile")
@login_required
def update_profile():
    data = request.get_json(silent=True) or {}
    fields = ["name", "phone", "dob", "city", "state", "prev_addresses", "aliases"]
    updates, args = [], []
    for f in fields:
        if f in data:
            updates.append(f"{f} = ?")
            args.append(data[f])
    if not updates:
        return jsonify(error="no_fields"), 400
    args.extend([now(), g.user["id"]])
    db = get_db()
    db.execute(f"UPDATE users SET {', '.join(updates)}, updated_at = ? WHERE id = ?", args)
    db.commit()
    return jsonify(ok=True)


@bp.delete("/account")
@login_required
def delete_account():
    db = get_db()
    db.execute("DELETE FROM users WHERE id = ?", (g.user["id"],))
    db.commit()
    return jsonify(ok=True)


# ----- Scan / exposures ----------------------------------------------------

@bp.get("/scan")
@login_required
def list_exposures():
    db = get_db()
    # Confirmed listings only: candidates awaiting review, dismissed
    # candidates and blanket requests are not "exposures we found".
    rows = db.execute(
        "SELECT * FROM exposures WHERE user_id = ? AND kind = 'listing' "
        "AND status IN ('found','manual','req','gone') ORDER BY status, broker_name",
        (g.user["id"],),
    ).fetchall()
    cands = db.execute(
        "SELECT * FROM exposures WHERE user_id = ? AND kind = 'listing' "
        "AND status = 'candidate' ORDER BY match_confidence DESC, broker_name",
        (g.user["id"],),
    ).fetchall()
    from .scanners import detection_mode
    return jsonify(exposures=[_exposure_to_dict(r) for r in rows],
                   candidates=[_exposure_to_dict(r) for r in cands],
                   summary=_summary(rows), detection=detection_mode())


@bp.post("/exposures/<int:exposure_id>/review")
@login_required
def review_candidate(exposure_id: int):
    """Customer answers "Is this you?" for one candidate listing."""
    data = request.get_json(silent=True) or {}
    is_me = bool(data.get("isMe"))
    db = get_db()
    cur = db.execute(
        "UPDATE exposures SET status = ?, last_checked_at = ? "
        "WHERE id = ? AND user_id = ? AND status = 'candidate'",
        ("found" if is_me else "dismissed", now(), exposure_id, g.user["id"]),
    )
    db.commit()
    if cur.rowcount == 0:
        return jsonify(error="not_found"), 404
    return jsonify(ok=True, status="found" if is_me else "dismissed")


@bp.post("/candidates/dismiss-all")
@login_required
def dismiss_all_candidates():
    db = get_db()
    cur = db.execute(
        "UPDATE exposures SET status = 'dismissed', last_checked_at = ? "
        "WHERE user_id = ? AND status = 'candidate'",
        (now(), g.user["id"]),
    )
    db.commit()
    return jsonify(ok=True, dismissed=cur.rowcount)


def _summary(rows):
    out = {"total": len(rows), "found": 0, "req": 0, "gone": 0}
    for r in rows:
        s = _FRONTEND_STATUS.get(r["status"], r["status"])
        if s in out:
            out[s] += 1
    return out


@bp.post("/scan/run")
@login_required
def run_scan():
    schedule_full_scan(g.user["id"])
    return jsonify(ok=True, message="Scan kicked off; refresh in ~30s.")


# ----- Removals ------------------------------------------------------------

@bp.get("/removals")
@login_required
def list_removals():
    db = get_db()
    rows = db.execute(
        """
        SELECT e.*, (
            SELECT r.status FROM removal_requests r
            WHERE r.exposure_id = e.id ORDER BY r.id DESC LIMIT 1
        ) as last_request_status
        FROM exposures e
        WHERE e.user_id = ? AND e.status IN ('req','gone','found','manual')
        ORDER BY
            CASE e.status WHEN 'req' THEN 0 WHEN 'manual' THEN 1
                          WHEN 'found' THEN 2 ELSE 3 END,
            e.broker_name
        """,
        (g.user["id"],),
    ).fetchall()
    out = []
    for r in rows:
        d = _exposure_to_dict(r)
        d["lastRequestStatus"] = r["last_request_status"]
        out.append(d)
    return jsonify(removals=out)


# ----- Authorized-agent consent ---------------------------------------------

@bp.post("/agent/authorize")
@login_required
def authorize_agent():
    """Customer designates ID Delete as their authorized agent for
    deletion/opt-out requests (CCPA §1798.185 agent provisions and
    equivalents). Timestamped; revocable below."""
    db = get_db()
    db.execute("UPDATE users SET agent_authorized_at = ?, updated_at = ? WHERE id = ?",
               (now(), now(), g.user["id"]))
    from .removal_engine import ensure_blanket_requests
    queued = ensure_blanket_requests(db, g.user["id"])
    db.commit()
    return jsonify(ok=True, authorizedAt=now(), requestsQueued=queued)


@bp.delete("/agent/authorize")
@login_required
def revoke_agent():
    db = get_db()
    db.execute("UPDATE users SET agent_authorized_at = NULL, updated_at = ? WHERE id = ?",
               (now(), g.user["id"]))
    db.commit()
    return jsonify(ok=True)


# ----- Brokers catalogue ---------------------------------------------------

@bp.get("/brokers")
def brokers():
    return jsonify(brokers=list_scanners())


# ----- Health --------------------------------------------------------------

@bp.get("/health")
def health():
    db = get_db()
    n_users = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    n_exposures = db.execute("SELECT COUNT(*) FROM exposures").fetchone()[0]
    from .scanners import detection_mode
    return jsonify(ok=True, users=n_users, exposures=n_exposures,
                   scanners=len(list_scanners()), detection=detection_mode())

# ----- Public client config ------------------------------------------------

@bp.get("/config")
def config():
    """Public-safe config the frontend needs (e.g. CAPTCHA sitekey).
    Never include secrets here — this endpoint is unauthenticated."""
    return jsonify(
        turnstile_sitekey=os.environ.get("TURNSTILE_SITEKEY") or None,
    )
