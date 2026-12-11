"""Read literal email and archive edits while preserving existing formula-backed values."""

from ..domain import normalize_email
from ..integrations import ApiError
from .layout import (
    ARCHIVE_ACTIONS, ARCHIVE_INLINE_EMAIL_HEADER, INLINE_EMAIL_FORMULAS, INLINE_EMAIL_HEADER,
    INLINE_EMAIL_SOURCE, LEAD_ACTION_HEADER, MANUAL_EMAIL_HEADER,
)
from .rows import row_index


def legacy_email_rows(sheets):
    rows = sheets.rows("'Leads'!BI4:BK", params={"valueRenderOption": "FORMULA"})
    if not rows:
        return None, {}
    if rows[0] != MANUAL_EMAIL_HEADER:
        raise ApiError("sheets", "manual_email_headers_changed")
    return rows, row_index(rows[1:], first=5)


def manual_email_rows(sheets):
    headers = sheets.rows("'Leads'!A4:BK4")
    if not headers or not headers[0]:
        return None, {}
    if headers[0][26:27] == [LEAD_ACTION_HEADER]:
        rows = sheets.rows("'Leads'!AA5:AK", params={"valueRenderOption": "FORMULA"})
        entries = [
            (
                [row[4], row[0], row[10] if len(row) > 10 else ""]
                if len(row) > 4 and row[4]
                else []
            )
            for row in rows
        ]
        return [ARCHIVE_INLINE_EMAIL_HEADER, *entries], row_index(entries, first=5)
    if headers[0][26:27] == [INLINE_EMAIL_SOURCE]:
        rows = sheets.rows("'Leads'!AE5:AK", params={"valueRenderOption": "FORMULA"})
        entries = [
            [row[0], "", row[6] if len(row) > 6 else ""] if row else [] for row in rows
        ]
        return [INLINE_EMAIL_HEADER, *entries], row_index(entries, first=5)
    if not headers[0][60:]:
        return None, {}
    return legacy_email_rows(sheets)


def manual_email_value(row):
    value = str(row[2]).strip() if len(row) > 2 else ""
    if not value or value in INLINE_EMAIL_FORMULAS:
        return ""
    try:
        return normalize_email(value)
    except ValueError:
        return None


def import_lead_actions(db, rows, index):
    if rows and rows[0] == ARCHIVE_INLINE_EMAIL_HEADER:
        actions = {
            channel: ARCHIVE_ACTIONS[rows[number - 4][1]]
            for channel, number in index.items()
            if rows[number - 4][1] in ARCHIVE_ACTIONS
        }
        return db.set_lead_actions(actions)
    return 0


def import_manual_emails(db, sheets):
    rows, index = manual_email_rows(sheets)
    if rows is None:
        return 0
    import_lead_actions(db, rows, index)
    return apply_manual_email_inputs(db, rows, index)


def apply_manual_email_inputs(db, rows, index):
    return db.set_manual_emails(
        {
            channel: manual_email_value(rows[number - 4])
            for channel, number in index.items()
            # The default formula displays saved data and does not clear it.
            if len(rows[number - 4]) < 3
            or rows[number - 4][2] not in INLINE_EMAIL_FORMULAS
        }
    )


def refresh_lead_action_filter(sheets):
    tab = next(
        tab
        for tab in sheets.metadata()["sheets"]
        if tab["properties"]["title"] == "Leads"
    )
    current = tab.get("basicFilter")
    if not current:
        return
    specs = current.get("filterSpecs") or []
    criteria = (
        next(
            (spec["filterCriteria"] for spec in specs if spec.get("columnIndex") == 26),
            {},
        )
        if specs
        else current.get("criteria", {}).get("26", {})
    )
    if not any(
        ARCHIVE_ACTIONS.get(value) for value in criteria.get("hiddenValues", [])
    ):
        return
    # Sheets keeps the previous row visibility after a cell edit until its filter is reapplied.
    current = dict(current)
    if specs:
        current.pop("criteria", None)
    sheets.batch_update([{"setBasicFilter": {"filter": current}}])
