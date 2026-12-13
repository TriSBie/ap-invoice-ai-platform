from decimal import Decimal
from io import BytesIO
from typing import Any

import httpx
import pytesseract  # type: ignore[import-untyped]
import pytest
from PIL import Image
from pydantic import ValidationError

from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.ai_extraction import providers
from finance_ai_lab.modules.ai_extraction.providers import (
    GeminiVisionInvoiceExtractor,
    OcrGeminiInvoiceExtractor,
    OpenAICompatibleInvoiceExtractor,
    ProviderRawResult,
)
from finance_ai_lab.modules.ai_extraction.schemas import ExtractionStatus
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService

KEY_A = "a" * 32
KEY_B = "b" * 32
ACTOR = ActorContext(actor_id="maker.an", role=ActorRole.MAKER)


class _FakeInnerProvider:
    model_name = "fake-text-model"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def extract(
        self,
        *,
        file_bytes: bytes,
        content_type: str,
        filename: str,
        prompt_version: str,
    ) -> ProviderRawResult:
        self.calls.append(
            {
                "file_bytes": file_bytes,
                "content_type": content_type,
                "filename": filename,
                "prompt_version": prompt_version,
            }
        )
        return ProviderRawResult(
            provider="gemini",
            model_name=self.model_name,
            raw_json={"invoice_no": "101"},
            raw_text="{}",
            input_tokens=10,
            output_tokens=5,
            estimated_cost_usd=None,
            latency_ms=3,
        )


def _png_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def test_image_ocr_delegates_text_to_inner_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_image_to_string(image: object, lang: str = "") -> str:
        seen["image_type"] = type(image).__name__
        seen["lang"] = lang
        return "INVOICE_NO: 101\nTOTAL: 100"

    monkeypatch.setattr(pytesseract, "image_to_string", fake_image_to_string)
    inner = _FakeInnerProvider()
    provider = OcrGeminiInvoiceExtractor(inner)

    result = provider.extract(
        file_bytes=_png_bytes(),
        content_type="image/png",
        filename="scan.png",
        prompt_version="v1",
    )

    assert seen["lang"] == "vie+eng"
    assert result.provider == "ocr_gemini"
    assert result.raw_json == {"invoice_no": "101"}
    assert result.model_name == "fake-text-model"
    assert inner.calls[0]["content_type"] == "text/plain"
    assert inner.calls[0]["filename"] == "ocr.txt"
    assert b"INVOICE_NO: 101" in inner.calls[0]["file_bytes"]


def test_pdf_ocr_renders_pages_then_delegates(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_pdf_text(file_bytes: bytes, *, dpi: int, lang: str) -> str:
        seen["dpi"] = dpi
        seen["lang"] = lang
        return "PDF OCR TEXT"

    monkeypatch.setattr(providers, "_ocr_pdf_text", fake_pdf_text)
    inner = _FakeInnerProvider()
    provider = OcrGeminiInvoiceExtractor(inner, dpi=200)

    result = provider.extract(
        file_bytes=b"%PDF-dummy",
        content_type="application/pdf",
        filename="invoice.pdf",
        prompt_version="v1",
    )

    assert seen == {"dpi": 200, "lang": "vie+eng"}
    assert result.provider == "ocr_gemini"
    assert b"PDF OCR TEXT" in inner.calls[0]["file_bytes"]


def test_ocr_failure_returns_error_result_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(image: object, lang: str = "") -> str:
        raise RuntimeError("tesseract binary missing")

    monkeypatch.setattr(pytesseract, "image_to_string", boom)
    inner = _FakeInnerProvider()
    provider = OcrGeminiInvoiceExtractor(inner)

    result = provider.extract(
        file_bytes=_png_bytes(),
        content_type="image/png",
        filename="scan.png",
        prompt_version="v1",
    )

    assert result.raw_json is None
    assert result.error is not None and result.error.startswith("OCR extraction failed")
    assert inner.calls == []


def test_ocr_failure_through_service_falls_back_to_manual_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(image: object, lang: str = "") -> str:
        raise RuntimeError("tesseract binary missing")

    monkeypatch.setattr(pytesseract, "image_to_string", boom)
    service = AIExtractionService(provider=OcrGeminiInvoiceExtractor(_FakeInnerProvider()))

    record, _math, _dedup = service.extract_invoice(
        file_bytes=_png_bytes(),
        filename="scan.png",
        content_type="image/png",
        actor=ACTOR,
    )

    assert record.status == ExtractionStatus.MANUAL_ENTRY
    assert any("OCR extraction failed" in e for e in record.validation_errors)


def test_settings_ocr_gemini_requires_gemini_key() -> None:
    with pytest.raises(ValidationError, match="GEMINI_API_KEY"):
        Settings(
            _env_file=None,
            n8n_api_key=KEY_A,
            portal_api_key=KEY_B,
            ai_provider="ocr_gemini",
        )


def test_settings_ocr_gemini_with_key_defaults_dpi_300() -> None:
    settings = Settings(
        _env_file=None,
        n8n_api_key=KEY_A,
        portal_api_key=KEY_B,
        ai_provider="ocr_gemini",
        gemini_api_key="test-gemini-key",
    )
    assert settings.ocr_dpi == 300


def _status_transport(status_code: int) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json={"error": {"message": "upstream boom"}})

    return httpx.MockTransport(handler)


def _gemini_result(
    transport: httpx.BaseTransport, *, timeout_seconds: float = 20.0
) -> ProviderRawResult:
    extractor = GeminiVisionInvoiceExtractor(
        api_key="test-gemini-key", timeout_seconds=timeout_seconds, transport=transport
    )
    return extractor.extract(
        file_bytes=b"%PDF-1.4\n%%EOF\n",
        content_type="application/pdf",
        filename="inv.pdf",
        prompt_version="v1",
    )


def _gateway_result(transport: httpx.BaseTransport) -> ProviderRawResult:
    extractor = OpenAICompatibleInvoiceExtractor(
        base_url="http://gateway.test/v1",
        api_key="test-gateway-key",
        model_name="test-model",
        timeout_seconds=1.5,
        transport=transport,
    )
    return extractor.extract(
        file_bytes=b"INVOICE_NO: INV-1\nVENDOR_TAX_CODE: 0301234567\n",
        content_type="text/plain",
        filename="inv.txt",
        prompt_version="v1",
    )


def _assert_error_result_preserved(result: ProviderRawResult) -> None:
    assert result.raw_json is None
    assert result.raw_text is None
    assert result.input_tokens == 0
    assert result.output_tokens == 0
    assert result.estimated_cost_usd == Decimal("0.000000")
    assert result.latency_ms >= 1


def test_gemini_http_429_status_code_retained() -> None:
    result = _gemini_result(_status_transport(429))

    assert result.status_code == 429
    assert result.error_status_code == 429
    assert result.error == "Gemini API failure: HTTPStatusError"
    _assert_error_result_preserved(result)


def test_openai_gateway_http_503_status_code_retained() -> None:
    result = _gateway_result(_status_transport(503))

    assert result.status_code == 503
    assert result.error_status_code == 503
    assert result.error == "OpenAI-compatible gateway failure: HTTPStatusError"
    _assert_error_result_preserved(result)


def test_gemini_timeout_has_no_status_code_and_keeps_timeout_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Upstream Gemini timed out")

    result = _gemini_result(httpx.MockTransport(handler), timeout_seconds=1.5)

    assert result.status_code is None
    assert result.error_status_code is None
    assert result.error == "Gemini request timed out after 1.5s"
    _assert_error_result_preserved(result)


def test_openai_gateway_connection_error_has_no_status_code() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    result = _gateway_result(httpx.MockTransport(handler))

    assert result.status_code is None
    assert result.error_status_code is None
    assert result.error == "OpenAI-compatible gateway failure: ConnectError"
    _assert_error_result_preserved(result)
