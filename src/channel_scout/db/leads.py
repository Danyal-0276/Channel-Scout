"""Persist keyword schedules, channel matches, contact edits, and lead lifecycle state."""

from psycopg.types.json import Jsonb

from ..integrations import ApiError


class LeadQueries:
    """Lead acquisition and state changes using the shared session."""

    def keywords(self, records):
        enabled = {row["id"] for row in records}
        with self.conn.transaction():
            previous = {
                row["id"]
                for row in self.execute(
                    "SELECT id FROM keywords WHERE enabled"
                ).fetchall()
            }
            self.execute(
                "UPDATE keywords SET enabled=false WHERE enabled AND NOT (id=ANY(%s))",
                (list(enabled),),
            )
            for row in records:
                self.execute(
                    """INSERT INTO keywords (id,niche,query,mode,target_format,criteria)
                       VALUES (%(id)s,%(niche)s,%(query)s,%(mode)s,%(target_format)s,%(criteria)s)
                       ON CONFLICT (id) DO UPDATE SET enabled=true, niche=excluded.niche, query=excluded.query,
                       target_format=excluded.target_format, criteria=excluded.criteria,
                       next_run_at=CASE WHEN NOT keywords.enabled OR keywords.target_format<>excluded.target_format
                                        THEN now() ELSE keywords.next_run_at END""",
                    {**row, "criteria": Jsonb(row.get("criteria", {}))},
                )
            if changed := previous ^ enabled:
                affected = self.execute(
                    "SELECT DISTINCT channel_id FROM channel_matches WHERE keyword_id=ANY(%s)",
                    (list(changed),),
                ).fetchall()
                ids = [entry["channel_id"] for entry in affected]
                self.recompute_selection(ids)
                self.execute(
                    "UPDATE channels SET sheet_revision=sheet_revision+1 WHERE id=ANY(%s)",
                    (ids,),
                )
        return self.execute(
            "SELECT * FROM keywords WHERE enabled AND next_run_at<=now() ORDER BY next_run_at,id"
        ).fetchall()

    def schedule_keyword(self, key, due, success):
        self.execute(
            "UPDATE keywords SET next_run_at=%s, failures=CASE WHEN %s THEN 0 ELSE failures+1 END WHERE id=%s",
            (due, success, key),
        )

    def ingest(self, keyword, rows):
        inserted = set()
        with self.conn.transaction():
            for row in rows:
                current = self.execute(
                    "SELECT id FROM channels WHERE id=%s FOR UPDATE", (row["id"],)
                ).fetchone()
                if current is None and row["selection"] == "Qualified":
                    inserted.add(row["id"])
                self.execute(
                    """INSERT INTO channels (id, metadata, metadata_at, selection, selection_reason)
                       VALUES (%s,%s,now(),%s,%s)
                       ON CONFLICT (id) DO UPDATE SET metadata=excluded.metadata, metadata_at=now(),
                         sheet_revision=channels.sheet_revision+1""",
                    (
                        row["id"],
                        Jsonb(row["metadata"]),
                        row["selection"],
                        row["reason"],
                    ),
                )
                if "public_email" in row and row["selection"] != "Excluded":
                    email = row["public_email"]
                    channel_source = f"https://www.youtube.com/channel/{row['id']}"
                    source = (
                        row.get("public_email_source", channel_source)
                        if email
                        else None
                    )
                    self.execute(
                        """UPDATE channels SET contact_email=%s,contact_source=%s,contact_status=%s,
                           draft_status=CASE WHEN draft_status='Pending Approval' AND contact_email IS DISTINCT FROM %s
                                             THEN 'Needs Review' ELSE draft_status END,
                           draft_due=CASE WHEN contact_email IS DISTINCT FROM %s THEN now() ELSE draft_due END
                           WHERE id=%s AND contact_status NOT IN ('Manual contact','Invalid manual email')
                           AND (contact_source=%s OR starts_with(contact_source,'https://www.youtube.com/watch?v=')
                                OR (%s::text IS NOT NULL AND contact_email IS NULL))
                           AND (contact_email,contact_source) IS DISTINCT FROM (%s,%s)""",
                        (
                            email,
                            source,
                            "Verified public contact" if email else "Unchecked",
                            email,
                            email,
                            row["id"],
                            channel_source,
                            email,
                            email,
                            source,
                        ),
                    )
                self.execute(
                    """INSERT INTO channel_matches (channel_id,keyword_id,video_id,selection,selection_reason,location_match)
                       VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (channel_id,keyword_id) DO UPDATE
                       SET video_id=excluded.video_id,matched_at=now(),selection=excluded.selection,
                           selection_reason=excluded.selection_reason,location_match=excluded.location_match""",
                    (
                        row["id"],
                        keyword["id"],
                        row["match"],
                        row["selection"],
                        row["reason"],
                        row.get("location_match", "Any location"),
                    ),
                )
            self.recompute_selection([row["id"] for row in rows])
        return inserted

    def recompute_selection(self, ids):
        if not ids:
            return
        self.execute(
            """WITH best AS (
                   SELECT DISTINCT ON (m.channel_id) m.channel_id,m.selection,m.selection_reason
                   FROM channel_matches m JOIN keywords k ON k.id=m.keyword_id
                   WHERE k.enabled AND m.matched_at>now()-interval '29 days' AND m.channel_id=ANY(%s)
                   ORDER BY m.channel_id,CASE m.selection WHEN 'Qualified' THEN 0 WHEN 'Needs Review' THEN 1 ELSE 2 END,
                            m.matched_at DESC,m.keyword_id
               )
               UPDATE channels c SET selection=COALESCE(best.selection,'Excluded'),
                      selection_reason=COALESCE(best.selection_reason,'no_active_keyword_match'),
                      sheet_revision=c.sheet_revision+1
               FROM unnest(%s::text[]) AS selected(id) LEFT JOIN best ON best.channel_id=selected.id
               WHERE c.id=selected.id AND c.metadata<>'{}'::jsonb AND
                     (c.selection,c.selection_reason) IS DISTINCT FROM
                         (COALESCE(best.selection,'Excluded'),COALESCE(best.selection_reason,'no_active_keyword_match'))""",
            (ids, ids),
        )

    def set_manual_emails(self, emails):
        if not emails:
            return 0
        ids, values = zip(*emails.items(), strict=True)
        return self.execute(
            """WITH incoming AS (
                   SELECT id, NULLIF(email,'') AS email,
                          CASE WHEN email IS NULL THEN 'Invalid manual email'
                               WHEN email='' THEN 'Unchecked' ELSE 'Manual contact' END AS status
                   FROM unnest(%s::text[],%s::text[]) AS entries(id,email)
               )
               UPDATE channels c SET contact_email=i.email,contact_source=NULL,contact_status=i.status,
                      draft_status=CASE WHEN i.status='Manual contact' AND c.contact_email=i.email
                                        THEN c.draft_status ELSE 'Needs Review' END,
                      draft_due=CASE WHEN i.status='Manual contact' AND c.contact_email=i.email
                                     THEN c.draft_due ELSE now() END,
                      sheet_revision=sheet_revision+1
               FROM incoming i WHERE c.id=i.id AND (
                   (i.status<>'Unchecked' AND (c.contact_status,c.contact_email) IS DISTINCT FROM (i.status,i.email))
                   OR (i.status='Unchecked' AND c.contact_status IN ('Manual contact','Invalid manual email'))
               )""",
            (list(ids), list(values)),
        ).rowcount

    def register_manual_lead(self, channel_id, metadata, email, niche, intake_key):
        return (
            self.execute(
                """INSERT INTO channels AS existing (
                   id,metadata,metadata_at,selection,selection_reason,contact_email,contact_status,
                   manual_niche,manual_intake_key
               )
               SELECT %s,%s,now(),'Needs Review','added_by_abdullah',%s,'Manual contact',%s,%s
               WHERE NOT EXISTS (SELECT 1 FROM suppressions WHERE normalized_recipient=%s)
                 AND NOT EXISTS (
                     SELECT 1 FROM send_attempts WHERE normalized_recipient=%s AND status<>'Rejected'
                 )
               ON CONFLICT (id) DO UPDATE SET
                   metadata=EXCLUDED.metadata,metadata_at=now(),
                   contact_email=EXCLUDED.contact_email,contact_source=NULL,contact_status='Manual contact',
                   manual_niche=EXCLUDED.manual_niche,manual_intake_key=EXCLUDED.manual_intake_key,
                   draft_status='Needs Review',draft_due=now(),sheet_revision=existing.sheet_revision+1
               WHERE starts_with(EXCLUDED.manual_intake_key,'inline:')
                 AND existing.sheet_synced=0 AND existing.manual_intake_key IS NULL
                 AND existing.archive_reason IS NULL
                 AND NOT EXISTS (SELECT 1 FROM send_attempts
                                 WHERE channel_id=existing.id AND status<>'Rejected')
               RETURNING id""",
                (channel_id, Jsonb(metadata), email, niche, intake_key, email, email),
            ).fetchone()
            is not None
        )

    def set_lead_actions(self, actions):
        if not actions:
            return 0
        ids, reasons = zip(*actions.items(), strict=True)
        return self.execute(
            """UPDATE channels c SET archive_reason=incoming.reason,archive_updated_at=now(),
               draft_status='Needs Review',draft_due=now(),sheet_revision=sheet_revision+1
               FROM unnest(%s::text[],%s::text[]) AS incoming(id,reason)
               WHERE c.id=incoming.id AND c.archive_reason IS DISTINCT FROM incoming.reason""",
            (list(ids), list(reasons)),
        ).rowcount

    def archived_channels(self, ids):
        return {
            row["id"]: row["archive_reason"]
            for row in self.execute(
                "SELECT id,archive_reason FROM channels WHERE id=ANY(%s) AND archive_reason IS NOT NULL",
                (ids,),
            )
        }

    def label_format(self, channel_id, content, upload, evidence):
        result = self.execute(
            """UPDATE channels SET reviewed_content_format=%s,reviewed_upload_format=%s,
               format_evidence=%s,sheet_revision=sheet_revision+1 WHERE id=%s""",
            (content, upload, evidence, channel_id),
        )
        if not result.rowcount:
            raise ApiError("review", "lead_missing")

    def expire_metadata(self):
        with self.conn.transaction():
            self.execute(
                """UPDATE channels SET metadata='{}'::jsonb,selection='Needs Review',
                   selection_reason='metadata_expired',draft_status='Needs Review',sheet_revision=sheet_revision+1,
                   contact_email=CASE WHEN contact_status='Manual contact' THEN contact_email END,contact_source=NULL,
                   contact_status=CASE WHEN contact_status IN ('Manual contact','Invalid manual email') THEN contact_status ELSE 'Unchecked' END
                   WHERE metadata<>'{}'::jsonb AND metadata_at<=now()-interval '29 days'""",
            )
            self.execute(
                """UPDATE channel_matches SET video_id=NULL
                            WHERE video_id IS NOT NULL AND matched_at<=now()-interval '29 days'"""
            )
            aged = self.execute(
                """SELECT DISTINCT m.channel_id FROM channel_matches m
                   JOIN keywords k ON k.id=m.keyword_id
                   JOIN channels c ON c.id=m.channel_id
                   WHERE k.enabled AND m.matched_at<=now()-interval '29 days' AND c.metadata<>'{}'::jsonb""",
            ).fetchall()
            self.recompute_selection([row["channel_id"] for row in aged])
