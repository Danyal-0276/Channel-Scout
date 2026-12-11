import json

from .domain import lead_priority, normalize_email
from .integrations import (
    ApiError,
    INLINE_APPROVAL_HEADER,
    INLINE_BINDING_COLUMN,
    LEAD_HEADERS,
    LEAD_LAST,
    RUN_HEADERS,
)
from .manual_intake import PUBLISHED_SOURCE, intake_ready, table_intake_ready

MANUAL_EMAIL_HEADER = ["Channel ID", "Channel", "Manual outreach email"]
INLINE_EMAIL_HEADER = ["Channel ID", "", "Outreach email"]
INLINE_EMAIL_SOURCE = "Email source"
LEAD_ACTION_HEADER = "Lead action"
ARCHIVE_INLINE_EMAIL_HEADER = ["Channel ID", LEAD_ACTION_HEADER, "Outreach email"]
ARCHIVE_ACTIONS = {
    "Active": None,
    "Archive — No email": "No email",
    "Archive — No reply": "No reply",
    "Archive — Other": "Other",
}
_VIEW_ROW = "INDEX($BH:$BH,ROW())"
LEGACY_INLINE_EMAIL_FORMULA = (
    f'=IFERROR(IF(INDEX($BM$5:$CR,{_VIEW_ROW},23)="Verified public contact",'
    f'INDEX($BM$5:$CR,{_VIEW_ROW},10),""),"")'
)
INLINE_EMAIL_FORMULA = (
    f"=IFERROR(IF(REGEXMATCH(TO_TEXT(INDEX($BM$5:$CR,{_VIEW_ROW},23)),"
    '"^(Verified public contact|Manual contact)$"),'
    f'INDEX($BM$5:$CR,{_VIEW_ROW},10),""),"")'
)
INLINE_EMAIL_FORMULAS = {INLINE_EMAIL_FORMULA, LEGACY_INLINE_EMAIL_FORMULA}
_OUTREACH_STATE = f"INDEX($BM$5:$CR,{_VIEW_ROW},26)"
_BOUND_EMAIL = f"INDEX($BM$5:$CR,{_VIEW_ROW},10)"
INLINE_OUTREACH_STATUS_FORMULA = (
    f"=IFERROR(LET(state,{_OUTREACH_STATE},email,LOWER(TRIM(INDEX($AK:$AK,ROW()))),"
    f"recipient,LOWER({_BOUND_EMAIL}),"
    'IF(REGEXMATCH(TO_TEXT(state),"^Sent($| [|])"),state,'
    'IF(AND(REGEXMATCH(email,"^[^ @]+@[^ @]+[.][^ @]+$"),OR(email<>recipient,state="")),'
    '"Waiting for draft for this email",'
    'IF(AND(state="Pending Approval",INDEX($AL:$AL,ROW())="Approved",email=recipient),'
    '"Approved - queued",IF(ISBLANK(state),"",state))))),"")'
)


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


def append_leads(sheets, leads, index):
    if not leads:
        return
    first = max(index.values(), default=1) + 1
    last = first + len(leads) - 1
    sheets.ensure_rows("Leads", last)
    # A Sheets append can select the review grid's table and overlap the hidden source rows.
    address = f"'Leads'!A{first}:{LEAD_LAST}{last}"
    if sheets.rows(address):
        raise ApiError("sheets", "row_moved_during_sync")
    sheets.put(address, [lead_row(lead) for lead in leads])
    if sheets.rows(f"'Leads'!A{first}:A{last}") != [[lead["id"]] for lead in leads]:
        raise ApiError("sheets", "projection_verification_failed")
    index.update((lead["id"], number) for number, lead in enumerate(leads, first))


DELIVERY_HOLDS = {
    "daily_cap": "Queued — nightly limit reached",
    "next_check": "Queued — next scheduled check",
    "window_closed": "Queued — next nightly window",
    "gmail_backoff": "Queued — Gmail rate limit",
    "gmail_auth": "Queued — Gmail authorization error",
    "gmail_error": "Queued — Gmail error on previous attempt",
    "sender_paused": "Queued — sender paused",
    "ineligible": "Not sent — approval or lead is no longer eligible",
    "duplicate_recipient": "Not sent — this address already received outreach",
    "sheet_changed": "Not sent — address or draft changed in Sheets",
}


def outreach_status(lead, draft_ready):
    state = lead["send_status"]
    reason = lead.get("send_reason")
    if state == "Gmail Accepted":
        return "Sent"
    if state == "Needs Review":
        return "Needs Review — Gmail outcome uncertain"
    if state == "Rejected":
        if lead.get("retry_at"):
            if lead["attempt_count"] >= 3:
                return "Not sent — Gmail rate limit, retries exhausted"
            return "Retry queued — Gmail rate limit"
        problem = {
            "http_400": "Gmail rejected the message (400)",
            "http_401": "Gmail authorization failed (401)",
            "http_403": "Gmail denied permission (403)",
            "http_404": "Gmail mailbox or resource unavailable (404)",
            "reconciled_by_operator": "confirmed unsent by operator",
        }.get(reason, "Gmail rejected the request")
        return f"Not sent — {problem}"
    if state:
        return state
    return DELIVERY_HOLDS.get(
        lead.get("delivery_hold"), "Pending Approval" if draft_ready else ""
    )


def lead_row(lead):
    data = lead["metadata"]
    matches = lead["matches"]
    draft_ready = bool(
        data
        and not lead.get("archive_reason")
        and lead["draft_status"] == "Pending Approval"
        and lead["contact_email"] == lead["recipient"]
    )
    draft_id = str(lead["draft_id"]) if draft_ready else ""
    send = outreach_status(lead, draft_ready)
    area_status = set()
    for match in matches:
        criteria = match.get("criteria", {})
        area = ", ".join(
            value for value in (criteria.get("city"), criteria.get("country")) if value
        )
        if area:
            area_status.add((area, match.get("location_match", "Unverified")))
    areas = ", ".join(sorted({area for area, _ in area_status}))
    geography = " · ".join(f"{area}: {status}" for area, status in sorted(area_status))
    return [
        lead["id"],
        data.get("title", ""),
        f"https://www.youtube.com/channel/{lead['id']}" if data else "",
        lead.get("manual_niche")
        or ", ".join(
            sorted({match["niche"] for match in matches if match["niche"].strip()})
        )
        or lead.get("last_matched_niche")
        or "Uncategorized",
        ", ".join(sorted({match["query"] for match in matches})),
        ", ".join(sorted({match["mode"].title() + " search" for match in matches})),
        lead["reviewed_content_format"] or data.get("content_format", ""),
        lead["reviewed_upload_format"] or data.get("upload_format", ""),
        data.get("subscribers") if data.get("subscribers") is not None else "",
        data.get("country", ""),
        data.get("activity")
        or ", ".join(date[:10] for date in data.get("publications", [])),
        lead["selection"],
        lead["selection_reason"],
        lead["contact_status"],
        lead["contact_email"] or "",
        lead["contact_source"] or "",
        lead["draft_status"],
        send or "",
        lead["subject"] if draft_ready else "",
        lead["body"] if draft_ready else "",
        draft_id,
        lead["review_token"] if draft_ready else "",
        lead["sent_at"].isoformat() if send == "Sent" and lead["sent_at"] else "",
        areas,
        geography or ("Any location" if matches else ""),
        lead_priority(
            lead["selection"],
            lead["contact_status"],
            "Pending Approval" if draft_ready and send != "Sent" else "",
        ),
    ]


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


def sync_sheets(
    db,
    sheets,
    limit,
    report,
    *,
    require_recent_upload=False,
    existing_only=False,
    publish_manual_intake=False,
):
    db.expire_metadata()
    leads = sheets.rows(f"'Leads'!A1:{LEAD_LAST}1")
    runs = sheets.rows("'Run Log'!A1:M1")
    if leads != [LEAD_HEADERS] or runs != [RUN_HEADERS]:
        raise ApiError("sheets", "run_setup_sheets_or_repair_headers")
    lead_index = row_index(sheets.rows(f"'Leads'!A2:{LEAD_LAST}"))
    email_rows, email_index = manual_email_rows(sheets)
    report["lead_actions_synced"] = report.get(
        "lead_actions_synced", 0
    ) + import_lead_actions(db, email_rows, email_index)
    if email_rows is not None:
        report["manual_email_edits_synced"] = report.get(
            "manual_email_edits_synced", 0
        ) + apply_manual_email_inputs(db, email_rows, email_index)
    inline_approval = (
        email_rows
        and email_rows[0] == ARCHIVE_INLINE_EMAIL_HEADER
        and sheets.rows("'Leads'!AL4") == [[INLINE_APPROVAL_HEADER]]
    )
    sheet_tab = (
        next(
            (
                tab
                for tab in sheets.metadata()["sheets"]
                if tab["properties"]["title"] == "Leads"
            ),
            None,
        )
        if inline_approval
        else None
    )
    independent_binding = bool(sheet_tab and sheets.has_protected_bindings(sheet_tab))
    publish_manual_intake = (
        publish_manual_intake
        and independent_binding
        and (table_intake_ready(sheets) or intake_ready(sheets))
    )
    pending = db.pending_channels(
        limit,
        sheet_ids=list(lead_index),
        require_recent_upload=require_recent_upload,
        existing_only=existing_only,
        manual_inline_ids=list(email_index) if publish_manual_intake else None,
    )
    new_leads = [lead for lead in pending if lead["id"] not in lead_index]
    existing = [lead for lead in pending if lead["id"] in lead_index]
    append_leads(sheets, new_leads, lead_index)
    # Restore the draft binding when an existing visible row lost its source row.
    recovered = [
        lead for lead in new_leads if inline_approval and lead["id"] in email_index
    ]
    projected = existing + recovered
    if projected:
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
    if publish_manual_intake:
        manual = [
            lead
            for lead in pending
            if lead.get("manual_intake_key")
            and (not lead["archive_reason"] or lead["id"] in email_index)
        ]
        if manual:
            sheets.put_batch(
                [
                    {
                        "range": f"'Leads'!{PUBLISHED_SOURCE}{lead_index[lead['id']]}",
                        "values": [[lead["id"]]],
                    }
                    for lead in manual
                ]
            )
            append_inline_leads(
                sheets,
                [lead["id"] for lead in manual],
                email_index,
                db=db,
                approval_rows={lead["id"]: lead_row(lead) for lead in manual},
                independent_binding=True,
                append_after=len(email_rows) + 3,
            )
    if email_rows is not None and not existing_only:
        if email_rows[0] in (INLINE_EMAIL_HEADER, ARCHIVE_INLINE_EMAIL_HEADER):
            append_inline_leads(
                sheets,
                lead_index,
                email_index,
                db=db if email_rows[0] == ARCHIVE_INLINE_EMAIL_HEADER else None,
                approval_rows=(
                    {lead["id"]: lead_row(lead) for lead in pending}
                    if inline_approval
                    else None
                ),
                independent_binding=independent_binding,
                append_after=len(email_rows) + 3,
            )
            _, email_index = legacy_email_rows(sheets)
        missing = [[channel] for channel in lead_index if channel not in email_index]
        if missing:
            first = max(email_index.values(), default=4) + 1
            last = first + len(missing) - 1
            sheets.ensure_rows("Leads", last)
            address = f"'Leads'!BI{first}:BI{last}"
            if sheets.rows(address):
                raise ApiError("sheets", "manual_email_rows_moved")
            sheets.put(address, missing)
    if email_rows and email_rows[0] == ARCHIVE_INLINE_EMAIL_HEADER:
        refresh_lead_action_filter(sheets)
    for name, count in (
        ("leads_synced", len(pending)),
        ("new_leads_published", len(new_leads)),
        ("existing_leads_updated", len(existing)),
    ):
        report[name] = report.get(name, 0) + count
    db.acknowledge_channels(pending)
    run_index = row_index(sheets.rows("'Run Log'!A2:M"))
    for run in db.pending_runs(limit):
        data = run["report"]
        row = [
            str(run["id"]),
            run["job"],
            run["started_at"].isoformat(),
            run["finished_at"].isoformat(),
            run["status"],
            *[
                data.get(field, "")
                for field in (
                    "raw_hits",
                    "unique_channels",
                    "qualified",
                    "needs_review",
                    "excluded",
                    "new_leads",
                    "verified_contacts",
                )
            ],
            json.dumps(data, ensure_ascii=False)[:4000],
        ]
        upsert_row(sheets, "Run Log", "M", run_index, row)
        db.execute("UPDATE job_runs SET sheet_synced=true WHERE id=%s", (run["id"],))
        report["runs_synced"] = report.get("runs_synced", 0) + 1
    return len(pending)
