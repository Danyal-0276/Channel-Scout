"""Apply the send window, recoverable holds, and Gmail delivery outcomes to approved drafts."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..domain import OUTREACH_START_HOUR, OUTREACH_TIMEZONE
from ..integrations import ApiError
from .approvals import decisions, reviewed_snapshot


def outreach_window_open(now=None):
    zone = ZoneInfo(OUTREACH_TIMEZONE)
    pakistan_time = datetime.now(zone) if now is None else now.astimezone(zone)
    return pakistan_time.hour == OUTREACH_START_HOUR


def next_retry_at(delay, now=None):
    zone = ZoneInfo(OUTREACH_TIMEZONE)
    current = datetime.now(zone) if now is None else now.astimezone(zone)
    next_night = (current + timedelta(days=1)).replace(
        hour=OUTREACH_START_HOUR, minute=0, second=0, microsecond=0
    )
    return max(next_night, current + timedelta(seconds=delay))


def run_sender(
    db, sheets, gmail, live, cap, days, report, *, window_open=None, run_cap=None
):
    report["mode"] = "live" if live else "dry_run"
    report["stale_claims"] = db.expire_claims()
    candidates = decisions(sheets.verified_approvals())
    report["approval_holds_cleared"] = db.import_approvals(candidates) or 0
    report["approved_rows"] = len(candidates)
    actions = 0
    hold = db.delivery_hold(cap) if live else None
    updates = {}
    accepted = db.accepted_delivery_reasons(candidates)
    for draft_id in db.approval_order(candidates):
        decision = candidates[draft_id]
        if not live and actions >= cap:
            break
        if reason := accepted.get(draft_id):
            report[reason] = report.get(reason, 0) + 1
            if live:
                updates[draft_id] = None if reason == "already_sent" else reason
            continue
        if live and window_open is not None and not window_open():
            report["send_window_closed"] = True
            hold = "window_closed"
        draft = db.eligible(draft_id, days)
        if not draft:
            report["blocked"] = report.get("blocked", 0) + 1
            if live:
                updates[draft_id] = "ineligible"
            continue
        if hold:
            updates[draft_id] = hold
            report[hold] = report.get(hold, 0) + 1
            continue
        if not live and not reviewed_snapshot(sheets, draft, decision):
            report["blocked"] = report.get("blocked", 0) + 1
            if live:
                updates[draft_id] = "sheet_changed"
            continue
        report["eligible"] = report.get("eligible", 0) + 1
        if not live:
            actions += 1
            continue
        # Check authorization before claiming an attempt.
        try:
            headers = gmail.token.headers()
        except ApiError:
            hold = updates[draft_id] = "gmail_auth"
            report["errors"] = report.get("errors", 0) + 1
            continue
        current = decisions(sheets.verified_approvals())
        if current != candidates:
            report["approval_holds_cleared"] += db.import_approvals(current) or 0
        if current.get(draft_id) != decision or not reviewed_snapshot(
            sheets, draft, decision
        ):
            report["blocked"] = report.get("blocked", 0) + 1
            if current.get(draft_id) == decision:
                updates[draft_id] = "sheet_changed"
            continue
        if window_open is not None and not window_open():
            report["send_window_closed"] = True
            hold = updates[draft_id] = "window_closed"
            continue
        claim = db.claim(draft_id, days, cap)
        if not claim:
            hold = db.delivery_hold(cap)
            updates[draft_id] = hold or "ineligible"
            metric = hold or "blocked"
            report[metric] = report.get(metric, 0) + 1
            continue
        updates[draft_id] = None
        actions += 1
        approved_draft, message_id = claim
        try:
            gmail_id = gmail.submit(approved_draft, message_id, headers)
        except ApiError as error:
            definitive = error.status in {400, 401, 403, 404, 429}
            throttled = definitive and (
                error.status == 429 or error.code in {"rate_limited", "daily_quota"}
            )
            retry_at = next_retry_at(error.delay) if throttled else None
            db.finish_send(
                draft_id,
                "Rejected" if definitive else "Needs Review",
                reason=error.code,
                retry_at=retry_at,
            )
            metric = (
                "retry_queued"
                if throttled and approved_draft["attempt_count"] < 3
                else "rejected" if definitive else "uncertain"
            )
            report[metric] = report.get(metric, 0) + 1
            if error.status != 400:
                hold = "gmail_backoff" if throttled else "gmail_error"
                report["errors"] = report.get("errors", 0) + 1
        else:
            if gmail_id:
                db.finish_send(draft_id, "Gmail Accepted", gmail_id=gmail_id)
                report["accepted"] = report.get("accepted", 0) + 1
            else:
                db.finish_send(draft_id, "Needs Review", reason="missing_gmail_id")
                report["uncertain"] = report.get("uncertain", 0) + 1
                report["errors"] = report.get("errors", 0) + 1
                hold = "gmail_error"
        if not hold and actions >= (run_cap or cap):
            hold = db.delivery_hold(cap) or "next_check"

    if live:
        report["delivery_status_updates"] = db.store_delivery_holds(updates)
