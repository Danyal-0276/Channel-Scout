"""Apply draft changes and approval bindings together so review always targets the current copy."""

from ..integrations import ApiError, INLINE_BINDING_COLUMN, LEAD_LAST
from .bindings import approval_cell, binding_cell
from .lead_fields import lead_row
from .rows import row_index


def update_projected_leads(
    sheets, projected, lead_index, email_index, sheet_tab, inline_approval, independent_binding,
):
    check_index = row_index(sheets.rows("'Leads'!A2:A"))
    if any(
        check_index.get(lead["id"]) != lead_index[lead["id"]] for lead in projected
    ):
        raise ApiError("sheets", "row_moved_during_sync")
    updates = []
    approval_updates = []
    if inline_approval:
        cells = (
            sheets.inline_approval_cells(include_binding=True)
            if independent_binding
            else sheets.inline_approval_cells()
        )
        sheet_id = sheet_tab["properties"]["sheetId"]
    for lead in projected:
        index = lead_index[lead["id"]]
        data = lead_row(lead)
        updates.append(
            {"range": f"'Leads'!A{index}:{LEAD_LAST}{index}", "values": [data]}
        )
        if inline_approval and lead["id"] in email_index:
            row = email_index[lead["id"]] - 5
            entry = cells[row] if row < len(cells) else []
            if not entry or entry[0].get("userEnteredValue") != {
                "stringValue": lead["id"]
            }:
                raise ApiError("sheets", "inline_lead_rows_moved")
            old = entry[7] if len(entry) >= 8 else {}
            new = approval_cell(data)
            binding = binding_cell(data)
            changed = (
                entry[8].get("userEnteredValue") != binding.get("userEnteredValue")
                if independent_binding
                else old.get("note") != new.get("note")
            )
            if changed and independent_binding:
                approval_updates.append(
                    {
                        "updateCells": {
                            "start": {
                                "sheetId": sheet_id,
                                "rowIndex": row + 4,
                                "columnIndex": INLINE_BINDING_COLUMN,
                            },
                            "rows": [{"values": [binding]}],
                            "fields": "userEnteredValue",
                        }
                    }
                )
            if changed or not old.get("userEnteredValue"):
                approval_updates.append(
                    {
                        "updateCells": {
                            "start": {
                                "sheetId": sheet_id,
                                "rowIndex": row + 4,
                                "columnIndex": 37,
                            },
                            "rows": [{"values": [new]}],
                            "fields": "userEnteredValue,note",
                        }
                    }
                )
    if approval_updates:
        # Switch the visible draft and its approval target together.
        for update, lead in zip(updates, projected, strict=True):
            row = []
            for value in update["values"][0]:
                if value == "":
                    row.append({})
                else:
                    kind = (
                        "numberValue"
                        if isinstance(value, (int, float))
                        else "stringValue"
                    )
                    row.append({"userEnteredValue": {kind: value}})
            approval_updates.append(
                {
                    "updateCells": {
                        "start": {
                            "sheetId": sheet_id,
                            "rowIndex": lead_index[lead["id"]] - 1,
                            "columnIndex": 0,
                        },
                        "rows": [{"values": row}],
                        "fields": "userEnteredValue",
                    }
                }
            )
        sheets.batch_update(approval_updates)
    else:
        sheets.put_batch(updates)
    check_index = row_index(sheets.rows("'Leads'!A2:A"))
    if any(
        check_index.get(lead["id"]) != lead_index[lead["id"]] for lead in projected
    ):
        raise ApiError("sheets", "projection_verification_failed")
