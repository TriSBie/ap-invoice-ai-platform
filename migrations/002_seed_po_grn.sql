-- 002_seed_po_grn.sql
-- Idempotent sample PO & GRN records for testing 3-Way Matching (PEB steel manufacturing domain).

INSERT INTO purchase_orders (
    po_number, vendor_tax_code, vendor_name, cost_center, currency, ordered_subtotal, ordered_qty, status
) VALUES
    -- Case 1: Fully received USD steel order (ready for clean 3-way match)
    ('PO-PEB-2026-001', '0301234567', 'Hoa Phat Structural Steel JSC', 'PLANT-VT-01', 'USD', 1000.00, 12.000, 'OPEN'),
    -- Case 2: VND anchor bolts order, partially received (GRN < PO -> triggers mismatch if billed full)
    ('PO-PEB-2026-002', '0309876543-001', 'Saigon Fasteners & Bolts Co.', 'PLANT-VT-02', 'VND', 50000000.00, 100.000, 'OPEN'),
    -- Case 3: Cancelled PO (billing against this must be flagged)
    ('PO-PEB-2026-003', '0105556667', 'Mekong Coatings Ltd.', 'ENG-COATING', 'VND', 20000000.00, 50.000, 'CANCELLED')
ON CONFLICT (po_number) DO NOTHING;

INSERT INTO goods_receipts (grn_number, po_id, received_qty, received_amount)
SELECT 'GRN-2026-001', id, 12.000, 1000.00
FROM purchase_orders WHERE po_number = 'PO-PEB-2026-001'
ON CONFLICT (grn_number) DO NOTHING;

INSERT INTO goods_receipts (grn_number, po_id, received_qty, received_amount)
SELECT 'GRN-2026-002A', id, 60.000, 30000000.00
FROM purchase_orders WHERE po_number = 'PO-PEB-2026-002'
ON CONFLICT (grn_number) DO NOTHING;
