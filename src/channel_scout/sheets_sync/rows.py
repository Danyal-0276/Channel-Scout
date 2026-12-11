"""Write stable, keyed row projections and verify that their identities did not move."""

from ..integrations import ApiError, LEAD_LAST


def row_index(rows, first=2):
    index = {}
    for number, row in enumerate(rows, first):
        if not row:
            continue
        key = str(row[0]).strip()
        if not key or key in index:
            raise ApiError("sheets", "missing_or_duplicate_record_id")
        index[key] = number
    return index


def upsert_row(sheets, tab, end, index, row):
    key = row[0]
    if key not in index:
        response = sheets.append(f"'{tab}'!A:{end}", [row])
        updated_range = response.get("updates", {}).get("updatedRange", "")
        number = updated_range.rsplit("!", 1)[-1].split(":", 1)[0].removeprefix("A")
        if not number.isdecimal():
            raise ApiError("sheets", "append_result_unclear")
        index[key] = int(number)
    else:
        number = index[key]
        current = sheets.rows(f"'{tab}'!A{number}")
        if current != [[key]]:
            raise ApiError("sheets", "row_moved_during_sync")
        sheets.put(f"'{tab}'!A{number}:{end}{number}", [row])
    number = index[key]
    if sheets.rows(f"'{tab}'!A{number}") != [[key]]:
        raise ApiError("sheets", "projection_verification_failed")


def append_leads(sheets, leads, index, render):
    if not leads:
        return
    first = max(index.values(), default=1) + 1
    last = first + len(leads) - 1
    sheets.ensure_rows("Leads", last)
    # A Sheets append can select the review grid's table and overlap the hidden source rows.
    address = f"'Leads'!A{first}:{LEAD_LAST}{last}"
    if sheets.rows(address):
        raise ApiError("sheets", "row_moved_during_sync")
    sheets.put(address, [render(lead) for lead in leads])
    if sheets.rows(f"'Leads'!A{first}:A{last}") != [[lead["id"]] for lead in leads]:
        raise ApiError("sheets", "projection_verification_failed")
    index.update((lead["id"], number) for number, lead in enumerate(leads, first))
