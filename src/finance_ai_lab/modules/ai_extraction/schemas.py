from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from finance_ai_lab.core.money import Currency
from finance_ai_lab.modules.finance_ap.schemas import (
    MAX_LINE_ITEMS,
    InvoiceCreateRequest,
    InvoiceLineItemDTO,
    InvoiceValidateResponse,
)

XML_CONTENT_TYPES = frozenset({"application/xml", "text/xml"})
ALLOWED_CONTENT_TYPES: frozenset[str] = (
    frozenset(
        {
            "application/pdf",
            "image/png",
            "image/jpeg",
            "text/plain",
        }
    )
    | XML_CONTENT_TYPES
)


class ExtractionStatus(StrEnum):
    EXTRACTED = "EXTRACTED"
    MANUAL_ENTRY = "MANUAL_ENTRY"
    SUBMITTED = "SUBMITTED"


class ExtractedLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(..., min_length=1, max_length=255)
    quantity: Decimal = Field(..., gt=0, max_digits=18, decimal_places=4)
    unit_price: Decimal = Field(..., ge=0, max_digits=18, decimal_places=4)


class ExtractedInvoicePayload(BaseModel):
    """Strict structured output contract enforced at Trust Boundary #2 (LLM -> Domain).

    Any unexpected key (e.g. from prompt injection such as {"status": "APPROVED"})
    is immediately rejected by extra="forbid".
    """

    model_config = ConfigDict(extra="forbid")

    invoice_no: str = Field(..., min_length=1, max_length=64)
    vendor_tax_code: str = Field(..., min_length=10, max_length=14)
    # VN e-invoice mau so / ky hieu; exact format is enforced by InvoiceCreateRequest.
    invoice_template_code: str | None = Field(default=None, min_length=1, max_length=16)
    invoice_series: str | None = Field(default=None, min_length=1, max_length=16)
    po_number: str | None = Field(default=None, min_length=1, max_length=64)
    currency: Currency = Currency.VND
    exchange_rate: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=6)
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=18, decimal_places=2)
    vat_rate: Decimal = Field(default=Decimal("0.08"), ge=0, le=Decimal("0.30"), decimal_places=4)
    declared_subtotal: Decimal = Field(..., ge=0, max_digits=18, decimal_places=2)
    declared_vat: Decimal = Field(..., ge=0, max_digits=18, decimal_places=2)
    declared_total: Decimal = Field(..., ge=0, max_digits=18, decimal_places=2)
    line_items: list[ExtractedLineItem] = Field(..., min_length=1, max_length=MAX_LINE_ITEMS)
    confidence: Decimal = Field(..., ge=Decimal("0"), le=Decimal("1"))
    warnings: list[str] = Field(default_factory=list, max_length=50)

    def to_invoice_create_request(self) -> InvoiceCreateRequest:
        """Converts untrusted AI JSON into the hardened Finance AP domain DTO."""
        data: dict[str, Any] = {
            "invoice_no": self.invoice_no,
            "vendor_tax_code": self.vendor_tax_code,
            "invoice_template_code": self.invoice_template_code,
            "invoice_series": self.invoice_series,
            "po_number": self.po_number,
            "currency": self.currency,
            "discount_amount": self.discount_amount,
            "vat_rate": self.vat_rate,
            "declared_subtotal": self.declared_subtotal,
            "declared_vat": self.declared_vat,
            "declared_total": self.declared_total,
            "line_items": [
                InvoiceLineItemDTO(
                    description=item.description,
                    quantity=item.quantity,
                    unit_price=item.unit_price,
                )
                for item in self.line_items
            ],
        }
        if self.exchange_rate is not None:
            data["exchange_rate"] = self.exchange_rate
        elif self.currency == Currency.VND:
            data["exchange_rate"] = Decimal("1")
        return InvoiceCreateRequest.model_validate(data)


class ExtractionDTO(BaseModel):
    id: int
    file_sha256: str
    filename: str
    content_type: str
    file_size_bytes: int
    provider: str
    model_name: str
    prompt_version: str
    status: ExtractionStatus
    confidence: Decimal
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Decimal | None
    latency_ms: int
    extracted_payload: dict[str, Any] | None
    validation_errors: list[str]
    linked_invoice_id: int | None
    linked_invoice_status: str | None = None
    linked_invoice_discrepancies: list[str] = Field(default_factory=list)
    math_preview: InvoiceValidateResponse | None = None
    deduplicated: bool = False
    created_by: str
    created_at: datetime


class ExtractionMetricsSummaryDTO(BaseModel):
    total_extractions: int
    extracted_count: int
    submitted_count: int
    manual_entry_count: int
    total_input_tokens: int
    total_output_tokens: int
    total_estimated_cost_usd: Decimal
    avg_latency_ms: int
    unknown_cost_count: int = 0
