"""Report configuration readiness and store manually reviewed draft revisions."""

import json
from datetime import datetime, timezone
from uuid import uuid4

from ..config import ConfigError
from ..domain import fingerprint, validate_draft
from ..workflows import channel_evidence


def doctor(db, settings):
    current = db.execute(
        """SELECT current_database() AS database,to_regclass('schema_migrations') IS NOT NULL AS migrated,
           (SELECT rolsuper FROM pg_roles WHERE rolname=current_user) AS admin"""
    ).fetchone()
    ready = {
        name: bool(settings.get(name))
        for name in (
            "YOUTUBE_API_KEY",
            "GROQ_API_KEY",
            "GOOGLE_SHEETS_ID",
            "GOOGLE_SHEETS_SERVICE_ACCOUNT_JSON",
            "CHANNELSCOUT_OFFER",
            "GMAIL_OAUTH_REFRESH_TOKEN",
        )
    }
    current["paused"] = (
        db.execute("SELECT paused FROM sender_control WHERE singleton").fetchone()[
            "paused"
        ]
        if current["migrated"]
        else True
    )
    print(
        json.dumps(
            {
                **current,
                "credentials_configured": ready,
                "dry_run": settings.flag("OUTREACH_DRY_RUN", True),
            }
        )
    )


def revise_draft(db, channel_id, path):
    with db.conn.transaction():
        current = db.execute(
            """SELECT * FROM channels WHERE id=%s AND selection='Qualified'
               AND metadata_at>now()-interval '29 days' AND contact_status='Verified public contact' FOR UPDATE""",
            (channel_id,),
        ).fetchone()
        if not current or not current["contact_email"]:
            raise ConfigError(
                "The lead needs a current verified contact before revising the draft"
            )
        contact = current["metadata"].get("video_public_contact")
        evidence = channel_evidence(
            current["metadata"],
            include_titles=bool(
                contact and current["contact_source"] == contact["source"]
            ),
        )
        output = validate_draft(path.read_text(encoding="utf-8-sig"), evidence)
        if output.status != "draft":
            raise ConfigError("A revised draft must have draft status")
        key = (
            fingerprint(channel_id, current["contact_email"], evidence)
            + ":"
            + str(uuid4())
        )
        draft_id = db.save_draft(
            channel_id, current["contact_email"], output, key, "human", "reviewed"
        )
        db.draft_result(
            channel_id,
            current["contact_email"],
            current["contact_source"],
            current["contact_status"],
            "Pending Approval",
            max(current["draft_due"], datetime.now(timezone.utc)),
        )
    print(f"New draft version {draft_id} is pending approval.")
