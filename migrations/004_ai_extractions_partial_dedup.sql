-- 004_ai_extractions_partial_dedup.sql
-- Fix poisoned SHA-256 deduplication cache on ai_extractions:
-- Only successful extractions ('EXTRACTED', 'SUBMITTED') participate in the
-- unique dedup index so transient MANUAL_ENTRY failures remain audited without
-- blocking subsequent retries of the exact same file.

ALTER TABLE ai_extractions
    DROP CONSTRAINT IF EXISTS uq_ai_extractions_sha256_prompt;

CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_extractions_success_sha256_prompt
    ON ai_extractions (file_sha256, prompt_version)
    WHERE status IN ('EXTRACTED', 'SUBMITTED');

INSERT INTO schema_migrations (version)
VALUES ('004_ai_extractions_partial_dedup')
ON CONFLICT (version) DO NOTHING;
