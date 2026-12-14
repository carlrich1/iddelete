"""Removal engine — legally-backed opt-out requests, not scrapers.

Two delivery paths:

1. **Automated email** — for brokers whose directory entry has an
   ``opt_out_email`` and ``method == "email"``, we send a CCPA/state-law
   deletion demand as the customer's authorized agent. The scheduled job
   only fires for users who granted agent authorization
   (``users.agent_authorized_at``) and NEVER for mock exposures.
2. **Admin queue** — everything else lands in the operator queue
   (see :mod:`backend.admin`) with a pre-filled email/form so a human can
   complete it in a couple of clicks.

Safety: no email leaves the building unless ``EY_LIVE_REQUESTS=1``.
Dry-runs are recorded in ``removal_requests`` with method ``email_dryrun``.
"""

from __future__ import annotations

import logging
import os
import time

from .brokers import BROKER_DIRECTORY, broker_info, normalize_slug
from .db import standalone_connection, now

log = logging.getLogger(__name__)

FROM_NAME = "ID Delete Privacy Operations"


def live_requests_enabled() -> bool:
    return os.environ.get("EY_LIVE_REQUESTS") == "1"


# ---------------------------------------------------------------------------
# Email construction
# ---------------------------------------------------------------------------

def build_optout_email(user: dict, exposure: dict, info: dict) -> tuple[str, str]:
    """Return (subject, plain-text body) for a deletion demand."""
    name = (user.get("name") or "").strip() or user.get("email", "")
    city = (user.get("city") or "").strip()
    state = (user.get("state") or "").strip()
    location = ", ".join(x for x in (city, state) if x)
    profile_url = exposure.get("profile_url") or ""
    authorized_at = user.get("agent_authorized_at")
    auth_date = (
        time.strftime("%B %d, %Y", time.gmtime(float(authorized_at)))
        if authorized_at else None
    )

    subject = f"Deletion / opt-out request for {name} (submitted by authorized agent)"

    lines = [
        f"To the privacy team at {info['name']},",
        "",
        "We are writing on behalf of the consumer identified below to request "
        "the deletion and suppression of their personal information from your "
        "databases and public-facing websites, pursuant to applicable state "
        "privacy law (including, where applicable, the California Consumer "
        "Privacy Act, Cal. Civ. Code § 1798.105, and equivalent statutes in "
        "other states).",
        "",
        "Consumer to be removed:",
        f"  Full name: {name}",
    ]
    if location:
        lines.append(f"  Location:  {location}")
    if user.get("email"):
        lines.append(f"  Email:     {user['email']}")
    if profile_url:
        lines.append(f"  Listing:   {profile_url}")
    lines += [
        "",
        "ID Delete (iddelete.com) acts as this consumer's authorized agent"
        + (f"; written authorization was granted on {auth_date} and is on file. "
           if auth_date else ". ")
        + "We will provide a copy of the signed authorization on request.",
        "",
        "Please:",
        "  1. Delete the consumer's personal information from your systems;",
        "  2. Suppress the record so it is not re-published from future data acquisitions;",
        "  3. Confirm completion by replying to this email.",
        "",
        "If you require additional information to locate the record, reply to "
        "this address and we will respond promptly. Please note the statutory "
        "response deadline of 45 days.",
        "",
        "Regards,",
        f"{FROM_NAME}",
        "hello@iddelete.com | https://iddelete.com",
    ]
    return subject, "\n".join(lines)


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------

def send_optout_email(exposure_id: int, *, conn=None, force_live: bool = False) -> dict:
    """Send (or dry-run) a deletion demand for one exposure.

    Returns ``{"status": ..., "method": ..., "details": ...}`` and records a
    ``removal_requests`` row. Caller commits.
    """
    own_conn = conn is None
    if own_conn:
        ctx = standalone_connection()
        conn = ctx.__enter__()
    try:
        row = conn.execute(
            "SELECT e.*, u.name AS user_name, u.email AS user_email, u.city, "
            "u.state, u.agent_authorized_at "
            "FROM exposures e JOIN users u ON u.id = e.user_id WHERE e.id = ?",
            (exposure_id,),
        ).fetchone()
        if row is None:
            return {"status": "failed", "method": None, "details": "exposure not found"}

        info = broker_info(row["broker_slug"])
        to_addr = (info or {}).get("opt_out_email")
        if not to_addr:
            return {"status": "failed", "method": None,
                    "details": "broker has no email opt-out channel"}

        user = {"name": row["user_name"], "email": row["user_email"],
                "city": row["city"], "state": row["state"],
                "agent_authorized_at": row["agent_authorized_at"]}
        exposure = {"profile_url": row["profile_url"]}
        subject, body = build_optout_email(user, exposure, info)

        live = live_requests_enabled() or force_live
        # Never send a real demand letter for synthetic (mock) exposures.
        if live and row["broker_slug"].startswith("mock-") \
                and os.environ.get("EY_ALLOW_MOCK_LIVE") != "1":
            live = False
        if live:
            from .mailer import send
            result = send(to=to_addr, subject=subject,
                          html=f"<pre style='font-family:inherit'>{body}</pre>",
                          text=body, tag="broker_optout")
            ok = getattr(result, "ok", True)
            status = "submitted" if ok else "failed"
            method = "email"
            details = f"Deletion demand emailed to {to_addr}."
        else:
            status = "dry_run"
            method = "email_dryrun"
            details = f"DRY RUN — would email {to_addr}. Set EY_LIVE_REQUESTS=1 to send."
            log.info("dry-run opt-out email for exposure %d -> %s", exposure_id, to_addr)

        attempt = conn.execute(
            "SELECT COUNT(*) FROM removal_requests WHERE exposure_id = ?",
            (exposure_id,),
        ).fetchone()[0] + 1
        conn.execute(
            "INSERT INTO removal_requests(exposure_id, attempt_num, sent_at, "
            "status, response_body, reference, method) VALUES (?,?,?,?,?,?,?)",
            (exposure_id, attempt, now(), status, details, None, method),
        )
        if status == "submitted":
            conn.execute(
                "UPDATE exposures SET status='req', requested_at=?, last_checked_at=? WHERE id=?",
                (now(), now(), exposure_id),
            )
        conn.commit()
        return {"status": status, "method": method, "details": details}
    finally:
        if own_conn:
            ctx.__exit__(None, None, None)


def blanket_channels() -> list[tuple[str, dict]]:
    """One (slug, info) per distinct opt-out channel in the directory.

    Several brands share one channel (the PeopleConnect sites, the
    BeenVerified network), so a request to one covers the group — we file
    one request per channel instead of one per brand.
    """
    seen, out = set(), []
    for slug, info in BROKER_DIRECTORY.items():
        if slug.endswith("-alt"):
            continue
        key = (info.get("opt_out_email") or info.get("opt_out_url") or "").lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append((slug, info))
    return out


def ensure_blanket_requests(conn, user_id: int) -> int:
    """Queue a deletion request with every broker channel for this customer.

    A deletion demand does not require proof of a listing, so authorized
    customers get one filed everywhere — including database-only brokers
    that a scan can never see. Idempotent: one ``kind='blanket'`` row per
    (user, broker). Does nothing unless the customer authorized us as agent.
    Caller commits.
    """
    user = conn.execute(
        "SELECT agent_authorized_at FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if user is None or not user["agent_authorized_at"]:
        return 0
    have = {r[0] for r in conn.execute(
        "SELECT broker_slug FROM exposures WHERE user_id = ? AND kind = 'blanket'",
        (user_id,))}
    made = 0
    for slug, info in blanket_channels():
        if slug in have:
            continue
        conn.execute(
            "INSERT INTO exposures(user_id, broker_slug, broker_name, profile_url, "
            "exposed_fields, match_confidence, status, last_checked_at, created_at, kind) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (user_id, slug, info["name"], None, "[]", 0.0, "found", now(), now(), "blanket"),
        )
        made += 1
    if made:
        log.info("ensure_blanket_requests: %d requests queued for user %d", made, user_id)
    return made


def process_email_optouts(batch: int = 25) -> int:
    """Scheduled job: auto-send email opt-outs for eligible exposures.

    Eligible = user granted agent authorization, broker channel is email,
    exposure not yet requested, and NOT a mock exposure. Mock data must never
    generate a real demand letter.
    """
    sent = 0
    with standalone_connection() as conn:
        # Skip anything already emailed. While live sending is off, also skip
        # anything already dry-run, so a dry-run is recorded once instead of
        # every time this job fires; once live sending is switched on, those
        # dry-runs no longer block the real send.
        rows = conn.execute(
            "SELECT e.id, e.broker_slug, e.kind FROM exposures e "
            "JOIN users u ON u.id = e.user_id "
            "WHERE e.status IN ('found','manual') "
            "AND u.agent_authorized_at IS NOT NULL "
            "AND e.broker_slug NOT LIKE 'mock-%' "
            "AND NOT EXISTS (SELECT 1 FROM removal_requests r WHERE r.exposure_id = e.id "
            "                AND (r.method = 'email' OR (? = 0 AND r.method = 'email_dryrun'))) "
            "LIMIT ?",
            (1 if live_requests_enabled() else 0, batch),
        ).fetchall()
        for r in rows:
            info = broker_info(r["broker_slug"])
            if not info or not info.get("opt_out_email"):
                continue
            # A located listing on a form-only broker needs the form (operator
            # queue). Blanket requests go by email wherever an address exists.
            if r["kind"] != "blanket" and info.get("method") != "email":
                continue
            result = send_optout_email(r["id"], conn=conn)
            if result["status"] == "submitted":
                sent += 1
    if sent:
        log.info("process_email_optouts: %d demands sent", sent)
    return sent
