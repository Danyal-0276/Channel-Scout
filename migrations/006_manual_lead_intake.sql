ALTER TABLE channels
    ADD COLUMN IF NOT EXISTS manual_intake_key text UNIQUE,
    ADD COLUMN IF NOT EXISTS manual_niche text;
