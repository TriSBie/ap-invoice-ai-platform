"""Regression tests for AI Extraction hardening (partial dedup, status enum, overflow guard)."""

import uuid
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.main import create_app
from finance_ai_lab.modules.ai_extraction.providers import (
    LocalStructuredInvoiceExtractor,
    ProviderRawResult,
)
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService

TEST_DSN = "postgresql://finance_app:finance_dev_password@127.0.0.1:5439/finance_ai_lab"
N8N_KEY = "test-n8n-api-key-minimum-32-characters-long"
PORTAL_KEY = "test-portal-api-key-minimum-32-characters-long"


class _SimulatedTimeoutProvider:
    """Simulates a transient upstream Vision LLM timeout returning an error result."""

    provider_name = "gemini"
    model_name = "gemini-2.5-flash"

    def extract(
        self,
        *,
        file_bytes: bytes,
        content_type: str,
        filename: str,
        prompt_version: str,
    ) -> ProviderRawResult:
        return ProviderRawResult(
            provider=self.provider_name,
            model_name=self.model_name,
            raw_json=None,
            raw_text=None,
            input_tokens=0,
            output_tokens=0,
            estimated_cost_usd=Decimal("0.000000"),
            latency_ms=20000,
            error="Simulated upstream timeout after 20.0s",
        )


class _FixedPayloadProvider:
    """Returns a caller-supplied JSON payload to test domain/overflow firewalls."""

    provider_name = "mock"
    model_name = "mock-v1"

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def extract(
        self,
        *,
        file_bytes: bytes,
        content_type: str,
        filename: str,
        prompt_version: str,
    ) -> ProviderRawResult:
        return ProviderRawResult(
            provider=self.provider_name,
            model_name=self.model_name,
            raw_json=self._payload,
            raw_text="{}",
            input_tokens=100,
            output_tokens=50,
            estimated_cost_usd=Decimal("0.000000"),
            latency_ms=5,
        )


@pytest.fixture
def ai_hardening_client() -> Iterator[tuple[TestClient, FastAPI]]:
    probe = Database(TEST_DSN)
    try:
        probe.open()
        probe.close()
    except Exception as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")

    settings = Settings(
        _env_file=None,
        n8n_api_key=SecretStr(N8N_KEY),
        portal_api_key=SecretStr(PORTAL_KEY),
        database_url=TEST_DSN,
    )
    app = create_app(settings=settings)
    with TestClient(app) as tc:
        try:
            yield tc, app
        finally:
            if hasattr(app.state, "ai_provider_override"):
                app.state.ai_provider_override = None
            db = Database(TEST_DSN)
            db.open()
            with db.transaction() as conn:
                conn.execute("DELETE FROM ai_extractions WHERE filename LIKE 'test_ai_hard_%'")
            db.close()


def _portal_headers(actor_id: str, role: str) -> dict[str, str]:
    return {
        "X-API-Key": PORTAL_KEY,
        "X-Actor-Id": actor_id,
        "X-Actor-Role": role,
    }


def test_transient_provider_failure_does_not_poison_dedup_cache(
    ai_hardening_client: tuple[TestClient, FastAPI],
) -> None:
    client, app = ai_hardening_client
    suffix = uuid.uuid4().hex[:8]
    content = (
        f"INVOICE_NO: INV-HARD-{suffix}\n"
        "VENDOR_TAX_CODE: 0301234567\n"
        "PO_NUMBER: PO-PEB-2026-001\n"
        "CURRENCY: USD\n"
        "EXCHANGE_RATE: 25450\n"
        "VAT_RATE: 0.08\n"
        "SUBTOTAL: 1000.00\n"
        "VAT: 80.00\n"
        "TOTAL: 1080.00\n"
        "ITEM: Steel Plate 10mm | 2 | 250.00\n"
        "ITEM: Anchor Bolts M24 | 10 | 50.00\n"
    ).encode()

    # Attempt 1: transient provider timeout -> 201 MANUAL_ENTRY (audited, not cached)
    app.state.ai_provider_override = _SimulatedTimeoutProvider()
    r1 = client.post(
        "/api/v1/ai-extraction/invoices",
        headers=_portal_headers("u-maker-hard", "MAKER"),
        files={"file": (f"test_ai_hard_{suffix}_attempt1.txt", content, "text/plain")},
    )
    assert r1.status_code == 201, r1.text
    assert r1.headers.get("X-Extraction-Deduplicated") is None
    b1 = r1.json()
    assert b1["status"] == "MANUAL_ENTRY"
    assert b1["deduplicated"] is False
    assert any("timeout" in err.lower() for err in b1["validation_errors"])

    # Attempt 2: provider recovers -> exact same bytes succeed with a NEW row (201 EXTRACTED)
    app.state.ai_provider_override = LocalStructuredInvoiceExtractor()
    r2 = client.post(
        "/api/v1/ai-extraction/invoices",
        headers=_portal_headers("u-maker-hard", "MAKER"),
        files={"file": (f"test_ai_hard_{suffix}_attempt2.txt", content, "text/plain")},
    )
    assert r2.status_code == 201, r2.text
    assert r2.headers.get("X-Extraction-Deduplicated") is None
    b2 = r2.json()
    assert b2["status"] == "EXTRACTED"
    assert b2["deduplicated"] is False
    assert b2["id"] != b1["id"]
    assert b2["file_sha256"] == b1["file_sha256"]

    # Attempt 3: exact same bytes now hit the successful partial dedup cache (200 OK)
    r3 = client.post(
        "/api/v1/ai-extraction/invoices",
        headers=_portal_headers("u-maker-hard", "MAKER"),
        files={"file": (f"test_ai_hard_{suffix}_attempt3.txt", content, "text/plain")},
    )
    assert r3.status_code == 200, r3.text
    assert r3.headers.get("X-Extraction-Deduplicated") == "true"
    b3 = r3.json()
    assert b3["status"] == "EXTRACTED"
    assert b3["deduplicated"] is True
    assert b3["id"] == b2["id"]

    # Verify original MANUAL_ENTRY audit row is still preserved
    audit_res = client.get(
        f"/api/v1/ai-extraction/extractions/{b1['id']}",
        headers=_portal_headers("u-checker-hard", "CHECKER"),
    )
    assert audit_res.status_code == 200, audit_res.text
    assert audit_res.json()["status"] == "MANUAL_ENTRY"


def test_list_extractions_rejects_invalid_status_query_with_422(
    ai_hardening_client: tuple[TestClient, FastAPI],
) -> None:
    client, _ = ai_hardening_client
    res = client.get(
        "/api/v1/ai-extraction/extractions?status=BOGUS",
        headers=_portal_headers("u-maker-hard", "MAKER"),
    )
    assert res.status_code == 422, res.text

    valid_res = client.get(
        "/api/v1/ai-extraction/extractions?status=EXTRACTED",
        headers=_portal_headers("u-maker-hard", "MAKER"),
    )
    assert valid_res.status_code == 200, valid_res.text
    assert isinstance(valid_res.json(), list)


def test_computed_ledger_overflow_falls_back_to_manual_entry() -> None:
    """Overflow on computed_subtotal/computed_vat/computed_total/base_total_vnd -> MANUAL_ENTRY."""
    huge_payload: dict[str, Any] = {
        "invoice_no": "INV-HARD-OVERFLOW",
        "vendor_tax_code": "0301234567",
        "currency": "VND",
        "discount_amount": "0",
        "vat_rate": "0.10",
        "declared_subtotal": "9999999999999999",
        "declared_vat": "999999999999999",
        "declared_total": "9999999999999999",
        "confidence": "0.95",
        "warnings": [],
        "line_items": [
            {
                "description": "Oversized Line Item",
                "quantity": "1000000000",
                "unit_price": "9999999999",
            }
        ],
    }
    service = AIExtractionService(provider=_FixedPayloadProvider(huge_payload))
    actor = ActorContext(actor_id="u-maker-hard", role=ActorRole.MAKER)

    record, math_preview, deduplicated = service.extract_invoice(
        file_bytes=b"overflow-test",
        filename="test_ai_hard_overflow.txt",
        content_type="text/plain",
        actor=actor,
    )
    assert deduplicated is False
    assert record.status == "MANUAL_ENTRY"
    assert record.extracted_payload is None
    assert math_preview is not None
    joined_errors = " | ".join(record.validation_errors)
    assert "computed_subtotal" in joined_errors
    assert "computed_vat" in joined_errors
    assert "computed_total" in joined_errors
    assert "base_total_vnd" in joined_errors
