"""Define the installed Leads layout, including the visible rows' references to hidden projections."""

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

# BH locates the hidden source row by channel ID, so sorting the visible table keeps its data attached.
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
