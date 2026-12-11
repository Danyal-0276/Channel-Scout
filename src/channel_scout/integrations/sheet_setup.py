"""Install the headers and priority formatting used by the workbook views."""

from .http import ApiError, request
from .sheet_schema import KEYWORD_HEADERS, KEYWORD_LAST, LEAD_HEADERS, LEAD_LAST, PRIORITY_FILLS, RUN_HEADERS


class SheetSetup:
    """Workbook setup operations using the Sheets client's transport."""

    def setup_headers(self):
        for tab, last, expected in (
            ("Keywords", KEYWORD_LAST, KEYWORD_HEADERS),
            ("Leads", LEAD_LAST, LEAD_HEADERS),
            ("Run Log", "M", RUN_HEADERS),
        ):
            rows = self.rows(f"'{tab}'!A1:{last}1")
            current = rows[0] if rows else []
            if current == expected:
                continue
            if current != expected[: len(current)]:
                raise ApiError("sheets", "unexpected_headers")
            self.put(f"'{tab}'!A1:{last}1", [expected])

    def setup_priority_colors(self):
        data = request(
            self.client,
            "sheets",
            "GET",
            self.url,
            headers=self.token.headers(),
            params={"fields": "sheets(properties(sheetId,title),conditionalFormats)"},
        )
        leads = next(
            (
                tab
                for tab in data.get("sheets", [])
                if tab["properties"]["title"] == "Leads"
            ),
            None,
        )
        if not leads:
            raise ApiError("sheets", "lead_tab_missing")
        sheet_id = leads["properties"]["sheetId"]
        span = {
            "sheetId": sheet_id,
            "startRowIndex": 1,
            "startColumnIndex": 0,
            "endColumnIndex": len(LEAD_HEADERS),
        }
        rules = leads.get("conditionalFormats", [])
        owned = set(PRIORITY_FILLS) | {'=$L2="Qualified"', '=$L2="Needs Review"'}
        positions = {}
        for index, rule in enumerate(rules):
            entries = rule.get("booleanRule", {}).get("condition", {}).get("values", [])
            formula = entries[0].get("userEnteredValue") if len(entries) == 1 else None
            ranges = rule.get("ranges", [])
            if formula in owned and len(ranges) == 1:
                current = ranges[0]
                if (
                    current.get("sheetId") == sheet_id
                    and current.get("startRowIndex") == 1
                    and current.get("startColumnIndex", 0) == 0
                    and current.get("endColumnIndex") in {20, 26}
                ):
                    positions[index] = formula
        if list(positions.values()) == list(PRIORITY_FILLS) and all(
            rules[index]["ranges"][0].get("endColumnIndex") == len(LEAD_HEADERS)
            for index in positions
        ):
            return
        changes = [
            {"deleteConditionalFormatRule": {"sheetId": sheet_id, "index": index}}
            for index in reversed(positions)
        ]
        for index, (formula, color) in enumerate(PRIORITY_FILLS.items()):
            changes.append(
                {
                    "addConditionalFormatRule": {
                        "index": index,
                        "rule": {
                            "ranges": [span],
                            "booleanRule": {
                                "condition": {
                                    "type": "CUSTOM_FORMULA",
                                    "values": [{"userEnteredValue": formula}],
                                },
                                "format": {"backgroundColorStyle": {"rgbColor": color}},
                            },
                        },
                    }
                }
            )
        request(
            self.client,
            "sheets",
            "POST",
            f"{self.url}:batchUpdate",
            attempts=1,
            headers=self.token.headers(),
            json={"requests": changes},
        )
