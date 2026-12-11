import csv
import secrets
from datetime import datetime, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from .domain import OUTREACH_START_HOUR, OUTREACH_TIMEZONE, normalize_email
from .integrations import ApiError, INLINE_APPROVAL_EVIDENCE, LEAD_HEADERS, LEAD_LAST
from .sheets_sync import (
    ARCHIVE_INLINE_EMAIL_HEADER,
    INLINE_EMAIL_FORMULA,
    INLINE_EMAIL_FORMULAS,
    INLINE_EMAIL_HEADER,
    lead_row,
    manual_email_rows,
    manual_email_value,
)

REVIEW_COLUMNS = (
    "Priority",
    "Channel",
    "Channel URL",
    "Target Area",
    "Location Match",
    "Contact Email",
    "Contact Source URL",
    "Subject",
    "Draft Body",
    "Draft ID",
    "Review Decision",
    "Notes",
)


def outreach_review_rows(db):
    for lead in db.pending_channels(None, export=True):
        record = dict(zip(LEAD_HEADERS, lead_row(lead)))
        if record["Outreach Status"] == "Pending Approval":
            yield {field: record.get(field, "") for field in REVIEW_COLUMNS}


def export_review_csv(db, path):
    rows = list(outreach_review_rows(db))
    with path.open("x", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    field: (
                        "'" + value
                        if value.lstrip()[:1] in {"=", "+", "-", "@"}
                        else value
                    )
                    for field, value in row.items()
                }
            )
    return len(rows)


def decisions(rows):
    approved = {}
    blocked = set()
    for row in rows:
        if not any(row):
            continue
        try:
            draft_id = UUID(str(row[0]))
        except (ValueError, TypeError, IndexError):
            raise ApiError("sheets", "invalid_approval_row") from None
        fields = [str(field).strip() for field in row[1:]]
        if len(fields) != 3 or any(field.startswith("=") for field in fields):
            blocked.add(draft_id)
            continue
        token, decision, evidence = fields
        value = {"token": token, "evidence": evidence}
        if (
            decision not in {"Approve", "Yes, approved"}
            or not token
            or not 5 <= len(evidence) <= 1000
            or (draft_id in approved and approved[draft_id] != value)
        ):
            blocked.add(draft_id)
        else:
            approved[draft_id] = value
    return {key: value for key, value in approved.items() if key not in blocked}


def reviewed_snapshot(sheets, draft, decision):
    rows = sheets.rows(f"'Leads'!A1:{LEAD_LAST}")
    if not rows or rows[0] != LEAD_HEADERS:
        raise ApiError("sheets", "unexpected_headers")
    matches = [row for row in rows[1:] if row and row[0] == draft["channel_id"]]
    if len(matches) != 1:
        return False
    row = dict(zip(LEAD_HEADERS, matches[0]))
    try:
        valid_recipient = normalize_email(draft["recipient"]) == draft["recipient"]
    except ValueError:
        return False
    email_rows, email_index = manual_email_rows(sheets)
    number = email_index.get(draft["channel_id"])
    inline = email_rows and email_rows[0] in (
        INLINE_EMAIL_HEADER,
        ARCHIVE_INLINE_EMAIL_HEADER,
    )
    if inline and number is None:
        return False
    entry = email_rows[number - 4] if number else []
    if (
        email_rows
        and email_rows[0] == ARCHIVE_INLINE_EMAIL_HEADER
        and entry[1] != "Active"
    ):
        return False
    manual = manual_email_value(entry)
    expected = (
        draft["recipient"] if draft.get("contact_status") == "Manual contact" else ""
    )
    if decision["evidence"] == INLINE_APPROVAL_EVIDENCE:
        displayed = sheets.rows(
            f"'Leads'!BC{number}:BG{number}",
            params={"valueRenderOption": "UNFORMATTED_VALUE"},
        )
        if not displayed or len(displayed[0]) < 5:
            return False
        subject, draft_id, token, _, body = displayed[0]
        if (subject, draft_id, token, body) != (
            draft["subject"],
            str(draft["id"]),
            draft["review_token"],
            draft["body"],
        ):
            return False
    if inline:
        raw_email = entry[2] if len(entry) > 2 else ""
        if not expected and raw_email not in INLINE_EMAIL_FORMULAS:
            return False
        if expected and raw_email == INLINE_EMAIL_FORMULA:
            # A restored formula can display the saved manual address. Confirm what
            # the reviewer sees without accepting formulas entered by a user.
            if sheets.rows(
                f"'Leads'!AK{number}", params={"valueRenderOption": "UNFORMATTED_VALUE"}
            ) != [[expected]]:
                return False
            manual = expected
    return (
        manual == expected
        and valid_recipient
        and row.get("Contact Email") == draft["recipient"]
        and row.get("Subject") == draft["subject"]
        and row.get("Draft Body") == draft["body"]
        and row.get("Draft ID") == str(draft["id"])
        and row.get("Review Token") == draft["review_token"]
        and secrets.compare_digest(
            decision["token"].encode(), draft["review_token"].encode()
        )
    )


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
