import type { components } from "@/shared/api/schema.gen";
import type { Session } from "@/shared/session";

type Schemas = components["schemas"];

export const checkerSession: Session = {
  actorId: "u-checker-01",
  role: "CHECKER",
  displayName: "Trần Bình",
};

export const makerSession: Session = {
  actorId: "u-maker-01",
  role: "MAKER",
  displayName: "Nguyễn An",
};

export function buildInvoice(
  overrides: Partial<Schemas["InvoiceDTO"]> = {},
): Schemas["InvoiceDTO"] {
  return {
    id: 42,
    invoice_no: "INV-2026-0042",
    vendor_tax_code: "0301234567",
    invoice_template_code: "1",
    invoice_series: "C26TAA",
    po_number: "PO-PEB-001",
    currency: "USD",
    exchange_rate: "25400.000000",
    discount_amount: "0.00",
    vat_rate: "0.0800",
    declared_subtotal: "1000.00",
    declared_vat: "80.00",
    declared_total: "1080.00",
    computed_subtotal: "1000.00",
    computed_vat: "80.00",
    computed_total: "1080.00",
    base_total_vnd: "27432000",
    line_items: [{ description: "Steel beam H300", quantity: "10", unit_price: "100.00" }],
    discrepancies: [],
    match_status: "MATCHED",
    status: "NEEDS_FINANCE_REVIEW",
    version: 3,
    idempotency_key: "idem-0042",
    created_by: makerSession.actorId,
    approved_by: null,
    approved_at: null,
    rejection_reason: null,
    created_at: "2026-12-10T08:00:00Z",
    updated_at: "2026-12-10T08:00:00Z",
    ...overrides,
  };
}

export function errorEnvelope(code: string, message: string, requestId = "req-test-1") {
  return { error: { code, message }, request_id: requestId };
}
