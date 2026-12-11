"""Reconcile operator edits with PostgreSQL before projecting leads and job outcomes back to Sheets."""

from ..integrations import ApiError, INLINE_APPROVAL_HEADER, LEAD_HEADERS, LEAD_LAST, RUN_HEADERS
from ..manual_intake import PUBLISHED_SOURCE, intake_ready, table_intake_ready
from .bindings import append_inline_leads
from .layout import ARCHIVE_INLINE_EMAIL_HEADER, INLINE_EMAIL_HEADER
from .lead_fields import lead_row
from .operator_inputs import (
    apply_manual_email_inputs, import_lead_actions, legacy_email_rows, manual_email_rows, refresh_lead_action_filter,
)
from .projection import update_projected_leads
from .rows import append_leads, row_index
from .run_log import sync_run_log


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
    # Apply the operator's latest edits before selecting the rows to project back.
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
    append_leads(sheets, new_leads, lead_index, lead_row)
    # Restore the draft binding when an existing visible row lost its source row.
    recovered = [
        lead for lead in new_leads if inline_approval and lead["id"] in email_index
    ]
    projected = existing + recovered
    if projected:
        update_projected_leads(
            sheets, projected, lead_index, email_index,
            sheet_tab, inline_approval, independent_binding,
        )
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
    sync_run_log(db, sheets, limit, report)
    return len(pending)
