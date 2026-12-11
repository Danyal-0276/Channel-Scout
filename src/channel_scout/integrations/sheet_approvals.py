"""Read protected reviewer decisions and validate the ranges that bind them to drafts."""

from .http import ApiError, request
from .sheet_schema import (
    APPROVAL_HEADERS, INLINE_APPROVAL_EVIDENCE, INLINE_APPROVAL_HEADER,
    INLINE_APPROVAL_PROTECTION, INLINE_BINDING_COLUMN, INLINE_BINDING_PROTECTION,
)


class SheetApprovals:
    """Approval reads using the Sheets client's credentials and ranges."""

    def has_protected_bindings(self, leads):
        protection = next(
            (
                p
                for p in leads.get("protectedRanges", [])
                if p.get("description") == INLINE_BINDING_PROTECTION
            ),
            None,
        )
        if protection is None:
            return False
        expected = {
            "sheetId": leads["properties"]["sheetId"],
            "startRowIndex": 4,
            "startColumnIndex": INLINE_BINDING_COLUMN,
            "endColumnIndex": INLINE_BINDING_COLUMN + 1,
        }
        editors = protection.get("editors", {})
        account = self.token.credential.service_account_email
        if (
            protection.get("range") != expected
            or protection.get("warningOnly")
            or protection.get("unprotectedRanges")
            or editors.get("domainUsersCanEdit")
            or editors.get("groups")
            or set(editors.get("users", []))
            != ({account, self.approval_editor} - {None})
        ):
            raise ApiError("sheets", "draft_binding_range_not_protected")
        return True

    def inline_approval_cells(self, *, include_binding=False):
        ranges = ["Leads!AE5:AL"]
        if include_binding:
            ranges.append("Leads!CS5:CS")
        data = request(
            self.client,
            "sheets",
            "GET",
            self.url,
            headers=self.token.headers(),
            params={
                "ranges": ranges,
                "fields": "sheets(data(rowData(values(userEnteredValue,note))) )".replace(
                    " ", ""
                ),
            },
        )
        grids = data["sheets"][0]["data"]
        approvals = [row.get("values", []) for row in grids[0].get("rowData", [])]
        if include_binding:
            bindings = grids[1].get("rowData", [])
            for index, row in enumerate(approvals):
                binding = (
                    bindings[index].get("values", []) if index < len(bindings) else []
                )
                approvals[index] = (
                    row + [{}] * (8 - len(row)) + [binding[0] if binding else {}]
                )
        return approvals

    def verified_approvals(self):
        tabs = {
            sheet["properties"]["title"]: sheet
            for sheet in self.metadata().get("sheets", [])
        }
        leads = tabs.get("Leads")
        if leads and self.rows("'Leads'!AL4") == [[INLINE_APPROVAL_HEADER]]:
            account = self.token.credential.service_account_email
            expected_range = {
                "sheetId": leads["properties"]["sheetId"],
                "startRowIndex": 4,
                "startColumnIndex": 37,
                "endColumnIndex": 38,
            }
            if not any(
                item.get("description") == INLINE_APPROVAL_PROTECTION
                and item.get("range") == expected_range
                and not item.get("warningOnly")
                and not item.get("unprotectedRanges")
                and not item.get("editors", {}).get("domainUsersCanEdit")
                and not item.get("editors", {}).get("groups")
                and set(item.get("editors", {}).get("users", []))
                == ({account, self.approval_editor} - {None})
                for item in leads.get("protectedRanges", [])
            ):
                raise ApiError("sheets", "inline_approval_range_not_protected")
            independent_binding = self.has_protected_bindings(leads)
            cells = (
                self.inline_approval_cells(include_binding=True)
                if independent_binding
                else self.inline_approval_cells()
            )
            approvals = []
            for row in cells:
                if len(row) < 8 or row[7].get("userEnteredValue") != {
                    "stringValue": "Approved"
                }:
                    continue
                binding = (
                    row[8].get("userEnteredValue", {}).get("stringValue", "")
                    if independent_binding
                    else row[7].get("note", "")
                )
                note = binding.split()
                channel = row[0].get("userEnteredValue", {}).get("stringValue")
                if len(note) == 3 and note[0] == channel:
                    approvals.append(
                        [note[1], note[2], "Approve", INLINE_APPROVAL_EVIDENCE]
                    )
            return approvals
        item = tabs.get("Approvals")
        if not item:
            raise ApiError("sheets", "approval_tab_missing")
        sheet_id = item["properties"]["sheetId"]
        protected = any(
            # Sheets omits the output-only flag when the requesting user cannot edit.
            protection.get("requestingUserCanEdit", False) is False
            and not protection.get("warningOnly")
            and not protection.get("unprotectedRanges")
            and protection.get("range", {}).get("sheetId") == sheet_id
            and protection["range"].get("startRowIndex", 0) == 0
            and protection["range"].get("startColumnIndex", 0) == 0
            and "endRowIndex" not in protection["range"]
            and "endColumnIndex" not in protection["range"]
            for protection in item.get("protectedRanges", [])
        )
        if not protected:
            raise ApiError("sheets", "approval_tab_not_protected")
        rows = self.rows("'Approvals'!A1:D", params={"valueRenderOption": "FORMULA"})
        if not rows or rows[0] != APPROVAL_HEADERS:
            raise ApiError("sheets", "invalid_approval_headers")
        return rows[1:]
