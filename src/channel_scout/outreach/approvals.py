"""Match protected reviewer decisions to the exact draft and recipient displayed in Leads."""

import secrets
from uuid import UUID

from ..domain import normalize_email
from ..integrations import ApiError, INLINE_APPROVAL_EVIDENCE, LEAD_HEADERS, LEAD_LAST
from ..sheets_sync import (
    ARCHIVE_INLINE_EMAIL_HEADER, INLINE_EMAIL_FORMULA, INLINE_EMAIL_FORMULAS,
    INLINE_EMAIL_HEADER, manual_email_rows, manual_email_value,
)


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
