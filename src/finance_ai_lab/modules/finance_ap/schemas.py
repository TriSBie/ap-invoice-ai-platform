import re
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from finance_ai_lab.core.money import CURRENCY_MINOR_UNITS, Currency, fits_currency

# Vietnamese tax code (MST): 10 digits, or 13 digits for a branch, written 10-3.
# [0-9] instead of \d: \d also matches Arabic-Indic and other Unicode digits.
TAX_CODE_PATTERN = re.compile(r"[0-9]{10}(?:-?[0-9]{3})?")

# VN e-invoice identity (ND 123/2020, TT 78/2021). Mau so: one digit 1-9 (1 = VAT invoice).
# Ky hieu: C (with tax authority code) / K (without) + 2-digit year + 3 letters, e.g. C26TAA.
INVOICE_TEMPLATE_CODE_PATTERN = re.compile(r"[1-9]")
INVOICE_SERIES_PATTERN = re.compile(r"[CK][0-9]{2}[A-Z]{3}")

# Size limits keep every value inside NUMERIC(18, 2) and keep Decimal arithmetic bounded.
MAX_LINE_ITEMS = 500


class InvoiceReviewStatus(StrEnum):
    AUTO_VALIDATED = "AUTO_VALIDATED"
    NEEDS_FINANCE_REVIEW = "NEEDS_FINANCE_REVIEW"


class InvoiceLedgerStatus(StrEnum):
    AUTO_VALIDATED = "AUTO_VALIDATED"
    NEEDS_FINANCE_REVIEW = "NEEDS_FINANCE_REVIEW"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    POSTED_TO_ERP = "POSTED_TO_ERP"


class InvoiceLineItemDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(..., min_length=1, max_length=255)
    quantity: Decimal = Field(..., gt=0, max_digits=18, decimal_places=4)
    unit_price: Decimal = Field(..., ge=0, max_digits=18, decimal_places=4)


class InvoiceValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_no: str = Field(..., min_length=1, max_length=64)
    vendor_tax_code: str = Field(..., min_length=10, max_length=14)
    currency: Currency = Currency.VND
    # Required for USD/THB (checked below); 1 is only the implicit rate for VND.
    exchange_rate: Decimal = Field(default=Decimal("1"), gt=0, max_digits=18, decimal_places=6)
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=18, decimal_places=2)
    vat_rate: Decimal = Field(default=Decimal("0.08"), ge=0, le=Decimal("0.30"), decimal_places=4)
    declared_subtotal: Decimal = Field(..., ge=0, max_digits=18, decimal_places=2)
    declared_vat: Decimal = Field(..., ge=0, max_digits=18, decimal_places=2)
    declared_total: Decimal = Field(..., ge=0, max_digits=18, decimal_places=2)
    line_items: list[InvoiceLineItemDTO] = Field(..., min_length=1, max_length=MAX_LINE_ITEMS)

    @field_validator("vendor_tax_code")
    @classmethod
    def normalize_tax_code(cls, value: str) -> str:
        """Returns one canonical form so duplicate checks cannot be bypassed by formatting."""
        cleaned = value.strip()
        if not TAX_CODE_PATTERN.fullmatch(cleaned):
            raise ValueError("vendor_tax_code must be 10 digits, or 10-3 digits for a branch")
        digits = cleaned.replace("-", "")
        return digits if len(digits) == 10 else f"{digits[:10]}-{digits[10:]}"

    @model_validator(mode="after")
    def validate_cross_field_rules(self) -> "InvoiceValidateRequest":
        if self.currency == Currency.VND:
            if self.exchange_rate != Decimal("1"):
                raise ValueError("exchange_rate must be 1 for VND invoices")
        elif "exchange_rate" not in self.model_fields_set or self.exchange_rate == Decimal("1"):
            raise ValueError(f"exchange_rate to VND is required for {self.currency} invoices")

        minor_units = CURRENCY_MINOR_UNITS[self.currency]
        for field in ("discount_amount", "declared_subtotal", "declared_vat", "declared_total"):
            if not fits_currency(getattr(self, field), self.currency):
                raise ValueError(
                    f"{field} allows at most {minor_units} decimal places for {self.currency}"
                )

        if self.discount_amount > self.declared_subtotal:
            raise ValueError("discount_amount cannot exceed declared_subtotal")
        return self


class InvoiceValidateResponse(BaseModel):
    invoice_no: str
    actor_id: str
    currency: Currency
    computed_subtotal: Decimal
    discount_amount: Decimal
    taxable_amount: Decimal
    computed_vat: Decimal
    computed_total: Decimal
    base_total_vnd: Decimal
    is_valid_math: bool
    discrepancies: list[str]
    suggested_status: InvoiceReviewStatus


class ApprovalCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_no: str = Field(..., min_length=1, max_length=64)
    # Day 1 only: trusted from the payload. Day 2 must read it from the stored invoice.
    created_by: str = Field(..., min_length=1, max_length=64)


class ApprovalCheckResponse(BaseModel):
    invoice_no: str
    approved_by: str
    status: str


class InvoiceCreateRequest(InvoiceValidateRequest):
    """Persisted AP invoice submission — optionally linked to a PO for 3-Way Matching."""

    po_number: str | None = Field(default=None, min_length=1, max_length=64)
    # Optional VN e-invoice identity; absent for foreign/legacy invoices.
    invoice_template_code: str | None = Field(default=None, min_length=1, max_length=1)
    invoice_series: str | None = Field(default=None, min_length=6, max_length=6)

    @field_validator("invoice_template_code")
    @classmethod
    def validate_template_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not INVOICE_TEMPLATE_CODE_PATTERN.fullmatch(value):
            raise ValueError("invoice_template_code must be a single digit 1-9")
        return value

    @field_validator("invoice_series", mode="before")
    @classmethod
    def normalize_series(cls, value: object) -> object:
        """Uppercases so 'c26taa' and 'C26TAA' cannot bypass the duplicate check."""
        if isinstance(value, str):
            value = value.strip().upper()
            if not INVOICE_SERIES_PATTERN.fullmatch(value):
                raise ValueError("invoice_series must match C/K + 2-digit year + 3 letters")
        return value

    @model_validator(mode="after")
    def normalize_invoice_no(self) -> "InvoiceCreateRequest":
        if (
            self.invoice_template_code is not None
            and self.invoice_series is not None
            and re.fullmatch(r"[0-9]+", self.invoice_no)
        ):
            self.invoice_no = self.invoice_no.lstrip("0") or "0"
        return self


class InvoiceDTO(BaseModel):
    id: int
    invoice_no: str
    vendor_tax_code: str
    invoice_template_code: str | None
    invoice_series: str | None
    po_number: str | None
    currency: str
    exchange_rate: Decimal
    discount_amount: Decimal
    vat_rate: Decimal
    declared_subtotal: Decimal
    declared_vat: Decimal
    declared_total: Decimal
    computed_subtotal: Decimal
    computed_vat: Decimal
    computed_total: Decimal
    base_total_vnd: Decimal
    line_items: list[dict[str, Any]]
    discrepancies: list[str]
    match_status: str
    status: str
    version: int
    idempotency_key: str
    created_by: str
    approved_by: str | None
    approved_at: datetime | None
    rejection_reason: str | None
    created_at: datetime
    updated_at: datetime


class ApprovalLogDTO(BaseModel):
    id: int
    invoice_id: int
    action: str
    actor_id: str
    actor_role: str
    from_status: str | None
    to_status: str
    request_id: str | None
    note: str | None
    snapshot_json: dict[str, Any]
    created_at: datetime


class InvoiceDetailResponse(BaseModel):
    invoice: InvoiceDTO
    approval_logs: list[ApprovalLogDTO]


class InvoiceApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1)
    note: str | None = Field(default=None, max_length=500)


class InvoiceRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version: int = Field(..., ge=1)
    reason: str = Field(..., min_length=3, max_length=500)


class ErpOutboxDTO(BaseModel):
    id: int
    aggregate_type: str
    aggregate_id: int
    event_type: str
    idempotency_key: str
    payload: dict[str, Any]
    status: str
    attempts: int
    last_error: str | None
    created_at: datetime
