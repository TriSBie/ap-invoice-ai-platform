-- 007_vn_invoice_identity.sql
-- Vietnamese e-invoice identity (Nghi dinh 123/2020, Thong tu 78/2021):
-- seller tax code + mau so (template code, e.g. '1') + ky hieu (series, e.g. 'C26TAA')
-- + so hoa don. Invoice numbers restart per series, so the old
-- UNIQUE (vendor_tax_code, invoice_no) rejected genuine invoices such as C25TAA #123 and
-- C26TAA #123 from the same seller. Both columns stay nullable: foreign/legacy invoices
-- without VN identity collapse to '' in the index and still dedupe on
-- (vendor_tax_code, invoice_no).

ALTER TABLE invoices
    ADD COLUMN IF NOT EXISTS invoice_template_code VARCHAR(1) NULL,
    ADD COLUMN IF NOT EXISTS invoice_series VARCHAR(6) NULL;

ALTER TABLE invoices
    DROP CONSTRAINT IF EXISTS chk_invoices_template_code;
ALTER TABLE invoices
    ADD CONSTRAINT chk_invoices_template_code
    CHECK (invoice_template_code IS NULL OR invoice_template_code ~ '^[1-9]$');

ALTER TABLE invoices
    DROP CONSTRAINT IF EXISTS chk_invoices_series;
ALTER TABLE invoices
    ADD CONSTRAINT chk_invoices_series
    CHECK (invoice_series IS NULL OR invoice_series ~ '^[CK][0-9]{2}[A-Z]{3}$');

ALTER TABLE invoices
    DROP CONSTRAINT IF EXISTS uq_invoices_vendor_invoice_no;

CREATE UNIQUE INDEX IF NOT EXISTS uq_invoices_vendor_template_series_no
    ON invoices (
        vendor_tax_code,
        COALESCE(invoice_template_code, ''),
        COALESCE(invoice_series, ''),
        invoice_no
    );

INSERT INTO schema_migrations (version)
VALUES ('007_vn_invoice_identity')
ON CONFLICT (version) DO NOTHING;
