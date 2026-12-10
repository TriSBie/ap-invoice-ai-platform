-- 006_performance_indexes.sql
-- Performance & query-plan hardening based on EXPLAIN (ANALYZE, BUFFERS) audit:
-- 1. Align idx_erp_outbox_pending predicate with claim_pending_batch (includes PROCESSING lease reclaim).
-- 2. Add standalone (created_at DESC, id DESC) index on invoices for unfiltered listing.
-- 3. Add composite (status, created_at DESC, id DESC) index on ai_extractions for status filtering.

DROP INDEX IF EXISTS idx_erp_outbox_pending;

CREATE INDEX IF NOT EXISTS idx_erp_outbox_pending
    ON erp_outbox (next_retry_at ASC, id ASC)
    WHERE status IN ('PENDING', 'FAILED', 'PROCESSING');

CREATE INDEX IF NOT EXISTS idx_invoices_created
    ON invoices (created_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS idx_ai_extractions_status_created
    ON ai_extractions (status, created_at DESC, id DESC);

INSERT INTO schema_migrations (version)
VALUES ('006_performance_indexes')
ON CONFLICT (version) DO NOTHING;
