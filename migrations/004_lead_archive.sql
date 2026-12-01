ALTER TABLE channels
    ADD COLUMN archive_reason text CHECK (archive_reason IN ('No email', 'No reply', 'Other')),
    ADD COLUMN archive_updated_at timestamptz;
