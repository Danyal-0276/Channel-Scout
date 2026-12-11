"""Import pasted leads idempotently and leave actionable status on their original rows."""

import time
from urllib.parse import unquote, urlsplit

from ..domain import fingerprint, normalize_email, text
from ..integrations import ApiError
from .layout import (
    INLINE_KEY_PREFIX, INTAKE_END_ROW, INTAKE_FIRST_ROW, INTAKE_INPUTS, INTAKE_KEY,
    INTAKE_STATUS, REGISTERED, intake_ready, table_input, table_intake_ready,
)
from .youtube import channel_metadata, resolve_channel


def import_one(db, youtube, values, key, verify_input):
    name, address, niche, locator = values
    if any(value.startswith("=") for value in values):
        raise ValueError("Paste values only")
    try:
        email = normalize_email(address)
    except ValueError:
        raise ValueError("Enter one valid outreach email") from None
    if not (name or locator):
        raise ValueError("Enter a channel name, link, or @handle")
    if db.execute("SELECT 1 FROM channels WHERE manual_intake_key=%s", (key,)).fetchone():
        return REGISTERED
    channel = resolve_channel(youtube, text(name, 150), locator, email, niche)
    channel_id = channel["id"]
    inline = key.startswith(INLINE_KEY_PREFIX)
    existing = db.execute(
        "SELECT sheet_synced, archive_reason, manual_intake_key FROM channels WHERE id=%s", (channel_id,)
    ).fetchone()
    if existing and (not inline or existing["sheet_synced"] or existing["archive_reason"] or existing["manual_intake_key"]):
        return "Already in Leads or archived — use the existing record"
    metadata = channel_metadata(youtube, channel)
    topics = channel.get("topicDetails", {}).get("topicCategories", [])
    public_topics = [unquote(urlsplit(topic).path.rsplit("/", 1)[-1]).replace("_", " ") for topic in topics]
    niche = text(niche or (public_topics[-1] if public_topics else ""), 100)
    with db.conn.transaction():
        if inline:
            db.lock_transaction("sync-sheets")
        if not verify_input():
            return None
        if db.register_manual_lead(channel_id, metadata, email, niche, key):
            return REGISTERED
    return "Already recorded or address on hold — check the existing record"


def import_rows(db, sheets, youtube, report, *, deadline, limit, bind=None):
    """Process new or edited entries and record a receipt for the inputs we read."""
    inline = bind is not None
    start = 5 if inline else INTAKE_FIRST_ROW
    scan = "'Leads'!AA5:BH" if inline else f"'Leads'!{INTAKE_INPUTS}{start}:{INTAKE_KEY}{INTAKE_END_ROW}"
    options = {"valueRenderOption": "FORMULA"}
    rows = sheets.rows(scan, params=options)
    handled = 0
    for number, row in enumerate(rows, start):
        values = table_input(row) if inline else [str(value).strip() for value in (row + [""] * 4)[:4]]
        if not any(values):
            continue
        key = fingerprint("manual-lead-v1", values)
        if inline:
            key = INLINE_KEY_PREFIX + key
        # An edit changes the fingerprint and lets the next run reconsider the row.
        receipt_column = 33 if inline else 5
        if len(row) > receipt_column and row[receipt_column] == key:
            continue
        if handled >= limit or (deadline is not None and time.monotonic() >= deadline):
            break
        handled += 1
        address = (f"'Leads'!AA{number}:AK{number}" if inline
                   else f"'Leads'!{INTAKE_INPUTS}{number}:CY{number}")

        def still_current():
            current = sheets.rows(address, params=options)
            if not current:
                return False
            found = table_input(current[0]) if inline else [str(value).strip() for value in (current[0] + [""] * 4)[:4]]
            return found == values

        try:
            status = import_one(db, youtube, values, key, still_current)
            metric = "pasted_leads_registered" if status == REGISTERED else "pasted_leads_already_recorded"
            receipt = key
            if inline and status == REGISTERED:
                outcome = bind(number, key, values, still_current)
                if outcome is None:
                    report[metric] = report.get(metric, 0) + 1
                    continue
                status, metric = outcome, "pasted_leads_already_recorded"
        except ValueError as error:
            status, metric, receipt = str(error), "pasted_leads_need_input", key
        except ApiError as error:
            if error.service != "youtube":
                raise
            if error.status in {400, 404}:
                status, metric, receipt = "Check the YouTube link or @handle", "pasted_leads_need_input", key
            else:
                status, metric, receipt = "YouTube unavailable — will retry", "pasted_leads_deferred", ""
        if status is not None and still_current():
            if inline:
                sheets.put_batch([
                    {"range": f"'Leads'!BA{number}", "values": [[status]]},
                    {"range": f"'Leads'!BH{number}", "values": [[receipt]]},
                ])
            else:
                sheets.put(f"'Leads'!{INTAKE_STATUS}{number}:{INTAKE_KEY}{number}", [[status, receipt]])
            report[metric] = report.get(metric, 0) + 1
    return handled


def import_pasted_leads(db, sheets, youtube, report, *, deadline=None, limit=10, bind=None):
    if bind is not None and table_intake_ready(sheets):
        report["lead_table_checked"] = True
        limit -= import_rows(db, sheets, youtube, report, deadline=deadline, limit=limit, bind=bind)
    if limit > 0 and intake_ready(sheets):
        report["paste_area_checked"] = True
        import_rows(db, sheets, youtube, report, deadline=deadline, limit=limit)
