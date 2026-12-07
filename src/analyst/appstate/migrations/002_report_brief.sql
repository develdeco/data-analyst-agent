-- Reports keep the brief they were written from (Reports screen list and re-runs).
ALTER TABLE reports ADD COLUMN IF NOT EXISTS brief text NOT NULL DEFAULT '';
CREATE INDEX IF NOT EXISTS reports_created_at_idx ON reports (created_at DESC);
