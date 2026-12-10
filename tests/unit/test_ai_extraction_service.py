"""Unit tests for AI extraction security, FinOps costing, fallback, and Gemini adapter."""

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.exceptions import DomainError
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.ai_extraction.providers import (
    GeminiVisionInvoiceExtractor,
    OpenAICompatibleInvoiceExtractor,
    ProviderRawResult,
    estimate_cost_usd,
)
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService

ACTOR = ActorContext(actor_id="u-maker-01", role=ActorRole.MAKER)
KEY_A = SecretStr("a" * 32)
KEY_B = SecretStr("b" * 32)


class _CrashingProvider:
    provider_name = "broken"
    model_name = "broken-v1"

    def extract(
        self,
        *,
        file_bytes: bytes,
        content_type: str,
        filename: str,
        prompt_version: str,
    ) -> ProviderRawResult:
        raise RuntimeError("Simulated upstream SDK panic")


def test_estimate_cost_usd_uses_exact_decimal_math() -> None:
    # gemini-2.5-flash: $0.30 / 1M input, $2.50 / 1M output
    # 10,000 input ($0.003) + 1,000 output ($0.0025) = $0.005500
    cost = estimate_cost_usd("gemini-2.5-flash", input_tokens=10_000, output_tokens=1_000)
    assert cost == Decimal("0.005500")
    assert estimate_cost_usd("local-rule-v1", input_tokens=5000, output_tokens=500) == Decimal(
        "0.000000"
    )


def test_settings_require_gemini_api_key_when_provider_is_gemini() -> None:
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        Settings(
            _env_file=None,
            n8n_api_key=KEY_A,
            portal_api_key=KEY_B,
            ai_provider="gemini",
            gemini_api_key=None,
        )


@pytest.mark.parametrize(
    ("file_bytes", "content_type", "expected_code", "expected_status"),
    [
        (b"", "text/plain", "EMPTY_FILE", 422),
        (b"x" * 2049, "text/plain", "FILE_TOO_LARGE", 413),
        (b"hello", "application/zip", "UNSUPPORTED_MEDIA_TYPE", 415),
        (b"not a real pdf", "application/pdf", "INVALID_FILE_SIGNATURE", 422),
        (b"not a real png", "image/png", "INVALID_FILE_SIGNATURE", 422),
        (b"not a real jpg", "image/jpeg", "INVALID_FILE_SIGNATURE", 422),
        (b"abc\x00def", "text/plain", "INVALID_FILE_SIGNATURE", 422),
    ],
)
def test_upload_validation_blocks_bad_size_mime_and_spoofed_signatures(
    file_bytes: bytes,
    content_type: str,
    expected_code: str,
    expected_status: int,
) -> None:
    service = AIExtractionService(max_file_bytes=2048)
    with pytest.raises(DomainError) as exc_info:
        service.extract_invoice(
            file_bytes=file_bytes,
            filename="../../evil.pdf",
            content_type=content_type,
            actor=ACTOR,
        )
    assert exc_info.value.code == expected_code
    assert exc_info.value.http_status == expected_status


def test_unexpected_provider_crash_degrades_gracefully_to_manual_entry() -> None:
    service = AIExtractionService(provider=_CrashingProvider())
    record, math_preview, _ = service.extract_invoice(
        file_bytes=b"invoice content",
        filename="../nested/path/inv.txt",
        content_type="text/plain",
        actor=ACTOR,
    )
    assert record.status == "MANUAL_ENTRY"
    assert record.filename == "inv.txt"  # sanitized basename
    assert math_preview is None
    assert any("RuntimeError" in err for err in record.validation_errors)


def test_low_confidence_extraction_routes_to_manual_entry() -> None:
    content = (
        b"INVOICE_NO: INV-LOWCONF-1\n"
        b"VENDOR_TAX_CODE: 0301234567\n"
        b"CURRENCY: VND\n"
        b"SUBTOTAL: 1000000\n"
        b"VAT: 80000\n"
        b"TOTAL: 1080000\n"
        b"CONFIDENCE: 0.620\n"
        b"ITEM: Bolt | 10 | 100000\n"
    )
    service = AIExtractionService(min_confidence=Decimal("0.75"))
    record, _, _ = service.extract_invoice(
        file_bytes=content,
        filename="low_conf.txt",
        content_type="text/plain",
        actor=ACTOR,
    )
    assert record.status == "MANUAL_ENTRY"
    assert record.confidence == Decimal("0.620")
    assert any("below minimum threshold" in err for err in record.validation_errors)


def test_gemini_vision_extractor_parses_structured_json_and_tracks_finops() -> None:
    captured_headers: dict[str, str] = {}
    captured_url: str = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_url
        captured_url = str(request.url)
        captured_headers.update(dict(request.headers))
        payload: dict[str, Any] = {
            "invoice_no": "INV-GEM-001",
            "vendor_tax_code": "0301234567",
            "po_number": "PO-PEB-2026-001",
            "currency": "USD",
            "exchange_rate": "25450",
            "discount_amount": "0.00",
            "vat_rate": "0.08",
            "declared_subtotal": "1000.00",
            "declared_vat": "80.00",
            "declared_total": "1080.00",
            "confidence": "0.94",
            "warnings": [],
            "line_items": [{"description": "Steel Beam", "quantity": "2", "unit_price": "500.00"}],
        }
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
                "usageMetadata": {"promptTokenCount": 2000, "candidatesTokenCount": 400},
            },
        )

    extractor = GeminiVisionInvoiceExtractor(
        api_key="secret-gemini-key-test",
        model_name="gemini-2.5-flash",
        transport=httpx.MockTransport(handler),
    )
    service = AIExtractionService(provider=extractor)
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    record, math_preview, _ = service.extract_invoice(
        file_bytes=png_bytes,
        filename="scan.png",
        content_type="image/png",
        actor=ACTOR,
    )

    # API key sent in header, never leaked in URL query params
    assert captured_headers.get("x-goog-api-key") == "secret-gemini-key-test"
    assert "secret-gemini-key-test" not in captured_url
    assert record.status == "EXTRACTED"
    assert record.provider == "gemini"
    assert record.input_tokens == 2000
    assert record.output_tokens == 400
    assert record.estimated_cost_usd == Decimal("0.001600")
    assert math_preview is not None
    assert math_preview.is_valid_math is True


def test_gemini_vision_extractor_timeout_falls_back_to_manual_entry() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Upstream Gemini timed out")

    extractor = GeminiVisionInvoiceExtractor(
        api_key="secret-gemini-key-test",
        timeout_seconds=1.5,
        transport=httpx.MockTransport(timeout_handler),
    )
    service = AIExtractionService(provider=extractor)
    record, math_preview, _ = service.extract_invoice(
        file_bytes=b"%PDF-1.4\n%%EOF\n",
        filename="slow.pdf",
        content_type="application/pdf",
        actor=ACTOR,
    )
    assert record.status == "MANUAL_ENTRY"
    assert math_preview is None
    assert any("timed out" in err for err in record.validation_errors)


def test_settings_require_base_url_and_api_key_for_openai_compatible() -> None:
    with pytest.raises(ValidationError, match="AI_BASE_URL"):
        Settings(
            _env_file=None,
            n8n_api_key=KEY_A,
            portal_api_key=KEY_B,
            ai_provider="openai_compatible",
            ai_base_url=None,
            ai_api_key=None,
        )


def test_openai_compatible_extractor_parses_json_and_sends_bearer_auth() -> None:
    captured_auth: str | None = None
    captured_url: str = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_auth, captured_url
        captured_auth = request.headers.get("authorization")
        captured_url = str(request.url)
        payload: dict[str, Any] = {
            "invoice_no": "INV-9R-001",
            "vendor_tax_code": "0301234567",
            "po_number": "PO-PEB-2026-001",
            "currency": "USD",
            "exchange_rate": "25450",
            "discount_amount": "0.00",
            "vat_rate": "0.08",
            "declared_subtotal": "1000.00",
            "declared_vat": "80.00",
            "declared_total": "1080.00",
            "confidence": "0.97",
            "warnings": [],
            "line_items": [{"description": "Steel Plate", "quantity": "2", "unit_price": "500.00"}],
        }
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "choices": [{"message": {"role": "assistant", "content": json.dumps(payload)}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 200},
            },
        )

    extractor = OpenAICompatibleInvoiceExtractor(
        base_url="http://127.0.0.1:20128/v1",
        api_key="test-9router-secret",
        model_name="ag/claude-sonnet-5-5-low",
        transport=httpx.MockTransport(handler),
    )
    service = AIExtractionService(provider=extractor)
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    record, math_preview, _ = service.extract_invoice(
        file_bytes=png_bytes,
        filename="scan.png",
        content_type="image/png",
        actor=ACTOR,
    )

    assert captured_url == "http://127.0.0.1:20128/v1/chat/completions"
    assert captured_auth == "Bearer test-9router-secret"
    assert record.status == "EXTRACTED"
    assert record.provider == "openai_compatible"
    assert record.input_tokens == 1000
    assert record.output_tokens == 200
    assert record.estimated_cost_usd == Decimal("0.006000")
    assert math_preview is not None
    assert math_preview.suggested_status.value == "AUTO_VALIDATED"


def test_openai_compatible_extractor_rate_limit_503_falls_back_to_manual_entry() -> None:
    def rate_limit_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "429 rate_limit_error"}})

    extractor = OpenAICompatibleInvoiceExtractor(
        base_url="http://127.0.0.1:20128/v1",
        api_key="test-9router-secret",
        model_name="Claude",
        transport=httpx.MockTransport(rate_limit_handler),
    )
    service = AIExtractionService(provider=extractor)
    record, math_preview, _ = service.extract_invoice(
        file_bytes=b"INVOICE_NO: INV-1\nVENDOR_TAX_CODE: 0301234567\n",
        filename="inv.txt",
        content_type="text/plain",
        actor=ACTOR,
    )
    assert record.status == "MANUAL_ENTRY"
    assert math_preview is None
    assert any("HTTPStatusError" in err for err in record.validation_errors)
