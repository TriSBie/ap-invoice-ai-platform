-- 003_ai_extractions.sql
-- AI/OCR Invoice Extraction Audit, SHA-256 Deduplication, Token/Cost FinOps Tracking,
-- and Graceful Fallback Queue (MANUAL_ENTRY).

CREATE TABLE IF NOT EXISTS ai_extractions (
    id BIGSERIAL PRIMARY KEY,
    file_sha256 VARCHAR(64) NOT NULL,
    filename VARCHAR(255) NOT NULL,
    content_type VARCHAR(100) NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    provider VARCHAR(32) NOT NULL,
    model_name VARCHAR(64) NOT NULL,
    prompt_version VARCHAR(32) NOT NULL,
    status VARCHAR(32) NOT NULL,
    confidence NUMERIC(4, 3) NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    raw_output JSONB NULL,
    extracted_payload JSONB NULL,
    validation_errors JSONB NOT NULL DEFAULT '[]'::jsonb,
    linked_invoice_id BIGINT NULL REFERENCES invoices(id) ON DELETE RESTRICT,
    created_by VARCHAR(64) NOT NULL,
    request_id VARCHAR(64) NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- SHA-256 + prompt_version dedup avoids paying LLM tokens twice for identical uploads
    CONSTRAINT uq_ai_extractions_sha256_prompt UNIQUE (file_sha256, prompt_version),
    CONSTRAINT chk_ai_extractions_file_size CHECK (file_size_bytes > 0 AND file_size_bytes <= 10485760),
    CONSTRAINT chk_ai_extractions_status CHECK (status IN ('EXTRACTED', 'MANUAL_ENTRY', 'SUBMITTED')),
    CONSTRAINT chk_ai_extractions_confidence CHECK (confidence >= 0 AND confidence <= 1),
    CONSTRAINT chk_ai_extractions_tokens CHECK (input_tokens >= 0 AND output_tokens >= 0),
    CONSTRAINT chk_ai_extractions_cost CHECK (estimated_cost_usd >= 0),
    CONSTRAINT chk_ai_extractions_latency CHECK (latency_ms >= 0)
);

CREATE INDEX IF NOT EXISTS idx_ai_extractions_created
    ON ai_extractions (created_at DESC, id DESC);

-- Partial index targeting the manual-entry fallback queue directly
CREATE INDEX IF NOT EXISTS idx_ai_extractions_manual_entry
    ON ai_extractions (created_at DESC, id DESC)
    WHERE status = 'MANUAL_ENTRY';

INSERT INTO schema_migrations (version)
VALUES ('003_ai_extractions')
ON CONFLICT (version) DO NOTHING;
