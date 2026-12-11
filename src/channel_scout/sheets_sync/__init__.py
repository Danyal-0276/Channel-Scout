"""Stable entry points for workbook inputs, projections, and synchronization."""

from .bindings import append_inline_leads, approval_cell, bind_pasted_lead, binding_cell, inline_lead_row
from .layout import (
    ARCHIVE_ACTIONS, ARCHIVE_INLINE_EMAIL_HEADER, INLINE_EMAIL_FORMULA, INLINE_EMAIL_FORMULAS,
    INLINE_EMAIL_HEADER, INLINE_EMAIL_SOURCE, INLINE_OUTREACH_STATUS_FORMULA, LEAD_ACTION_HEADER,
    LEGACY_INLINE_EMAIL_FORMULA, MANUAL_EMAIL_HEADER,
)
from .lead_fields import DELIVERY_HOLDS, lead_row, outreach_status
from .operator_inputs import (
    apply_manual_email_inputs, import_lead_actions, import_manual_emails, legacy_email_rows,
    manual_email_rows, manual_email_value, refresh_lead_action_filter,
)
from .rows import append_leads as _append_leads
from .rows import row_index, upsert_row
from .sync import sync_sheets


def append_leads(sheets, leads, index):
    """Append rendered lead rows and update the caller's channel index."""
    return _append_leads(sheets, leads, index, lead_row)
