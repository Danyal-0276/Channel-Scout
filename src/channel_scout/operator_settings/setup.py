"""Install Settings or refresh its search guidance in an existing workbook."""

from ..integrations import request
from .guide import SEARCH_PROFILES_NOTE, default_settings_rows


def refresh_search_profiles_note(sheets):
    for index, row in enumerate(sheets.rows("'Settings'!A:C"), start=1):
        if row and row[0] == "Search profiles":
            if len(row) < 3 or row[2] != SEARCH_PROFILES_NOTE:
                sheets.put(f"'Settings'!C{index}", [[SEARCH_PROFILES_NOTE]])
            return


def setup_settings(sheets):
    tabs = {
        tab["properties"]["title"]: tab["properties"]["sheetId"]
        for tab in sheets.metadata().get("sheets", [])
    }
    if "Settings" in tabs:
        refresh_search_profiles_note(sheets)
        return tabs["Settings"]
    sheet_id = max(tabs.values(), default=0) + 1
    rows = default_settings_rows(tabs)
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
