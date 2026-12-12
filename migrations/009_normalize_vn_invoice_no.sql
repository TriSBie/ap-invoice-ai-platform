-- Preserve the pre-migration number so retries still match existing request hashes.
ALTER TABLE invoices ADD COLUMN IF NOT EXISTS legacy_invoice_no VARCHAR(64);

-- The existing unique index aborts this migration if two historical rows collapse to
-- the same identity. Resolve any such duplicates with Finance before rerunning.
UPDATE invoices
SET legacy_invoice_no = invoice_no,
    invoice_no = COALESCE(NULLIF(ltrim(invoice_no, '0'), ''), '0')
WHERE invoice_template_code IS NOT NULL
  AND invoice_series IS NOT NULL
  AND invoice_no ~ '^0[0-9]+$';

ALTER TABLE invoices DROP CONSTRAINT IF EXISTS chk_invoices_canonical_vn_invoice_no;
ALTER TABLE invoices ADD CONSTRAINT chk_invoices_canonical_vn_invoice_no
    CHECK (invoice_template_code IS NULL OR invoice_series IS NULL OR invoice_no !~ '^0[0-9]+$');
