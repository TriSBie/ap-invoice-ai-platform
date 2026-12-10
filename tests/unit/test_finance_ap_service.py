from decimal import Decimal

import pytest

from finance_ai_lab.core.exceptions import ForbiddenActionError
from finance_ai_lab.core.money import Currency
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.finance_ap.schemas import (
    ApprovalCheckRequest,
    InvoiceLineItemDTO,
    InvoiceReviewStatus,
    InvoiceValidateRequest,
)
from finance_ai_lab.modules.finance_ap.service import FinanceAPService


def test_decimal_precision_with_discount_and_usd_conversion() -> None:
    service = FinanceAPService()
    actor = ActorContext(actor_id="u-maker-01", role=ActorRole.MAKER)
    req = InvoiceValidateRequest(
        invoice_no="INV-2026-0100",
        vendor_tax_code="0301234567",
        currency=Currency.USD,
        exchange_rate=Decimal("25450"),
        discount_amount=Decimal("100.00"),
        vat_rate=Decimal("0.08"),
        declared_subtotal=Decimal("1000.00"),
        declared_vat=Decimal("72.00"),
        declared_total=Decimal("972.00"),
        line_items=[
            InvoiceLineItemDTO(
                description="Steel Plate H-Beam",
                quantity=Decimal("2"),
                unit_price=Decimal("350.00"),
            ),
            InvoiceLineItemDTO(
                description="Anchor Bolts Set",
                quantity=Decimal("10"),
                unit_price=Decimal("30.00"),
            ),
        ],
    )

    result = service.validate_invoice_math(payload=req, actor=actor)
    assert result.is_valid_math is True
    assert result.taxable_amount == Decimal("900.00")
    assert result.computed_vat == Decimal("72.00")
    assert result.computed_total == Decimal("972.00")
    assert result.base_total_vnd == Decimal("24737400.00")
    assert result.suggested_status == InvoiceReviewStatus.AUTO_VALIDATED


def test_sod_blocks_self_approval_in_domain_service() -> None:
    service = FinanceAPService()
    checker = ActorContext(actor_id="u-fin-01", role=ActorRole.CHECKER)
    req = ApprovalCheckRequest(invoice_no="INV-2026-0101", created_by="U-FIN-01")

    with pytest.raises(ForbiddenActionError) as exc_info:
        service.check_approval_sod(payload=req, actor=checker)

    assert exc_info.value.code == "SOD_VIOLATION"
