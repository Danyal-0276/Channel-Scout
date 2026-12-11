"""Record current approvals and guard Gmail submissions with transactional claims."""

from ..integrations import ApiError, INLINE_APPROVAL_EVIDENCE
from .predicates import _OUTREACH_LEAD


class DeliveryQueries:
    """Approval and send state using the shared session."""

    def enable_sender(self, enabled):
        with self.conn.transaction():
            self.lock_transaction("delivery")
            self.execute(
                "UPDATE sender_control SET paused=%s WHERE singleton", (not enabled,)
            )

    def import_approvals(self, approvals):
        with self.conn.transaction():
            self.lock_transaction("delivery")
            self.execute(
                "UPDATE approvals SET revoked_at=now() WHERE revoked_at IS NULL AND NOT (draft_id=ANY(%s))",
                (list(approvals),),
            )
            cleared = self.execute(
                """WITH cleared AS (
                       UPDATE drafts SET delivery_hold=NULL
                       WHERE delivery_hold IS NOT NULL AND NOT (id=ANY(%s)) RETURNING channel_id
                   )
                   UPDATE channels SET sheet_revision=sheet_revision+1 WHERE id IN (SELECT channel_id FROM cleared)""",
                (list(approvals),),
            )
            for draft_id, decision in approvals.items():
                self.execute(
                    """INSERT INTO approvals (draft_id,eligibility_evidence)
                       SELECT id,%s FROM drafts WHERE id=%s AND review_token=%s
                       ON CONFLICT (draft_id) DO UPDATE SET revoked_at=NULL,approved_at=now()
                       WHERE approvals.revoked_at IS NOT NULL AND approvals.eligibility_evidence=%s
                         AND excluded.eligibility_evidence=%s""",
                    (
                        decision["evidence"],
                        draft_id,
                        decision["token"],
                        INLINE_APPROVAL_EVIDENCE,
                        INLINE_APPROVAL_EVIDENCE,
                    ),
                )
                self.execute(
                    """UPDATE approvals SET revoked_at=now() WHERE draft_id=%s AND revoked_at IS NULL
                       AND (eligibility_evidence<>%s OR NOT EXISTS
                            (SELECT 1 FROM drafts WHERE id=%s AND review_token=%s))""",
                    (draft_id, decision["evidence"], draft_id, decision["token"]),
                )
        return cleared.rowcount

    def approval_order(self, draft_ids):
        return [
            row["draft_id"]
            for row in self.execute(
                "SELECT draft_id FROM approvals WHERE draft_id=ANY(%s) ORDER BY approved_at,draft_id",
                (list(draft_ids),),
            )
        ]

    def accepted_delivery_reasons(self, draft_ids):
        rows = self.execute(
            """SELECT DISTINCT ON (d.id) d.id, CASE WHEN a.channel_id=d.channel_id THEN 'already_sent'
                                  ELSE 'duplicate_recipient' END AS reason
               FROM drafts d JOIN send_attempts a ON a.status='Gmail Accepted'
                  AND (a.channel_id=d.channel_id OR a.normalized_recipient=d.recipient)
               WHERE d.id=ANY(%s)
               ORDER BY d.id, (a.channel_id=d.channel_id) DESC""",
            (list(draft_ids),),
        ).fetchall()
        return {row["id"]: row["reason"] for row in rows}

    def delivery_hold(self, cap):
        row = self.execute(
            """SELECT CASE
                 WHEN EXISTS (SELECT 1 FROM send_attempts WHERE retry_at>now()) THEN 'gmail_backoff'
                 WHEN (SELECT count(*) FROM send_attempts
                       WHERE (claimed_at AT TIME ZONE 'Asia/Karachi')::date=(now() AT TIME ZONE 'Asia/Karachi')::date)>=%s
                   THEN 'daily_cap'
                 WHEN paused THEN 'sender_paused'
               END AS reason FROM sender_control WHERE singleton""",
            (cap,),
        ).fetchone()
        return row["reason"]

    def store_delivery_holds(self, holds):
        if not holds:
            return 0
        draft_ids, reasons = zip(*holds.items(), strict=True)
        return self.execute(
            """WITH changed AS (
                   UPDATE drafts d SET delivery_hold=next.reason
                   FROM unnest(%s::uuid[],%s::text[]) AS next(id,reason)
                   WHERE d.id=next.id AND d.delivery_hold IS DISTINCT FROM next.reason
                   RETURNING d.channel_id
               )
               UPDATE channels SET sheet_revision=sheet_revision+1 WHERE id IN (SELECT channel_id FROM changed)""",
            (list(draft_ids), list(reasons)),
        ).rowcount

    def eligible(self, draft_id, days):
        return self.execute(
            f"""SELECT d.*,c.contact_status FROM drafts d JOIN approvals a ON a.draft_id=d.id
               JOIN channels c ON c.id=d.channel_id
               WHERE d.id=%s AND a.revoked_at IS NULL AND a.approved_at>now()-(%s*interval '1 day')
               AND {_OUTREACH_LEAD} AND c.archive_reason IS NULL AND c.metadata_at>now()-interval '29 days'
               AND (c.archive_updated_at IS NULL OR d.created_at>c.archive_updated_at)
               AND c.contact_email=d.recipient AND c.contact_status IN ('Verified public contact','Manual contact')
               AND c.draft_status='Pending Approval'
               AND d.id=(SELECT latest.id FROM drafts latest WHERE latest.channel_id=c.id
                         ORDER BY latest.created_at DESC,latest.id DESC LIMIT 1)
               AND NOT EXISTS (SELECT 1 FROM suppressions WHERE normalized_recipient=d.recipient)
               AND NOT EXISTS (SELECT 1 FROM send_attempts s WHERE
                  (s.draft_id=d.id AND (s.status<>'Rejected' OR s.retry_at IS NULL OR
                      s.retry_at>now() OR s.attempt_count>=3 OR
                      (s.claimed_at AT TIME ZONE 'Asia/Karachi')::date >= (now() AT TIME ZONE 'Asia/Karachi')::date))
                  OR (s.status<>'Rejected' AND (s.channel_id=d.channel_id OR s.normalized_recipient=d.recipient)))""",
            (draft_id, days),
        ).fetchone()

    def claim(self, draft_id, days, cap):
        """Reserve one delivery attempt after checking approval and capacity under the send lock."""
        with self.conn.transaction():
            self.lock_transaction("delivery")
            if self.delivery_hold(cap):
                return None
            self.execute(
                """SELECT c.id FROM channels c JOIN drafts d ON d.channel_id=c.id
                            WHERE d.id=%s FOR UPDATE OF c""",
                (draft_id,),
            ).fetchone()
            if not (draft := self.eligible(draft_id, days)):
                return None
            message_id = f"<{draft_id}@channelscout.local>"
            claim = self.execute(
                """INSERT INTO send_attempts (draft_id,channel_id,normalized_recipient,status,message_id)
                   VALUES (%s,%s,%s,'Sending',%s)
                   ON CONFLICT (draft_id) DO UPDATE SET status='Sending', reason=NULL, retry_at=NULL,
                       finished_at=NULL, claimed_at=now(), attempt_count=send_attempts.attempt_count+1
                   WHERE send_attempts.status='Rejected' AND send_attempts.retry_at<=now()
                     AND send_attempts.attempt_count<3
                   RETURNING message_id,attempt_count""",
                (draft_id, draft["channel_id"], draft["recipient"], message_id),
            ).fetchone()
            return (
                (
                    {**draft, "attempt_count": claim["attempt_count"]},
                    claim["message_id"],
                )
                if claim
                else None
            )

    def finish_send(
        self, draft_id, status, gmail_id=None, reason=None, *, retry_at=None
    ):
        with self.conn.transaction():
            row = self.execute(
                """UPDATE send_attempts SET status=%s,gmail_id=%s,reason=%s,retry_at=%s,finished_at=now()
                   WHERE draft_id=%s AND status='Sending' RETURNING channel_id""",
                (status, gmail_id, reason, retry_at, draft_id),
            ).fetchone()
            if row:
                self.execute(
                    "UPDATE channels SET sheet_revision=sheet_revision+1 WHERE id=%s",
                    (row["channel_id"],),
                )

    def expire_claims(self):
        with self.conn.transaction():
            return self.execute(
                """WITH stale AS (
                       UPDATE send_attempts SET status='Needs Review',reason='worker_lost',finished_at=now()
                       WHERE status='Sending' AND claimed_at<now()-interval '10 minutes' RETURNING channel_id
                   )
                   UPDATE channels SET sheet_revision=sheet_revision+1 WHERE id IN (SELECT channel_id FROM stale)""",
            ).rowcount

    def resolve_send(self, draft_id, gmail_id):
        with self.conn.transaction():
            self.lock_transaction("delivery")
            row = self.execute(
                """UPDATE send_attempts SET status=%s,gmail_id=%s,reason='reconciled_by_operator',finished_at=now()
                   WHERE draft_id=%s AND status='Needs Review' RETURNING channel_id""",
                ("Gmail Accepted" if gmail_id else "Rejected", gmail_id, draft_id),
            ).fetchone()
            if not row:
                raise ApiError("sender", "no_uncertain_send_for_draft")
            self.execute(
                "UPDATE channels SET sheet_revision=sheet_revision+1 WHERE id=%s",
                (row["channel_id"],),
            )

    def suppress(self, recipient):
        with self.conn.transaction():
            self.lock_transaction("delivery")
            self.execute(
                "INSERT INTO suppressions (normalized_recipient) VALUES (%s) ON CONFLICT DO NOTHING",
                (recipient,),
            )
