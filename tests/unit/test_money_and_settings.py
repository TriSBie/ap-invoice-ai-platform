"""Regression tests (Day 1 review, 2026-12-10): money rounding, tax code, settings."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.money import Currency
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.finance_ap.schemas import (
    MAX_LINE_ITEMS,
    InvoiceLineItemDTO,
    InvoiceValidateRequest,
)
from finance_ai_lab.modules.finance_ap.service import FinanceAPService

ACTOR = ActorContext(actor_id="u-maker-01", role=ActorRole.MAKER)
VALID_KEY_A = "a" * 32
VALID_KEY_B = "b" * 32


def test_vnd_amounts_round_to_whole_dong() -> None:
    req = InvoiceValidateRequest(
        invoice_no="INV-VND-1",
        vendor_tax_code="0301234567",
        currency=Currency.VND,
        vat_rate=Decimal("0.08"),
        declared_subtotal=Decimal("1001"),
        declared_vat=Decimal("80"),
        declared_total=Decimal("1081"),
        line_items=[
            InvoiceLineItemDTO(description="x", quantity=Decimal("1"), unit_price=Decimal("1000.5"))
        ],
    )
    result = FinanceAPService().validate_invoice_math(payload=req, actor=ACTOR)
    # 1000.5 -> 1001 (ROUND_HALF_UP); VAT 80.08 -> 80; no hao/xu fractions in VND.
    assert result.computed_subtotal == Decimal("1001")
    assert result.computed_vat == Decimal("80")
    assert result.computed_total == Decimal("1081")
    assert result.base_total_vnd.as_tuple().exponent == 0
    assert result.is_valid_math is True


def test_vnd_accepts_trailing_zero_decimals() -> None:
    req = InvoiceValidateRequest(
        invoice_no="INV-VND-2",
        vendor_tax_code="0301234567",
        currency=Currency.VND,
        declared_subtotal=Decimal("1000.00"),
        declared_vat=Decimal("80.00"),
        declared_total=Decimal("1080.00"),
        line_items=[
            InvoiceLineItemDTO(description="x", quantity=Decimal("1"), unit_price=Decimal("1000"))
        ],
    )
    assert FinanceAPService().validate_invoice_math(payload=req, actor=ACTOR).is_valid_math


def test_largest_accepted_values_do_not_overflow_decimal_context() -> None:
    biggest = Decimal("99999999999999.9999")  # 18 digits, 4 decimals: schema maximum
    req = InvoiceValidateRequest(
        invoice_no="INV-MAX",
        vendor_tax_code="0301234567",
        currency=Currency.USD,
        exchange_rate=Decimal("999999999999.999999"),
        vat_rate=Decimal("0.30"),
        declared_subtotal=Decimal("0"),
        declared_vat=Decimal("0"),
        declared_total=Decimal("0"),
        line_items=[InvoiceLineItemDTO(description="x", quantity=biggest, unit_price=biggest)]
        * MAX_LINE_ITEMS,
    )
    result = FinanceAPService().validate_invoice_math(payload=req, actor=ACTOR)
    assert result.is_valid_math is False  # declared 0 vs huge computed; no exception raised


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("0301234567", "0301234567"),
        (" 0301234567 ", "0301234567"),
        ("0301234567001", "0301234567-001"),
        ("0301234567-001", "0301234567-001"),
    ],
)
def test_tax_code_is_normalized_to_one_canonical_form(raw: str, canonical: str) -> None:
    req = InvoiceValidateRequest(
        invoice_no="INV-1",
        vendor_tax_code=raw,
        declared_subtotal=Decimal("0"),
        declared_vat=Decimal("0"),
        declared_total=Decimal("0"),
        line_items=[InvoiceLineItemDTO(description="x", quantity=Decimal("1"), unit_price=0)],
    )
    assert req.vendor_tax_code == canonical


def test_settings_require_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("N8N_API_KEY", raising=False)
    monkeypatch.delenv("PORTAL_API_KEY", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_settings_reject_short_api_key() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, n8n_api_key="dev-secret-key-change-me", portal_api_key=VALID_KEY_B)


def test_settings_reject_shared_key_for_both_clients() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, n8n_api_key=VALID_KEY_A, portal_api_key=VALID_KEY_A)
