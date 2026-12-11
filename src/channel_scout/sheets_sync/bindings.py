"""Build visible lead rows and change protected approval bindings with their corresponding draft."""

from ..integrations import ApiError, INLINE_APPROVAL_HEADER, INLINE_BINDING_COLUMN
from .layout import INLINE_EMAIL_FORMULA, INLINE_EMAIL_FORMULAS, INLINE_OUTREACH_STATUS_FORMULA, _VIEW_ROW
from .operator_inputs import manual_email_rows


def approval_cell(data):
    draft_id, token = data[20:22] if data else ("", "")
    cell = {"userEnteredValue": {"stringValue": "Not approved"}}
    if draft_id and token:
        cell["note"] = f"{data[0]} {draft_id} {token}"
    return cell


def binding_cell(data):
    note = approval_cell(data).get("note")
    return {"userEnteredValue": {"stringValue": note}} if note else {}


def inline_lead_row(
    channel_id, email=INLINE_EMAIL_FORMULA, action=None, *, approval=None
):
    def formula(value):
        return {"userEnteredValue": {"formulaValue": value}}

    cells = [
        formula(
            '=LET(email,INDEX($AK:$AK,ROW()),IF(email="","",'
            'IF(ISFORMULA(INDIRECT("AK"&ROW())),'
            f'IF(INDEX($BM$5:$CR,{_VIEW_ROW},23)="Manual contact","Manual","Found by ChannelScout"),"Manual")))'
        )
    ]
    if action is not None:
        cells[0] = {"userEnteredValue": {"stringValue": action}}
    for column in range(1, 33):
        if column == 4:
            value = {"userEnteredValue": {"stringValue": channel_id}}
        elif column == 10:
            value = (
                formula(email)
                if email in INLINE_EMAIL_FORMULAS
                else {"userEnteredValue": {"stringValue": email}}
            )
        elif column == 11 and approval is not None:
            value = approval
        elif column == 26 and approval is not None:
            value = formula(INLINE_OUTREACH_STATUS_FORMULA)
        else:
            source_column = 11 if column == 7 and approval is not None else column
            result = f"INDEX($BM$5:$CR,{_VIEW_ROW},{source_column})"
            value = formula(f'=IFERROR(IF(ISBLANK({result}),"",{result}),"")')
        cells.append(value)
    cells.append(formula('=IFNA(MATCH(INDEX($AE:$AE,ROW()),$BP$5:$BP,0),"")'))
    return {"values": cells}


def bind_pasted_lead(db, sheets, number, key, values, still_current):
    with db.conn.transaction():
        # Claim this visible row under the same lock used by scheduled Sheets sync.
        db.lock_transaction("sync-sheets")
        lead = db.execute(
            "SELECT id, archive_reason FROM channels WHERE manual_intake_key=%s", (key,)
        ).fetchone()
        _, visible = manual_email_rows(sheets)
        if not lead or lead["archive_reason"] or lead["id"] in visible:
            return "Already in Leads or archived — use the existing record"
        tab = next(
            item for item in sheets.metadata()["sheets"]
            if item["properties"]["title"] == "Leads"
        )
        if (
            not sheets.has_protected_bindings(tab)
            or sheets.rows("'Leads'!AL4") != [[INLINE_APPROVAL_HEADER]]
        ):
            raise ApiError("sheets", "draft_binding_range_not_protected")
        if not still_current():
            return "Entry changed — check the current row"

        sheet_id = tab["properties"]["sheetId"]
        packed = inline_lead_row(lead["id"], action="Active", approval=approval_cell([]))["values"]
        # Keep literal inputs in place and fill displayed metadata for blank input cells.
        input_columns = {10}
        input_columns.update(column for column, value in zip((2, 10, 1, 3), values, strict=True) if value)
        requests = []
        start = 0
        for stop in sorted(input_columns | {len(packed)}):
            if start < stop:
                requests.append({"updateCells": {
                    "start": {"sheetId": sheet_id, "rowIndex": number - 1, "columnIndex": 26 + start},
                    "rows": [{"values": packed[start:stop]}], "fields": "userEnteredValue,note",
                }})
            start = stop + 1
        requests.append({"updateCells": {
            "start": {"sheetId": sheet_id, "rowIndex": number - 1, "columnIndex": INLINE_BINDING_COLUMN},
            "rows": [{"values": [{}]}], "fields": "userEnteredValue",
        }})
        sheets.batch_update(requests)
        if sheets.rows(f"'Leads'!AE{number}") != [[lead["id"]]]:
            raise ApiError("sheets", "projection_verification_failed")
    return None


def append_inline_leads(
    sheets, ids, email_index, *, db=None, approval_rows=None,
    independent_binding=False, append_after=4,
):
    missing = [channel for channel in ids if channel not in email_index]
    if not missing:
        return
    first = max(max(email_index.values(), default=4), append_after) + 1
    last = first + len(missing) - 1
    sheets.ensure_rows("Leads", last)
    if sheets.rows(f"'Leads'!AA{first}:BH{last}", params={"valueRenderOption": "FORMULA"}):
        raise ApiError("sheets", "inline_lead_rows_moved")
    sheet_id = next(
        t["properties"]["sheetId"]
        for t in sheets.metadata()["sheets"]
        if t["properties"]["title"] == "Leads"
    )
    archived = db.archived_channels(missing) if db is not None else {}
    requests = [
        {
            "updateCells": {
                "start": {
                    "sheetId": sheet_id,
                    "rowIndex": first - 1,
                    "columnIndex": 26,
                },
                "rows": [
                    inline_lead_row(
                        channel,
                        action=(
                            f"Archive — {archived[channel]}"
                            if channel in archived
                            else "Active" if db is not None else None
                        ),
                        approval=(
                            approval_cell(approval_rows.get(channel))
                            if approval_rows is not None
                            else None
                        ),
                    )
                    for channel in missing
                ],
                "fields": "userEnteredValue,note",
            }
        }
    ]
    if independent_binding and approval_rows is not None:
        requests.append(
            {
                "updateCells": {
                    "start": {
                        "sheetId": sheet_id,
                        "rowIndex": first - 1,
                        "columnIndex": INLINE_BINDING_COLUMN,
                    },
                    "rows": [
                        {"values": [binding_cell(approval_rows.get(channel))]}
                        for channel in missing
                    ],
                    "fields": "userEnteredValue",
                }
            }
        )
    sheets.batch_update(requests)
    if sheets.rows(f"'Leads'!AE{first}:AE{last}") != [[channel] for channel in missing]:
        raise ApiError("sheets", "projection_verification_failed")
