"""Describe the two supported intake ranges and interpret only literal operator inputs."""

from ..integrations import ApiError

SOURCE_LABEL = "Added by Abdullah"
REGISTERED = "Registered — see Leads after sync"
INLINE_KEY_PREFIX = "inline:"

# Older workbooks keep this side range as a queue for any remaining pasted rows.
INTAKE_HEADER_ROW = 1004
INTAKE_FIRST_ROW = 1005
INTAKE_END_ROW = 2000
INTAKE_HEADERS = ["Channel name", "Outreach email", "Niche (optional)", "YouTube link or @handle", "Import status"]
INTAKE_INPUTS = "CV"
INTAKE_STATUS = "CZ"
INTAKE_KEY = "DA"
PUBLISHED_SOURCE = "CU"

# The main Leads table uses the installed AA:AK header to identify editable inputs.
INLINE_INPUT_HEADER = [
    "Lead action",
    "Niche",
    "Channel Name",
    "Channel URL",
    "Channel ID",
    "Subscribers",
    "Country",
    "Email Source URL",
    "Last Upload Date",
    "Upload Status",
    "Outreach email",
]


def intake_ready(sheets):
    try:
        return sheets.rows(
            f"'Leads'!{INTAKE_INPUTS}{INTAKE_HEADER_ROW}:{INTAKE_STATUS}{INTAKE_HEADER_ROW}"
        ) == [INTAKE_HEADERS]
    except ApiError as error:
        if error.code != "http_400":
            raise
        return False


def table_intake_ready(sheets):
    return sheets.rows("'Leads'!AA4:AK4") == [INLINE_INPUT_HEADER]


def table_input(row):
    cells = (row + [""] * 11)[:11]
    if cells[4]:
        return []
    values = [str(cells[column]).strip() for column in (2, 10, 1, 3)]
    if not any(values) or any(value.startswith("=") for value in values):
        return []
    return values
