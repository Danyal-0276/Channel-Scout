"""Wrap the Sheets API for range reads, writes, and grid metadata."""

import re
from urllib.parse import quote

from ..config import ConfigError
from .http import ApiError, request
from .sheet_approvals import SheetApprovals
from .sheet_setup import SheetSetup


class Sheets(SheetSetup, SheetApprovals):
    """Sheets transport with workbook setup and protected approval operations."""

    def __init__(self, client, sheet_id, token, *, approval_editor=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", sheet_id):
            raise ConfigError("Invalid GOOGLE_SHEETS_ID")
        self.client, self.token = client, token
        self.approval_editor = approval_editor
        self.url = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}"

    def rows(self, a1, *, params=None):
        return request(
            self.client,
            "sheets",
            "GET",
            f"{self.url}/values/{quote(a1, safe='')}",
            headers=self.token.headers(),
            params=params,
        ).get("values", [])

    def put(self, a1, values):
        return request(
            self.client,
            "sheets",
            "PUT",
            f"{self.url}/values/{quote(a1, safe='')}",
            attempts=1,
            headers=self.token.headers(),
            params={"valueInputOption": "RAW"},
            json={"values": values},
        )

    def append(self, tab, values):
        return request(
            self.client,
            "sheets",
            "POST",
            f"{self.url}/values/{quote(tab, safe='')}:append",
            attempts=1,
            headers=self.token.headers(),
            params={"valueInputOption": "RAW", "insertDataOption": "OVERWRITE"},
            json={"values": values},
        )

    def put_batch(self, rows):
        return request(
            self.client,
            "sheets",
            "POST",
            f"{self.url}/values:batchUpdate",
            attempts=1,
            headers=self.token.headers(),
            json={"valueInputOption": "RAW", "data": rows},
        )

    def batch_update(self, requests):
        return request(
            self.client,
            "sheets",
            "POST",
            self.url + ":batchUpdate",
            attempts=1,
            headers=self.token.headers(),
            json={"requests": requests},
        )

    def metadata(self):
        return request(
            self.client,
            "sheets",
            "GET",
            self.url,
            headers=self.token.headers(),
            params={
                "fields": "sheets(properties(sheetId,title),basicFilter,protectedRanges(description,editors,range,warningOnly,requestingUserCanEdit,unprotectedRanges))"
            },
        )

    def ensure_rows(self, tab, minimum):
        data = request(
            self.client,
            "sheets",
            "GET",
            self.url,
            headers=self.token.headers(),
            params={
                "fields": "sheets(properties(title,sheetId,gridProperties(rowCount)))"
            },
        )
        item = next(
            (
                entry["properties"]
                for entry in data.get("sheets", [])
                if entry["properties"]["title"] == tab
            ),
            None,
        )
        if item is None:
            raise ApiError("sheets", "sheet_missing")
        missing = minimum - item["gridProperties"]["rowCount"]
        if missing > 0:
            start = item["gridProperties"]["rowCount"]
            requests = [
                {
                    "appendDimension": {
                        "sheetId": item["sheetId"],
                        "dimension": "ROWS",
                        "length": missing,
                    }
                }
            ]
            if tab == "Leads" and self.rows("'Leads'!AA4") == [["Add / edit email"]]:
                requests.append(self.lead_email_links(item["sheetId"], start, minimum))
            request(
                self.client,
                "sheets",
                "POST",
                self.url + ":batchUpdate",
                attempts=1,
                headers=self.token.headers(),
                json={"requests": requests},
            )

    def lead_email_links(self, sheet_id, start, end):
        base = f"https://docs.google.com/spreadsheets/d/{self.url.rsplit('/', 1)[-1]}/edit#gid={sheet_id}"
        # Column AE holds the channel ID from the sorted review view. BI holds stable input IDs.
        row = start + 1
        formula = (
            f'=IF(AE{row}="","",IFNA(HYPERLINK("{base}&range=BK"&'
            f'(MATCH(AE{row},$BI$5:$BI,0)+4),"Add / edit"),""))'
        )
        return {
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id,
                    "startRowIndex": start,
                    "endRowIndex": end,
                    "startColumnIndex": 26,
                    "endColumnIndex": 27,
                },
                "cell": {"userEnteredValue": {"formulaValue": formula}},
                "fields": "userEnteredValue",
            }
        }
