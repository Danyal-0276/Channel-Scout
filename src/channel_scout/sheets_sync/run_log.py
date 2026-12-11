"""Publish completed job summaries and acknowledge each row after Sheets confirms it."""

import json

from .rows import row_index, upsert_row


def sync_run_log(db, sheets, limit, report):
    run_index = row_index(sheets.rows("'Run Log'!A2:M"))
    for run in db.pending_runs(limit):
        data = run["report"]
        row = [
            str(run["id"]),
            run["job"],
            run["started_at"].isoformat(),
            run["finished_at"].isoformat(),
            run["status"],
            *[
                data.get(field, "")
                for field in (
                    "raw_hits",
                    "unique_channels",
                    "qualified",
                    "needs_review",
                    "excluded",
                    "new_leads",
                    "verified_contacts",
                )
            ],
            json.dumps(data, ensure_ascii=False)[:4000],
        ]
        upsert_row(sheets, "Run Log", "M", run_index, row)
        db.execute("UPDATE job_runs SET sheet_synced=true WHERE id=%s", (run["id"],))
        report["runs_synced"] = report.get("runs_synced", 0) + 1
