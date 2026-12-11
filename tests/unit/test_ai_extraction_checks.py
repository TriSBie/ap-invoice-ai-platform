"""Deterministic extraction checks that decide whether an LLM read can be trusted.

Self-reported LLM confidence is poorly calibrated, so these checks run on the extracted
numbers themselves. A failure that signals a misread must zero the effective confidence;
a vendor business error (wrong VAT for the stated rate) must stay with finance_ap.
"""

from decimal import Decimal
from typing import Any

import pytest

from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.ai_extraction.service import (
    CHECK_DECLARED_TOTALS,
    CHECK_LINE_ITEMS,
    effective_confidence,
    failed_extraction_checks,
)
from finance_ai_lab.modules.finance_ap.schemas import InvoiceCreateRequest
from finance_ai_lab.modules.finance_ap.service import FinanceAPService

ACTOR = ActorContext(actor_id="u-maker-01", role=ActorRole.MAKER)


def _invoice(**overrides: Any) -> InvoiceCreateRequest:
    data: dict[str, Any] = {
        "invoice_no": "INV-CHK-001",
        "vendor_tax_code": "0312345678",
        "currency": "VND",
        "vat_rate": "0.08",
        "declared_subtotal": "12500000",
        "declared_vat": "1000000",
        "declared_total": "13500000",
        "line_items": [{"description": "Rebar D16", "quantity": "50", "unit_price": "250000"}],
    }
    data.update(overrides)
    return InvoiceCreateRequest.model_validate(data)


def _check_names(invoice: InvoiceCreateRequest) -> list[str]:
    math = FinanceAPService().validate_invoice_math(payload=invoice, actor=ACTOR)
    return [failure.split(":", 1)[0] for failure in failed_extraction_checks(invoice, math)]


def test_consistent_invoice_passes_all_checks() -> None:
    assert _check_names(_invoice()) == []


def test_total_with_extra_digit_fails_declared_totals_check() -> None:
    # 13.500.000 misread as 135.000.000: subtotal + VAT no longer equals the total.
    assert _check_names(_invoice(declared_total="135000000")) == [CHECK_DECLARED_TOTALS]


def test_misread_unit_price_fails_line_items_check() -> None:
    # Header still adds up; only the row disagrees with the declared subtotal.
    invoice = _invoice(
        line_items=[{"description": "Rebar D16", "quantity": "50", "unit_price": "2500000"}]
    )
    assert _check_names(invoice) == [CHECK_LINE_ITEMS]


def test_vendor_vat_error_is_left_to_finance_ap() -> None:
    # Golden 04: vendor printed VAT 950,000 for 8% of 10,000,000. The document is
    # internally consistent (subtotal + VAT = total), so it is a business issue.
    invoice = _invoice(
        declared_subtotal="10000000",
        declared_vat="950000",
        declared_total="10950000",
        line_items=[{"description": "Purlin", "quantity": "100", "unit_price": "100000"}],
    )
    assert _check_names(invoice) == []
    math = FinanceAPService().validate_invoice_math(payload=invoice, actor=ACTOR)
    assert math.suggested_status.value == "NEEDS_FINANCE_REVIEW"


def test_discount_is_subtracted_before_vat_in_declared_totals_check() -> None:
    # Golden 02 shape: 1,000,000 - 100,000 discount + 72,000 VAT = 972,000.
    invoice = _invoice(
        discount_amount="100000",
        declared_subtotal="1000000",
        declared_vat="72000",
        declared_total="972000",
        line_items=[{"description": "Primer", "quantity": "5", "unit_price": "200000"}],
    )
    assert _check_names(invoice) == []


@pytest.mark.parametrize(
    ("declared_total", "expected"),
    [
        ("13500001", []),  # 1 VND: within one minor unit of rounding
        ("13500002", [CHECK_DECLARED_TOTALS]),
    ],
)
def test_declared_totals_tolerance_is_one_minor_unit(
    declared_total: str, expected: list[str]
) -> None:
    assert _check_names(_invoice(declared_total=declared_total)) == expected


def test_line_items_tolerance_allows_per_line_rounding() -> None:
    # Each 0.005 USD line rounds to 0.01 (computed 0.02); the vendor rounded once (0.01).
    invoice = _invoice(
        currency="USD",
        exchange_rate="25450",
        vat_rate="0",
        declared_subtotal="0.01",
        declared_vat="0.00",
        declared_total="0.01",
        line_items=[
            {"description": "Washer", "quantity": "1", "unit_price": "0.005"},
            {"description": "Nut", "quantity": "1", "unit_price": "0.005"},
        ],
    )
    assert _check_names(invoice) == []


def test_effective_confidence_keeps_model_value_when_checks_pass() -> None:
    assert effective_confidence(Decimal("0.97"), []) == Decimal("0.97")


def test_effective_confidence_is_zero_when_a_misread_check_fails() -> None:
    failures = [f"{CHECK_DECLARED_TOTALS}: totals do not add up"]
    assert effective_confidence(Decimal("0.97"), failures) == Decimal("0.000")
