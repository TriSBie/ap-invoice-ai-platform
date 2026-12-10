-- 005_erp_outbox_reconciliation.sql
-- Add external ERP document reference columns for idempotent posting and reconciliation.

ALTER TABLE erp_outbox
    ADD COLUMN IF NOT EXISTS external_erp_ref VARCHAR(128) NULL;

ALTER TABLE invoices
    ADD COLUMN IF NOT EXISTS erp_document_no VARCHAR(128) NULL;

INSERT INTO schema_migrations (version)
VALUES ('005_erp_outbox_reconciliation')
ON CONFLICT (version) DO NOTHING;
