"""Operator (admin) API — the human-in-the-loop removal queue.

Admins are identified by email via the ``EY_ADMIN_EMAILS`` env var
(comma-separated, case-insensitive). No DB flag needed.

The queue returns everything the operator needs to complete an opt-out in
one or two clicks: the broker's opt-out URL/email, a pre-filled demand
letter, a pre-filled broker search link to verify the listing, and the
customer details brokers typically ask for.
"""

from __future__ import annotations

import json
import os
from functools import wraps

from flask import Blueprint, g, jsonify, request

from .auth import current_user
from .brokers import broker_info, build_search_url, normalize_slug
from .db import get_db, now
from .removal_engine import build_optout_email, live_requests_enabled, send_optout_email

bp = Blueprint("admin", __name__, url_prefix="/api/admin")


def _admin_emails() -> set[str]:
    raw = os.environ.get("EY_ADMIN_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        u = current_user()
        if not u:
            return jsonify(error="auth_required"), 401
        if u["email"].lower() not in _admin_emails():
            return jsonify(error="forbidden"), 403
        g.user = u
        return fn(*args, **kwargs)
    return wrapper


@bp.get("/queue")
@admin_required
def queue():
    """All exposures needing operator action, grouped per customer."""
    db = get_db()
    rows = db.execute(
        """
        SELECT e.*, u.name AS user_name, u.email AS user_email, u.phone,
               u.dob, u.city, u.state, u.agent_authorized_at,
               (SELECT COUNT(*) FROM removal_requests r WHERE r.exposure_id = e.id) AS attempts,
               (SELECT r.sent_at FROM removal_requests r WHERE r.exposure_id = e.id
                ORDER BY r.id DESC LIMIT 1) AS last_attempt_at
        FROM exposures e JOIN users u ON u.id = e.user_id
        WHERE e.status IN ('found','manual','req')
        ORDER BY u.id, CASE e.status WHEN 'manual' THEN 0 WHEN 'found' THEN 1 ELSE 2 END,
                 e.broker_name
        """
    ).fetchall()

    users: dict[int, dict] = {}
    for r in rows:
        uid = r["user_id"]
        u = users.setdefault(uid, {
            "userId": uid,
            "name": r["user_name"],
            "email": r["user_email"],
            "phone": r["phone"],
            "dob": r["dob"],
            "city": r["city"],
            "state": r["state"],
            "agentAuthorized": bool(r["agent_authorized_at"]),
            "items": [],
        })
        info = broker_info(r["broker_slug"]) or {}
        user_ctx = {"name": r["user_name"], "email": r["user_email"],
                    "city": r["city"], "state": r["state"],
                    "agent_authorized_at": r["agent_authorized_at"]}
        subject = body = None
        if info.get("opt_out_email"):
            subject, body = build_optout_email(
                user_ctx, {"profile_url": r["profile_url"]}, info)
        u["items"].append({
            "exposureId": r["id"],
            "broker": r["broker_name"],
            "brokerSlug": normalize_slug(r["broker_slug"]),
            "isMock": r["broker_slug"].startswith("mock-"),
            "kind": r["kind"],
            "status": r["status"],
            "profileUrl": r["profile_url"],
            "exposed": json.loads(r["exposed_fields"] or "[]"),
            "attempts": r["attempts"],
            "lastAttemptAt": r["last_attempt_at"],
            "method": info.get("method", "manual"),
            "optOutUrl": info.get("opt_out_url"),
            "optOutEmail": info.get("opt_out_email"),
            "notes": info.get("notes", ""),
            "verified": info.get("verified", False),
            "searchUrl": build_search_url(r["broker_slug"], user_ctx),
            "emailSubject": subject,
            "emailBody": body,
        })

    return jsonify(
        users=list(users.values()),
        liveRequests=live_requests_enabled(),
        totals={
            "customers": len(users),
            "pending": sum(1 for r in rows if r["status"] in ("found", "manual")),
            "inProgress": sum(1 for r in rows if r["status"] == "req"),
        },
    )


@bp.post("/exposures/<int:exposure_id>/status")
@admin_required
def set_status(exposure_id: int):
    """Operator marks an exposure: submitted (req), removed (gone), or failed."""
    data = request.get_json(silent=True) or {}
    new_status = data.get("status")
    note = (data.get("note") or "").strip()
    if new_status not in {"req", "gone", "failed", "found"}:
        return jsonify(error="bad_status"), 400

    db = get_db()
    row = db.execute("SELECT * FROM exposures WHERE id = ?", (exposure_id,)).fetchone()
    if row is None:
        return jsonify(error="not_found"), 404

    attempt = db.execute(
        "SELECT COUNT(*) FROM removal_requests WHERE exposure_id = ?",
        (exposure_id,),
    ).fetchone()[0] + 1
    db.execute(
        "INSERT INTO removal_requests(exposure_id, attempt_num, sent_at, status, "
        "response_body, reference, method) VALUES (?,?,?,?,?,?,?)",
        (exposure_id, attempt, now(),
         {"req": "submitted", "gone": "confirmed_removed", "failed": "failed",
          "found": "reopened"}[new_status],
         note or f"Operator set status to {new_status}.", None, "manual"),
    )
    if new_status == "req":
        db.execute("UPDATE exposures SET status='req', requested_at=?, last_checked_at=? WHERE id=?",
                   (now(), now(), exposure_id))
    elif new_status == "gone":
        db.execute("UPDATE exposures SET status='gone', removed_at=?, last_checked_at=? WHERE id=?",
                   (now(), now(), exposure_id))
        # Tell the customer the good news.
        try:
            u = db.execute("SELECT email FROM users WHERE id = ?", (row["user_id"],)).fetchone()
            remaining = db.execute(
                "SELECT COUNT(*) FROM exposures WHERE user_id = ? AND status IN ('found','req','manual')",
                (row["user_id"],),
            ).fetchone()[0]
            exposed = json.loads(row["exposed_fields"] or "[]")
            from .mailer import notify, site_url
            notify(user_id=row["user_id"], user_email=u["email"] if u else "",
                   kind="removed", short_body=f"Removed from {row['broker_name']}.",
                   template="removal_confirmed",
                   context={"broker_name": row["broker_name"],
                            "exposed_fields": ", ".join(exposed),
                            "remaining": remaining,
                            "dashboard_url": f"{site_url()}/removals.html"},
                   conn=db)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("removal notify failed")
    else:
        db.execute("UPDATE exposures SET status=?, last_checked_at=? WHERE id=?",
                   (new_status, now(), exposure_id))
    db.commit()
    return jsonify(ok=True)


@bp.post("/exposures/<int:exposure_id>/email")
@admin_required
def send_email(exposure_id: int):
    """Send (or dry-run) the pre-built demand letter for one exposure."""
    db = get_db()
    result = send_optout_email(exposure_id, conn=db)
    return jsonify(**result)


@bp.get("/stats")
@admin_required
def stats():
    db = get_db()
    def q(sql, *a):
        return db.execute(sql, a).fetchone()[0]
    return jsonify(
        users=q("SELECT COUNT(*) FROM users"),
        agentAuthorized=q("SELECT COUNT(*) FROM users WHERE agent_authorized_at IS NOT NULL"),
        exposuresPending=q("SELECT COUNT(*) FROM exposures WHERE status IN ('found','manual')"),
        exposuresInProgress=q("SELECT COUNT(*) FROM exposures WHERE status = 'req'"),
        exposuresRemoved=q("SELECT COUNT(*) FROM exposures WHERE status = 'gone'"),
        requestsSent=q("SELECT COUNT(*) FROM removal_requests"),
        liveRequests=live_requests_enabled(),
    )
