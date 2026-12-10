"""Generates 4 realistic B2B AP sample PDF invoices in evals/sample_pdfs/.

Each PDF is a valid, standards-compliant PDF 1.4 document (A4 portrait, Helvetica +
Courier Type1 fonts, bordered line-item table, summary block) that opens cleanly in
Chrome/Edge/Acrobat and works with BOTH:
  - AI_PROVIDER=gemini (Vision LLM reading the rendered PDF page)
  - AI_PROVIDER=local  (embedded structured metadata stream for offline demos & CI)
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class SampleLineItem:
    description: str
    quantity: str
    unit_price: str
    line_total: str


@dataclass(frozen=True, slots=True)
class SampleInvoiceSpec:
    filename: str
    title_badge: str
    vendor_name: str
    vendor_address: str
    vendor_tax_code: str
    invoice_no: str
    invoice_date: str
    po_number: str | None
    currency: str
    exchange_rate: str | None
    discount_amount: str
    vat_rate: str
    declared_subtotal: str
    declared_vat: str
    declared_total: str
    line_items: tuple[SampleLineItem, ...]
    note: str
    confidence: str | None = None


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _draw_text(
    ops: list[str],
    x: float,
    y: float,
    text: str,
    *,
    font: str = "F1",
    size: int = 10,
    gray: float = 0.10,
) -> None:
    ops.append(f"{gray:.2f} g")
    ops.append(f"BT /{font} {size} Tf 1 0 0 1 {x:.1f} {y:.1f} Tm ({_pdf_escape(text)}) Tj ET")


def _draw_rect(
    ops: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fill_gray: float | None = None,
    stroke_gray: float | None = None,
    line_width: float = 0.7,
) -> None:
    ops.append("q")
    if fill_gray is not None:
        ops.append(f"{fill_gray:.2f} g")
    if stroke_gray is not None:
        ops.append(f"{stroke_gray:.2f} G {line_width:.2f} w")
    mode = (
        "B"
        if (fill_gray is not None and stroke_gray is not None)
        else ("f" if fill_gray is not None else "S")
    )
    ops.append(f"{x:.1f} {y:.1f} {w:.1f} {h:.1f} re {mode}")
    ops.append("Q")


def _draw_line(
    ops: list[str],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    gray: float = 0.78,
    width: float = 0.6,
) -> None:
    ops.append(f"q {gray:.2f} G {width:.2f} w {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S Q")


def _build_page_stream(spec: SampleInvoiceSpec) -> bytes:
    ops: list[str] = []

    # Top dark-slate header band (A4: 595 x 842 pt)
    _draw_rect(ops, 0, 760, 595, 82, fill_gray=0.11)
    _draw_text(ops, 42, 804, "COMMERCIAL VAT INVOICE", font="F2", size=18, gray=0.98)
    _draw_text(ops, 42, 782, spec.vendor_name, font="F1", size=10, gray=0.82)
    _draw_text(ops, 42, 768, spec.vendor_address, font="F1", size=8, gray=0.70)
    _draw_text(ops, 385, 804, spec.title_badge, font="F3", size=9, gray=0.88)
    _draw_text(ops, 385, 786, f"NO: {spec.invoice_no}", font="F3", size=10, gray=0.98)
    _draw_text(ops, 385, 770, f"DATE: {spec.invoice_date}", font="F3", size=9, gray=0.82)

    # Bill To & Invoice Metadata cards
    _draw_rect(ops, 42, 650, 250, 92, fill_gray=0.97, stroke_gray=0.82)
    _draw_text(ops, 54, 725, "BILL TO (BUYER)", font="F2", size=8, gray=0.45)
    _draw_text(ops, 54, 709, "PEBSTEEL BUILDINGS CO., LTD.", font="F2", size=10, gray=0.10)
    _draw_text(ops, 54, 694, "Tax Code: 0301428910", font="F1", size=9, gray=0.25)
    _draw_text(ops, 54, 680, "Dong Xuyen Industrial Park, Vung Tau", font="F1", size=9, gray=0.25)
    _draw_text(ops, 54, 664, "Dept: Accounts Payable / Procurement", font="F1", size=9, gray=0.35)

    _draw_rect(ops, 304, 650, 249, 92, fill_gray=0.97, stroke_gray=0.82)
    _draw_text(ops, 316, 725, "PAYMENT & TAX METADATA", font="F2", size=8, gray=0.45)
    _draw_text(ops, 316, 709, f"Vendor MST : {spec.vendor_tax_code}", font="F3", size=9, gray=0.12)
    _draw_text(
        ops,
        316,
        694,
        f"PO Number  : {spec.po_number or 'N/A (Non-PO)'}",
        font="F3",
        size=9,
        gray=0.12,
    )
    rate_label = spec.exchange_rate if spec.exchange_rate else "1 (Base VND)"
    _draw_text(
        ops,
        316,
        679,
        f"Currency   : {spec.currency} (FX: {rate_label})",
        font="F3",
        size=9,
        gray=0.12,
    )
    _draw_text(ops, 316, 664, f"VAT Rate   : {spec.vat_rate}", font="F3", size=9, gray=0.12)

    # Line items table header
    table_top = 626
    _draw_rect(ops, 42, table_top - 24, 511, 24, fill_gray=0.92, stroke_gray=0.78)
    _draw_text(ops, 52, table_top - 15, "#", font="F2", size=9, gray=0.20)
    _draw_text(ops, 74, table_top - 15, "DESCRIPTION", font="F2", size=9, gray=0.20)
    _draw_text(ops, 330, table_top - 15, "QTY", font="F2", size=9, gray=0.20)
    _draw_text(ops, 392, table_top - 15, "UNIT PRICE", font="F2", size=9, gray=0.20)
    _draw_text(ops, 476, table_top - 15, "AMOUNT", font="F2", size=9, gray=0.20)

    y = table_top - 42
    for idx, item in enumerate(spec.line_items, start=1):
        _draw_text(ops, 52, y, str(idx), font="F3", size=9, gray=0.35)
        _draw_text(ops, 74, y, item.description[:44], font="F1", size=9, gray=0.10)
        _draw_text(ops, 330, y, item.quantity, font="F3", size=9, gray=0.15)
        _draw_text(ops, 392, y, item.unit_price, font="F3", size=9, gray=0.15)
        _draw_text(ops, 476, y, item.line_total, font="F3", size=9, gray=0.10)
        _draw_line(ops, 42, y - 9, 553, y - 9, gray=0.86, width=0.5)
        y -= 26

    # Totals summary box
    box_top = y - 14
    _draw_rect(ops, 320, box_top - 102, 233, 102, fill_gray=0.97, stroke_gray=0.80)
    _draw_text(ops, 332, box_top - 20, "Subtotal:", font="F1", size=9, gray=0.30)
    _draw_text(
        ops,
        446,
        box_top - 20,
        f"{spec.declared_subtotal} {spec.currency}",
        font="F3",
        size=9,
        gray=0.10,
    )
    _draw_text(ops, 332, box_top - 38, "Discount:", font="F1", size=9, gray=0.30)
    _draw_text(
        ops,
        446,
        box_top - 38,
        f"{spec.discount_amount} {spec.currency}",
        font="F3",
        size=9,
        gray=0.10,
    )
    _draw_text(ops, 332, box_top - 56, f"VAT ({spec.vat_rate}):", font="F1", size=9, gray=0.30)
    _draw_text(
        ops, 446, box_top - 56, f"{spec.declared_vat} {spec.currency}", font="F3", size=9, gray=0.10
    )
    _draw_line(ops, 332, box_top - 68, 540, box_top - 68, gray=0.72, width=0.8)
    _draw_text(ops, 332, box_top - 86, "GRAND TOTAL:", font="F2", size=10, gray=0.08)
    _draw_text(
        ops,
        434,
        box_top - 86,
        f"{spec.declared_total} {spec.currency}",
        font="F3",
        size=10,
        gray=0.08,
    )

    # Note & Footer
    _draw_rect(ops, 42, box_top - 102, 266, 102, fill_gray=0.99, stroke_gray=0.86)
    _draw_text(ops, 54, box_top - 20, "TEST SCENARIO / REMARKS", font="F2", size=8, gray=0.45)
    _draw_text(ops, 54, box_top - 38, spec.note[:46], font="F1", size=9, gray=0.20)
    if len(spec.note) > 46:
        _draw_text(ops, 54, box_top - 54, spec.note[46:92], font="F1", size=9, gray=0.20)
    _draw_text(
        ops,
        54,
        box_top - 82,
        "Finance AP Automation Lab - Sample PDF Fixture",
        font="F1",
        size=8,
        gray=0.48,
    )

    _draw_line(ops, 42, 74, 553, 74, gray=0.82, width=0.6)
    _draw_text(
        ops,
        42,
        56,
        "Generated by finance-ai-lab/scripts/generate_sample_pdfs.py | AP, AI/OCR & n8n demo",
        font="F1",
        size=8,
        gray=0.50,
    )

    return ("\n".join(ops) + "\n").encode("latin-1")


def _build_metadata_stream(spec: SampleInvoiceSpec) -> bytes:
    lines = [
        f"INVOICE_NO: {spec.invoice_no}",
        f"VENDOR_TAX_CODE: {spec.vendor_tax_code}",
        f"PO_NUMBER: {spec.po_number or 'N/A'}",
        f"CURRENCY: {spec.currency}",
    ]
    if spec.exchange_rate is not None:
        lines.append(f"EXCHANGE_RATE: {spec.exchange_rate}")
    lines.extend(
        [
            f"DISCOUNT_AMOUNT: {spec.discount_amount}",
            f"VAT_RATE: {spec.vat_rate}",
            f"SUBTOTAL: {spec.declared_subtotal}",
            f"VAT: {spec.declared_vat}",
            f"TOTAL: {spec.declared_total}",
        ]
    )
    if spec.confidence is not None:
        lines.append(f"CONFIDENCE: {spec.confidence}")
    for item in spec.line_items:
        lines.append(f"ITEM: {item.description} | {item.quantity} | {item.unit_price}")
    return ("\n".join(lines) + "\n").encode("latin-1")


def build_pdf_bytes(spec: SampleInvoiceSpec) -> bytes:
    page_stream = _build_page_stream(spec)
    meta_stream = _build_metadata_stream(spec)

    meta_hdr = (
        f"8 0 obj\n<< /Type /Metadata /Subtype /Plain /Length {len(meta_stream)} >>\nstream\n"
    ).encode("latin-1")
    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R /Metadata 8 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 5 0 R /F2 6 0 R /F3 7 0 R >> >> "
            b"/Contents 4 0 R >>\nendobj\n"
        ),
        (
            f"4 0 obj\n<< /Length {len(page_stream)} >>\nstream\n".encode("latin-1")
            + page_stream
            + b"endstream\nendobj\n"
        ),
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        b"6 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n",
        b"7 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>\nendobj\n",
        meta_hdr + meta_stream + b"endstream\nendobj\n",
    ]

    header = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    buf = bytearray(header)
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))

    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode("latin-1")
    buf.extend(trailer)
    return bytes(buf)


SAMPLE_SPECS: tuple[SampleInvoiceSpec, ...] = (
    SampleInvoiceSpec(
        filename="01_peb_usd_po_matched.pdf",
        title_badge="CASE 01: 3-WAY MATCH OK",
        vendor_name="POSCO YAMATO VINA STEEL JSC",
        vendor_address="Phu My II Industrial Park, Ba Ria - Vung Tau, Vietnam",
        vendor_tax_code="0301234567",
        invoice_no="INV-PDF-USD-001",
        invoice_date="2026-12-10",
        po_number="PO-PEB-2026-001",
        currency="USD",
        exchange_rate="25450",
        discount_amount="0.00",
        vat_rate="0.08",
        declared_subtotal="1,000.00",
        declared_vat="80.00",
        declared_total="1,080.00",
        line_items=(
            SampleLineItem("Hot-Rolled Steel Plate 10mm (ASTM A36)", "2", "250.00", "500.00"),
            SampleLineItem("High-Tensile Anchor Bolts M24 Grade 8.8", "10", "50.00", "500.00"),
        ),
        note=(
            "Matches PO-PEB-2026-001 & GRN (12 qty / 1000 USD). Expected: AUTO_VALIDATED + MATCHED."
        ),
    ),
    SampleInvoiceSpec(
        filename="02_peb_vnd_grn_mismatch.pdf",
        title_badge="CASE 02: GRN MISMATCH",
        vendor_name="VIETNAM INDUSTRIAL COATINGS CO., LTD",
        vendor_address="VSIP II Industrial Park, Binh Duong, Vietnam",
        vendor_tax_code="0309876543-001",
        invoice_no="INV-PDF-VND-002",
        invoice_date="2026-12-10",
        po_number="PO-PEB-2026-002",
        currency="VND",
        exchange_rate=None,
        discount_amount="0",
        vat_rate="0.08",
        declared_subtotal="50,000,000",
        declared_vat="4,000,000",
        declared_total="54,000,000",
        line_items=(
            SampleLineItem("Epoxy Anti-Corrosion Coating 20L Drum", "100", "500,000", "50,000,000"),
        ),
        note=(
            "Billed 100 drums / 50M VND but GRN only received 60 / 30M. "
            "Expected: NEEDS_FINANCE_REVIEW."
        ),
    ),
    SampleInvoiceSpec(
        filename="03_vendor_vat_error.pdf",
        title_badge="CASE 03: VAT MATH ERROR",
        vendor_name="DAI DUNG STRUCTURAL HARDWARE CORP",
        vendor_address="An Ha Industrial Zone, Binh Chanh, HCMC",
        vendor_tax_code="0305556667",
        invoice_no="INV-PDF-VAT-003",
        invoice_date="2026-12-10",
        po_number=None,
        currency="VND",
        exchange_rate=None,
        discount_amount="0",
        vat_rate="0.08",
        declared_subtotal="10,000,000",
        declared_vat="950,000",
        declared_total="10,950,000",
        line_items=(
            SampleLineItem("Galvanized C-Purlin 200x75x20x2.5mm", "100", "100,000", "10,000,000"),
        ),
        note="Vendor printed VAT 950,000 instead of 8% (800,000). Expected: NEEDS_FINANCE_REVIEW.",
    ),
    SampleInvoiceSpec(
        filename="04_unreadable_manual_entry.pdf",
        title_badge="CASE 04: BLURRY / FALLBACK",
        vendor_name="UNKNOWN VENDOR [LOW-DPI FAX SCAN]",
        vendor_address="[Address smeared / unreadable]",
        vendor_tax_code="???",
        invoice_no="INV-PDF-BLUR-004",
        invoice_date="2026-12-10",
        po_number=None,
        currency="VND",
        exchange_rate=None,
        discount_amount="0",
        vat_rate="0.08",
        declared_subtotal="4,500,000",
        declared_vat="???",
        declared_total="UNREADABLE",
        line_items=(
            SampleLineItem("Welding Electrodes E7018 4.0mm Box", "10", "450,000", "4,500,000"),
        ),
        note="Missing MST and grand total on blurred fax scan. Expected: MANUAL_ENTRY fallback.",
        confidence="0.310",
    ),
)


def main() -> None:
    out_dir = Path(__file__).resolve().parents[1] / "evals" / "sample_pdfs"
    out_dir.mkdir(parents=True, exist_ok=True)
    for spec in SAMPLE_SPECS:
        pdf_path = out_dir / spec.filename
        data = build_pdf_bytes(spec)
        pdf_path.write_bytes(data)
        print(f"[pdf] wrote {pdf_path.name} ({len(data)} bytes)")


if __name__ == "__main__":
    main()
