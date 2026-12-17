-- Run against the configured EP Postgres backend, with API/workers stopped.
BEGIN;
LOCK TABLE analysis_jobs IN ACCESS EXCLUSIVE MODE;
ALTER TABLE analysis_jobs DROP CONSTRAINT IF EXISTS analysis_jobs_resource_class_check;
ALTER TABLE analysis_jobs ADD CONSTRAINT analysis_jobs_resource_class_check
    CHECK (resource_class IN ('cpu', 'gpu', 'sandbox'));
INSERT INTO schema_migrations(version, description) VALUES (32, 'Host sandbox job queue')
    ON CONFLICT (version) DO NOTHING;
COMMIT;
