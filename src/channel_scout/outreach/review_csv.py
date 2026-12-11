"""Export the current review queue for operators who need an offline copy."""

import csv

from ..integrations import LEAD_HEADERS
from ..sheets_sync import lead_row

REVIEW_COLUMNS = (
    "Priority",
    "Channel",
    "Channel URL",
    "Target Area",
    "Location Match",
    "Contact Email",
    "Contact Source URL",
    "Subject",
    "Draft Body",
    "Draft ID",
    "Review Decision",
    "Notes",
)


def outreach_review_rows(db):
    for lead in db.pending_channels(None, export=True):
        record = dict(zip(LEAD_HEADERS, lead_row(lead)))
        if record["Outreach Status"] == "Pending Approval":
            yield {field: record.get(field, "") for field in REVIEW_COLUMNS}


def export_review_csv(db, path):
    rows = list(outreach_review_rows(db))
    with path.open("x", encoding="utf-8-sig", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=REVIEW_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    field: (
                        "'" + value
                        if value.lstrip()[:1] in {"=", "+", "-", "@"}
                        else value
                    )
                    for field, value in row.items()
                }
            )
    return len(rows)
