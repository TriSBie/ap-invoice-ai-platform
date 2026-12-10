"""Verifies the 4 real sample PDF invoices in evals/sample_pdfs/ end-to-end."""

from decimal import Decimal
from pathlib import Path

from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService

SAMPLE_PDF_DIR = Path(__file__).resolve().parents[2] / "evals" / "sample_pdfs"
ACTOR = ActorContext(actor_id="svc-n8n", role=ActorRole.N8N_BOT)


def test_sample_pdfs_are_valid_pdf_1_4_and_extract_expected_outcomes() -> None:
    service = AIExtractionService()

    expected = [
        ("01_peb_usd_po_matched.pdf", "EXTRACTED", "AUTO_VALIDATED", Decimal("1080.00")),
        ("02_peb_vnd_grn_mismatch.pdf", "EXTRACTED", "AUTO_VALIDATED", Decimal("54000000")),
        ("03_vendor_vat_error.pdf", "EXTRACTED", "NEEDS_FINANCE_REVIEW", Decimal("10950000")),
        ("04_unreadable_manual_entry.pdf", "MANUAL_ENTRY", None, None),
    ]

    for filename, exp_status, exp_math, exp_declared_total in expected:
        pdf_path = SAMPLE_PDF_DIR / filename
        assert pdf_path.exists(), f"Missing sample PDF: {pdf_path}"
        raw = pdf_path.read_bytes()
        assert raw.startswith(b"%PDF-1.4")
        assert b"xref\n" in raw
        assert raw.rstrip().endswith(b"%%EOF")

        record, math_preview, _ = service.extract_invoice(
            file_bytes=raw,
            filename=filename,
            content_type="application/pdf",
            actor=ACTOR,
        )
        assert record.status == exp_status, f"{filename}: {record.validation_errors}"
        if exp_math is not None:
            assert math_preview is not None
            assert math_preview.suggested_status.value == exp_math
            assert record.extracted_payload is not None
            assert Decimal(str(record.extracted_payload["declared_total"])) == exp_declared_total
        else:
            assert record.extracted_payload is None
            assert len(record.validation_errors) >= 1
