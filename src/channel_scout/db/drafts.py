"""Version outreach drafts and track the lead revisions still waiting for Sheets projection."""

import secrets
from uuid import uuid4

from psycopg.types.json import Jsonb

from ..integrations import ApiError
from .predicates import _OUTREACH_LEAD


class DraftQueries:
    """Draft persistence and projection queries using the shared session."""

    def drafting_queue(self, limit, refresh=False, *, contact_ready=None, scope="all"):
        return self.execute(
            f"""SELECT c.* FROM channels c WHERE ({_OUTREACH_LEAD} OR c.manual_intake_key IS NOT NULL)
               AND c.archive_reason IS NULL
               AND metadata_at>now()-interval '29 days'
               AND (draft_due<=now() OR (%s AND draft_status='Pending Approval'))
               AND contact_status<>'Invalid manual email'
               AND (c.selection='Qualified' OR contact_status IN ('Manual contact','Verified public contact'))
               AND CASE %s WHEN 'manual' THEN contact_status='Manual contact' AND draft_status<>'Pending Approval'
                           WHEN 'existing' THEN (c.sheet_synced>0 OR c.manual_intake_key IS NOT NULL)
                               AND contact_email IS NOT NULL
                               AND contact_status IN ('Manual contact','Verified public contact')
                               AND draft_status<>'Pending Approval'
                           WHEN 'public' THEN contact_status<>'Manual contact' ELSE true END
               AND NOT EXISTS (SELECT 1 FROM send_attempts s WHERE s.channel_id=c.id AND s.status<>'Rejected')
               AND (%s::boolean IS NULL OR
                    (contact_status IN ('Manual contact','Verified public contact'))=%s)
               ORDER BY (contact_status='Manual contact' AND draft_status<>'Pending Approval') DESC,
                        (contact_status='Manual contact') DESC,
                        (contact_status='Verified public contact') DESC,
                        (draft_status='Pending Approval' AND %s) DESC,draft_due,id LIMIT %s""",
            (refresh, scope, contact_ready, contact_ready, refresh, limit),
        ).fetchall()

    def save_draft(
        self, channel_id, recipient, output, draft_fingerprint, provider, model
    ):
        with self.conn.transaction():
            channel = self.execute(
                "SELECT id FROM channels WHERE id=%s FOR UPDATE", (channel_id,)
            ).fetchone()
            if not channel:
                raise ApiError("drafting", "lead_missing")
            current = self.latest_draft(channel_id)
            if current and current["fingerprint"] == draft_fingerprint:
                return current["id"]
            draft_id = uuid4()
            self.execute(
                """INSERT INTO drafts (id,channel_id,recipient,subject,body,evidence_ids,fingerprint,provider,model,review_token)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    draft_id,
                    channel_id,
                    recipient,
                    output.subject,
                    output.body,
                    Jsonb(output.evidence_ids),
                    draft_fingerprint,
                    provider,
                    model,
                    secrets.token_urlsafe(24),
                ),
            )
            return draft_id

    def latest_draft(self, channel_id):
        return self.execute(
            "SELECT * FROM drafts WHERE channel_id=%s ORDER BY created_at DESC,id DESC LIMIT 1",
            (channel_id,),
        ).fetchone()

    def draft_result(self, channel_id, contact, source, contact_status, status, due):
        self.execute(
            """UPDATE channels SET contact_email=%s,contact_source=%s,contact_status=%s,draft_status=%s,
               draft_due=%s,sheet_revision=sheet_revision+1 WHERE id=%s""",
            (contact, source, contact_status, status, due, channel_id),
        )

    def pending_channels(
        self,
        limit,
        *,
        export=False,
        sheet_ids=None,
        require_recent_upload=False,
        existing_only=False,
        manual_inline_ids=None,
    ):
        return self.execute(
            f"""SELECT c.*, d.id AS draft_id,d.subject,d.body,d.review_token,d.recipient,
                      s.status AS send_status, s.reason AS send_reason, s.retry_at, s.attempt_count,
                      d.delivery_hold,
                      CASE WHEN s.reason IS DISTINCT FROM 'reconciled_by_operator' THEN s.finished_at END AS sent_at,
                      COALESCE((SELECT jsonb_agg(jsonb_build_object('niche', k.niche, 'query', k.query,
                      'mode', k.mode,'criteria', k.criteria,'location_match',m.location_match)
                      ORDER BY k.niche,k.query,k.mode) FROM channel_matches m
                      JOIN keywords k ON k.id=m.keyword_id WHERE m.channel_id=c.id
                      AND k.enabled AND m.matched_at>now()-interval '29 days'),'[]'::jsonb) AS matches,
                      (SELECT k.niche FROM channel_matches m JOIN keywords k ON k.id=m.keyword_id
                       WHERE m.channel_id=c.id AND btrim(k.niche)<>''
                       ORDER BY m.matched_at DESC,m.keyword_id LIMIT 1) AS last_matched_niche
               FROM channels c
               LEFT JOIN LATERAL (SELECT * FROM drafts WHERE channel_id=c.id ORDER BY created_at DESC,id DESC LIMIT 1) d ON true
               LEFT JOIN LATERAL (SELECT * FROM send_attempts WHERE channel_id=c.id
                                  AND (status<>'Rejected' OR draft_id=d.id)
                                  ORDER BY (status<>'Rejected') DESC,claimed_at DESC LIMIT 1) s ON true
               CROSS JOIN LATERAL (
                   SELECT c.id=ANY(%s::text[]) AS present,
                          c.archive_reason IS NULL
                          AND COALESCE(c.manual_intake_key NOT LIKE 'inline:%%', true) AND (
                              c.selection='Qualified' OR
                              (c.selection='Needs Review' AND c.contact_status='Verified public contact')
                          ) AND (NOT %s OR EXISTS (
                              SELECT 1 FROM jsonb_array_elements_text(
                                  COALESCE(c.metadata->'publications', '[]'::jsonb)
                              ) AS uploads(published)
                              WHERE CASE WHEN published ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T'
                                  THEN published::timestamptz BETWEEN now()-interval '90 days' AND now()
                                  ELSE false END
                          )) AS publishable,
                          (%s::text[] IS NOT NULL AND c.manual_intake_key IS NOT NULL AND c.archive_reason IS NULL
                              AND (c.manual_intake_key NOT LIKE 'inline:%%' OR c.id=ANY(%s::text[]))
                              AND c.metadata<>'{{}}'::jsonb) AS importable
               ) sheet
               WHERE (NOT %s AND (NOT %s OR sheet.present OR sheet.importable)
                      AND (sheet.present IS NULL OR sheet.present OR sheet.publishable OR sheet.importable)
                      AND (c.sheet_synced<c.sheet_revision OR (NOT sheet.present AND (sheet.publishable OR sheet.importable))
                           OR (sheet.importable AND NOT (c.id=ANY(%s::text[])))))
                  OR (%s AND {_OUTREACH_LEAD} AND c.archive_reason IS NULL AND c.metadata_at>now()-interval '29 days'
                      AND c.draft_status='Pending Approval' AND c.contact_status IN ('Verified public contact','Manual contact')
                      AND c.contact_email=d.recipient AND s.status IS NULL)
               ORDER BY (s.status IS NOT NULL OR d.delivery_hold IS NOT NULL) DESC,
                        COALESCE(s.status='Gmail Accepted',false) DESC,
                        (c.selection='Qualified' AND c.archive_reason IS NULL
                         AND c.contact_status='Manual contact') DESC,
                        (NOT sheet.present AND sheet.publishable) DESC NULLS LAST,
                        CASE WHEN c.selection='Excluded' THEN 2
                             WHEN c.contact_status='Verified public contact' THEN 0
                             WHEN c.selection='Qualified' THEN 1 ELSE 2 END,
                        c.sheet_synced,c.id LIMIT %s""",
            (
                sheet_ids,
                require_recent_upload,
                manual_inline_ids,
                manual_inline_ids,
                export,
                existing_only,
                manual_inline_ids,
                export,
                limit,
            ),
        ).fetchall()

    def acknowledge_channels(self, leads):
        if leads:
            self.execute(
                """UPDATE channels c SET sheet_synced=GREATEST(c.sheet_synced,p.revision)
                   FROM unnest(%s::text[],%s::bigint[]) AS p(id,revision) WHERE c.id=p.id""",
                (
                    [lead["id"] for lead in leads],
                    [lead["sheet_revision"] for lead in leads],
                ),
            )
