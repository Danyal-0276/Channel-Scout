"""Operator-facing settings stored in the ChannelScout workbook."""

from .config import ConfigError
from .domain import BUSINESS_EMAIL, OUTREACH_WINDOW_LABEL, URL, text
from .integrations import request


def find_tab(sheets, title):
    return next(
        (
            tab["properties"]
            for tab in sheets.metadata().get("sheets", [])
            if tab["properties"]["title"] == title
        ),
        None,
    )


def read_settings(sheets):
    if not find_tab(sheets, "Settings"):
        return {}
    rows = sheets.rows("'Settings'!A4:B10", params={"valueRenderOption": "FORMULA"})
    names = {
        "Sender name",
        "Video editing offer",
        "Call to action",
        "Prepare outreach drafts",
        "Run discovery",
    }
    values = {}
    for row in rows:
        if not row or row[0] not in names:
            continue
        name = row[0]
        value = str(row[1]).strip() if len(row) > 1 else ""
        if name in values or value.startswith("="):
            raise ConfigError(f"Invalid Settings value for {name}")
        if name in {"Prepare outreach drafts", "Run discovery"} and value not in {
            "Yes",
            "No",
        }:
            raise ConfigError(f"Choose Yes or No for {name} in Settings")
        values[name] = value
    if values.keys() != names:
        raise ConfigError("Settings is missing a required row")
    return values


def draft_profile(values, settings):
    if not values:
        return settings.require("CHANNELSCOUT_OFFER"), ""
    sender = text(values["Sender name"], 80)
    offer = text(values["Video editing offer"], 500)
    call = text(values["Call to action"], 200)
    if not sender or not offer or BUSINESS_EMAIL.search(sender) or URL.search(sender):
        raise ConfigError("Enter a sender name and video editing offer in Settings")
    return offer + (f" Call to action: {call}" if call else ""), sender


def setup_settings(sheets):
    tabs = {
        tab["properties"]["title"]: tab["properties"]["sheetId"]
        for tab in sheets.metadata().get("sheets", [])
    }
    if "Settings" in tabs:
        return tabs["Settings"]
    sheet_id = max(tabs.values(), default=0) + 1
    rows = [
        ("Setting", "Value", "Notes"),
        (
            "Edit yellow cells in column B. Use Keywords for individual searches and Approvals for each draft decision.",
            "",
            "",
        ),
        ("Outreach settings", "", ""),
        (
            "Sender name",
            "Abdullah",
            "Required. New drafts use this name in the sign-off. Gmail credentials determine the sending address.",
        ),
        (
            "Video editing offer",
            "Video editing services for YouTube channels",
            "Required. Describe in one sentence what Abdullah offers creators.",
        ),
        (
            "Call to action",
            "Would you be open to discussing editing for your next video?",
            "Optional. Give the recipient a clear, low-pressure next step.",
        ),
        (
            "Prepare outreach drafts",
            "Yes",
            "Yes checks qualifying leads for a public business email and prepares drafts. No pauses this job.",
        ),
        (
            "Gmail mailbox",
            "Authorize separately",
            "Abdullah signs in to Google and grants send-only access. Keep credentials in the local environment file.",
        ),
        ("Discovery settings", "", ""),
        (
            "Run discovery",
            "Yes",
            "Yes processes enabled keyword rows at the next scheduled check. No pauses searches.",
        ),
        (
            "Search profiles",
            f'=HYPERLINK("#gid={tabs["Keywords"]}","Open Keywords")',
            "Separate search phrases with commas or line breaks. All phrases in a row share the niche, search mode, format, and filters.",
        ),
        (
            "Default subscriber range",
            "1,000 to 1,000,000",
            "Override with minimum and maximum values in Keywords. Hidden counts go to review.",
        ),
        (
            "Default excluded countries",
            "BD, IN, PK",
            "Enter a custom list or None in Keywords. The filter uses reported YouTube country.",
        ),
        ("Review and sending", "", ""),
        (
            "Review queue",
            f'=HYPERLINK("#gid={tabs["Approvals"]}","Open Approvals")',
            "Use ChannelScout > Prepare approval rows after owner setup, or copy the Draft ID and Review Token from Leads. Enter eligibility evidence before approving.",
        ),
        (
            "Sending schedule",
            OUTREACH_WINDOW_LABEL,
            "Live delivery requires Abdullah's Gmail authorization, an enabled sender, and a valid approval for the current draft.",
        ),
        (
            "Lead priority",
            "High / Standard / Review / Excluded",
            "Green means a draft is ready. Blue is qualified. Amber needs eligibility review. Light red marks an excluded lead.",
        ),
    ]
    full = {
        "sheetId": sheet_id,
        "startRowIndex": 0,
        "endRowIndex": len(rows),
        "startColumnIndex": 0,
        "endColumnIndex": 3,
    }

    def band(
        first, last, background, *, bold=False, white=False, start_col=0, end_col=3
    ):
        style = {"bold": bold}
        if white:
            style["foregroundColorStyle"] = {
                "rgbColor": {"red": 1, "green": 1, "blue": 1}
            }
        return {
            "repeatCell": {
                "range": {
                    **full,
                    "startRowIndex": first,
                    "endRowIndex": last,
                    "startColumnIndex": start_col,
                    "endColumnIndex": end_col,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColorStyle": {"rgbColor": background},
                        "textFormat": style,
                    }
                },
                "fields": "userEnteredFormat(backgroundColorStyle,textFormat)",
            }
        }

    requests = [
        {
            "addSheet": {
                "properties": {
                    "sheetId": sheet_id,
                    "title": "Settings",
                    "index": 0,
                    "gridProperties": {
                        "rowCount": 50,
                        "columnCount": 8,
                        "frozenRowCount": 1,
                    },
                }
            }
        },
        {
            "updateCells": {
                "range": full,
                "fields": "userEnteredValue",
                "rows": [
                    {
                        "values": [
                            (
                                {
                                    "userEnteredValue": {
                                        (
                                            "formulaValue"
                                            if value.startswith("=")
                                            else "stringValue"
                                        ): value
                                    }
                                }
                                if value
                                else {}
                            )
                            for value in row
                        ]
                    }
                    for row in rows
                ],
            }
        },
        {
            "repeatCell": {
                "range": full,
                "cell": {
                    "userEnteredFormat": {
                        "wrapStrategy": "WRAP",
                        "verticalAlignment": "MIDDLE",
                        "padding": {"top": 5, "bottom": 5, "left": 8, "right": 8},
                    }
                },
                "fields": "userEnteredFormat(wrapStrategy,verticalAlignment,padding)",
            }
        },
        {
            "mergeCells": {
                "range": {**full, "startRowIndex": 1, "endRowIndex": 2},
                "mergeType": "MERGE_ALL",
            }
        },
        band(0, 1, {"red": 0.12, "green": 0.20, "blue": 0.33}, bold=True, white=True),
    ]
    for index in (2, 8, 13):
        requests.append(
            band(
                index, index + 1, {"red": 0.84, "green": 0.89, "blue": 0.95}, bold=True
            )
        )
    requests.extend(
        [
            band(3, 7, {"red": 1, "green": 0.95, "blue": 0.78}, start_col=1, end_col=2),
            band(
                9, 10, {"red": 1, "green": 0.95, "blue": 0.78}, start_col=1, end_col=2
            ),
        ]
    )
    for index, width in enumerate((231, 375, 549)):
        requests.append(
            {
                "updateDimensionProperties": {
                    "range": {
                        "sheetId": sheet_id,
                        "dimension": "COLUMNS",
                        "startIndex": index,
                        "endIndex": index + 1,
                    },
                    "properties": {"pixelSize": width},
                    "fields": "pixelSize",
                }
            }
        )
    requests.append(
        {
            "updateDimensionProperties": {
                "range": {
                    "sheetId": sheet_id,
                    "dimension": "ROWS",
                    "startIndex": 0,
                    "endIndex": len(rows),
                },
                "properties": {"pixelSize": 44},
                "fields": "pixelSize",
            }
        }
    )
    for index in (6, 9):
        requests.append(
            {
                "setDataValidation": {
                    "range": {
                        **full,
                        "startRowIndex": index,
                        "endRowIndex": index + 1,
                        "startColumnIndex": 1,
                        "endColumnIndex": 2,
                    },
                    "rule": {
                        "strict": True,
                        "showCustomUi": True,
                        "condition": {
                            "type": "ONE_OF_LIST",
                            "values": [
                                {"userEnteredValue": value} for value in ("Yes", "No")
                            ],
                        },
                    },
                }
            }
        )
    request(
        sheets.client,
        "sheets",
        "POST",
        sheets.url + ":batchUpdate",
        attempts=1,
        headers=sheets.token.headers(),
        json={"requests": requests},
    )
    return sheet_id
