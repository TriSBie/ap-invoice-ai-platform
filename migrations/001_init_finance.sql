-- 001_init_finance.sql
-- Enterprise Finance AP Schema: PO, GRN (3-Way Matching), Invoices (SoD + 409 + Idempotency),
-- Immutable Approval Audit Logs, and Transactional ERP Outbox.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version VARCHAR(64) PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 1. Purchase Orders (PO)
CREATE TABLE IF NOT EXISTS purchase_orders (
    id BIGSERIAL PRIMARY KEY,
    po_number VARCHAR(64) NOT NULL,
    vendor_tax_code VARCHAR(14) NOT NULL,
    vendor_name VARCHAR(255) NOT NULL,
    cost_center VARCHAR(64) NOT NULL,
    currency VARCHAR(3) NOT NULL,
    ordered_subtotal NUMERIC(18, 2) NOT NULL,
    ordered_qty NUMERIC(18, 3) NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'OPEN',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_po_number UNIQUE (po_number),
    CONSTRAINT chk_po_currency CHECK (currency IN ('VND', 'USD', 'THB')),
    CONSTRAINT chk_po_ordered_subtotal CHECK (ordered_subtotal >= 0),
    CONSTRAINT chk_po_ordered_qty CHECK (ordered_qty > 0),
    CONSTRAINT chk_po_status CHECK (status IN ('OPEN', 'PARTIALLY_BILLED', 'CLOSED', 'CANCELLED'))
);

CREATE INDEX IF NOT EXISTS idx_po_vendor_tax ON purchase_orders (vendor_tax_code);

-- 2. Goods Receipt Notes (GRN) — proves physical goods were received before paying invoice
CREATE TABLE IF NOT EXISTS goods_receipts (
    id BIGSERIAL PRIMARY KEY,
    grn_number VARCHAR(64) NOT NULL,
    po_id BIGINT NOT NULL REFERENCES purchase_orders(id) ON DELETE RESTRICT,
    received_qty NUMERIC(18, 3) NOT NULL,
    received_amount NUMERIC(18, 2) NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_grn_number UNIQUE (grn_number),
    CONSTRAINT chk_grn_qty CHECK (received_qty > 0),
    CONSTRAINT chk_grn_amount CHECK (received_amount >= 0)
);

CREATE INDEX IF NOT EXISTS idx_grn_po_id ON goods_receipts (po_id);

-- 3. AP Invoices / Payment Requests (core transactional ledger)
CREATE TABLE IF NOT EXISTS invoices (
    id BIGSERIAL PRIMARY KEY,
    invoice_no VARCHAR(64) NOT NULL,
    vendor_tax_code VARCHAR(14) NOT NULL,
    po_number VARCHAR(64) NULL REFERENCES purchase_orders(po_number) ON DELETE RESTRICT,
    currency VARCHAR(3) NOT NULL,
    exchange_rate NUMERIC(18, 6) NOT NULL,
    discount_amount NUMERIC(18, 2) NOT NULL DEFAULT 0,
    vat_rate NUMERIC(5, 4) NOT NULL,
    declared_subtotal NUMERIC(18, 2) NOT NULL,
    declared_vat NUMERIC(18, 2) NOT NULL,
    declared_total NUMERIC(18, 2) NOT NULL,
    computed_subtotal NUMERIC(18, 2) NOT NULL,
    computed_vat NUMERIC(18, 2) NOT NULL,
    computed_total NUMERIC(18, 2) NOT NULL,
    base_total_vnd NUMERIC(18, 2) NOT NULL,
    line_items JSONB NOT NULL,
    discrepancies JSONB NOT NULL DEFAULT '[]'::jsonb,
    match_status VARCHAR(32) NOT NULL,
    status VARCHAR(32) NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    idempotency_key VARCHAR(128) NOT NULL,
    request_hash VARCHAR(64) NOT NULL,
    created_by VARCHAR(64) NOT NULL,
    approved_by VARCHAR(64) NULL,
    approved_at TIMESTAMPTZ NULL,
    rejection_reason TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_invoices_vendor_invoice_no UNIQUE (vendor_tax_code, invoice_no),
    CONSTRAINT uq_invoices_idempotency_key UNIQUE (idempotency_key),
    CONSTRAINT chk_invoices_currency CHECK (currency IN ('VND', 'USD', 'THB')),
    CONSTRAINT chk_invoices_exchange_rate CHECK (exchange_rate > 0),
    CONSTRAINT chk_invoices_amounts_non_negative CHECK (
        discount_amount >= 0 AND declared_subtotal >= 0 AND declared_vat >= 0 AND declared_total >= 0
        AND computed_subtotal >= 0 AND computed_vat >= 0 AND computed_total >= 0 AND base_total_vnd >= 0
    ),
    CONSTRAINT chk_invoices_match_status CHECK (match_status IN ('MATCHED', 'MISMATCH', 'NO_PO')),
    CONSTRAINT chk_invoices_status CHECK (
        status IN ('AUTO_VALIDATED', 'NEEDS_FINANCE_REVIEW', 'APPROVED', 'REJECTED', 'POSTED_TO_ERP')
    ),
    CONSTRAINT chk_invoices_version CHECK (version >= 1),
    -- Defense-in-depth Segregation of Duties (SoD) enforced even at DB layer
    CONSTRAINT chk_invoices_sod CHECK (
        approved_by IS NULL OR LOWER(TRIM(approved_by)) <> LOWER(TRIM(created_by))
    )
);

CREATE INDEX IF NOT EXISTS idx_invoices_status_created
    ON invoices (status, created_at DESC, id DESC);

-- Partial index targeting the Finance HITL review queue directly
CREATE INDEX IF NOT EXISTS idx_invoices_needs_review
    ON invoices (created_at DESC, id DESC)
    WHERE status = 'NEEDS_FINANCE_REVIEW';

-- 4. Immutable Approval & State Transition Audit Log (append-only)
CREATE TABLE IF NOT EXISTS approval_logs (
    id BIGSERIAL PRIMARY KEY,
    invoice_id BIGINT NOT NULL REFERENCES invoices(id) ON DELETE RESTRICT,
    action VARCHAR(32) NOT NULL,
    actor_id VARCHAR(64) NOT NULL,
    actor_role VARCHAR(24) NOT NULL,
    from_status VARCHAR(32) NULL,
    to_status VARCHAR(32) NOT NULL,
    request_id VARCHAR(64) NULL,
    note TEXT NULL,
    snapshot_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_approval_action CHECK (action IN ('SUBMITTED', 'APPROVED', 'REJECTED', 'POSTED_TO_ERP'))
);

CREATE INDEX IF NOT EXISTS idx_approval_logs_invoice
    ON approval_logs (invoice_id, id DESC);

-- 5. Transactional ERP Outbox (avoids dual-write between Postgres and ERP/SAP)
CREATE TABLE IF NOT EXISTS erp_outbox (
    id BIGSERIAL PRIMARY KEY,
    aggregate_type VARCHAR(32) NOT NULL DEFAULT 'INVOICE',
    aggregate_id BIGINT NOT NULL REFERENCES invoices(id) ON DELETE RESTRICT,
    event_type VARCHAR(64) NOT NULL,
    idempotency_key VARCHAR(128) NOT NULL,
    payload JSONB NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NULL,
    next_retry_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at TIMESTAMPTZ NULL,
    CONSTRAINT uq_erp_outbox_idempotency UNIQUE (idempotency_key),
    CONSTRAINT chk_erp_outbox_status CHECK (status IN ('PENDING', 'PROCESSING', 'SENT', 'FAILED'))
);

-- Partial index designed for worker polling with SELECT ... FOR UPDATE SKIP LOCKED
CREATE INDEX IF NOT EXISTS idx_erp_outbox_pending
    ON erp_outbox (next_retry_at ASC, id ASC)
    WHERE status IN ('PENDING', 'FAILED');
