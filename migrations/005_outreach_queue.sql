ALTER TABLE drafts ADD COLUMN delivery_hold text;
ALTER TABLE send_attempts
    ADD COLUMN retry_at timestamptz,
    ADD COLUMN attempt_count integer NOT NULL DEFAULT 1 CHECK (attempt_count BETWEEN 1 AND 3);
