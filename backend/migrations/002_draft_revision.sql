ALTER TABLE interviews ADD COLUMN IF NOT EXISTS draft_revision integer NOT NULL DEFAULT 0;
INSERT INTO schema_migrations(version) VALUES (2) ON CONFLICT DO NOTHING;
