import hashlib
import json
from decimal import Decimal, localcontext
from enum import Enum
from typing import Any

from finance_ai_lab.core.exceptions import (
    ConflictError,
    DomainError,
    ForbiddenActionError,
    NotFoundError,
)
from finance_ai_lab.core.money import (
    MAX_NUMERIC_18_2,
    MONEY_CONTEXT,
    Currency,
    currency_quantum,
    round_money,
)
from finance_ai_lab.core.security import ActorContext
from finance_ai_lab.modules.finance_ap.repository import (
    ApprovalLogRecord,
    CreateInvoiceData,
    ErpOutboxRecord,
    InvoiceIdentity,
    InvoiceRecord,
    InvoiceRepository,
    PurchaseOrderSummary,
)
from finance_ai_lab.modules.finance_ap.schemas import (
    ApprovalCheckRequest,
    ApprovalCheckResponse,
    InvoiceApproveRequest,
    InvoiceCreateRequest,
    InvoiceRejectRequest,
    InvoiceReviewStatus,
    InvoiceValidateRequest,
    InvoiceValidateResponse,
)

# Optional fields added after launch: omitted from the hash when unset so Idempotency-Key
# replays of requests stored before they existed still match their original request_hash.
_HASH_OMIT_IF_NONE = ("invoice_template_code", "invoice_series")


def _hash_document(document: dict[str, Any]) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), default=_json_value)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    raise TypeError(f"Unsupported value in request hash: {type(value).__name__}")


def _without_unset_optional_fields(dumped: dict[str, Any]) -> dict[str, Any]:
    for field in _HASH_OMIT_IF_NONE:
        if dumped.get(field) is None:
            dumped.pop(field, None)
    return dumped


def _normalize_decimals(value: Any) -> Any:
    """Writes every Decimal in one form, so "1000", "1000.00" and "1E+3" hash the same."""
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, dict):
        return {key: _normalize_decimals(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalize_decimals(item) for item in value]
    return value


def _canonical_request_hash(payload: InvoiceCreateRequest) -> str:
    """Hash stored for new rows: amounts are compared by value, not by how they were written."""
    dumped: dict[str, Any] = _normalize_decimals(payload.model_dump(mode="python"))
    return _hash_document(_without_unset_optional_fields(dumped))


def _legacy_request_hash(payload: InvoiceCreateRequest) -> str:
    """Hash stored before amount normalization; replays of those rows must still match."""
    return _hash_document(_without_unset_optional_fields(payload.model_dump(mode="json")))


def _evaluate_three_way_match(
    payload: InvoiceCreateRequest,
    taxable_amount: Decimal,
    po: PurchaseOrderSummary,
) -> list[str]:
    """Compare Invoice (+ previously billed invoices) vs PO vs Goods Receipt (GRN)."""
    issues: list[str] = []
    if po.status != "OPEN":
        issues.append(f"PO {po.po_number} status is {po.status}, expected OPEN")
    if po.vendor_tax_code != payload.vendor_tax_code:
        issues.append(
            f"Vendor mismatch: PO belongs to {po.vendor_tax_code}, "
            f"invoice has {payload.vendor_tax_code}"
        )
    if po.currency != payload.currency.value:
        issues.append(
            f"Currency mismatch: PO is {po.currency}, invoice is {payload.currency.value}"
        )

    cumulative_amount = po.already_billed_amount + taxable_amount
    if cumulative_amount > po.ordered_subtotal:
        if po.already_billed_amount > Decimal("0"):
            issues.append(
                f"Cumulative amount exceeds PO: previously_billed={po.already_billed_amount} + "
                f"current={taxable_amount} = {cumulative_amount} > PO={po.ordered_subtotal}"
            )
        else:
            issues.append(
                f"Amount exceeds PO: invoice taxable={taxable_amount} > PO={po.ordered_subtotal}"
            )

    if po.received_amount <= Decimal("0") or po.received_qty <= Decimal("0"):
        issues.append(f"No goods receipt (GRN) recorded for PO {po.po_number}")
    else:
        if cumulative_amount > po.received_amount:
            if po.already_billed_amount > Decimal("0"):
                issues.append(
                    f"3-way cumulative mismatch: previously_billed={po.already_billed_amount} + "
                    f"current={taxable_amount} = {cumulative_amount} exceeds "
                    f"GRN received={po.received_amount}"
                )
            else:
                issues.append(
                    f"3-way mismatch: billed={taxable_amount} exceeds "
                    f"GRN received={po.received_amount}"
                )
        billed_qty = sum((item.quantity for item in payload.line_items), Decimal("0"))
        cumulative_qty = po.already_billed_qty + billed_qty
        if cumulative_qty > po.received_qty:
            if po.already_billed_qty > Decimal("0"):
                issues.append(
                    f"3-way cumulative qty mismatch: previously_billed_qty={po.already_billed_qty}"
                    f" + current_qty={billed_qty} = {cumulative_qty} exceeds "
                    f"GRN qty={po.received_qty}"
                )
            else:
                issues.append(
                    f"3-way qty mismatch: billed_qty={billed_qty} exceeds GRN qty={po.received_qty}"
                )
    return issues


class FinanceAPService:
    """Domain service for Finance AP math, 3-Way Matching, SoD, and ledger persistence."""

    def __init__(self, repo: InvoiceRepository | None = None) -> None:
        self._repo = repo

    def _require_repo(self) -> InvoiceRepository:
        if self._repo is None:
            raise RuntimeError("InvoiceRepository is required for persistence operations")
        return self._repo

    def validate_invoice_math(
        self,
        payload: InvoiceValidateRequest,
        actor: ActorContext,
    ) -> InvoiceValidateResponse:
        quantum = currency_quantum(payload.currency)
        vnd_quantum = currency_quantum(Currency.VND)

        # High-precision context: products of 18-digit inputs stay exact before rounding.
        with localcontext(MONEY_CONTEXT):
            computed_subtotal = round_money(
                sum(
                    (
                        round_money(item.quantity * item.unit_price, quantum)
                        for item in payload.line_items
                    ),
                    Decimal("0"),
                ),
                quantum,
            )
            discount = round_money(payload.discount_amount, quantum)
            taxable_amount = round_money(max(computed_subtotal - discount, Decimal("0")), quantum)
            computed_vat = round_money(taxable_amount * payload.vat_rate, quantum)
            computed_total = round_money(taxable_amount + computed_vat, quantum)
            base_total_vnd = round_money(computed_total * payload.exchange_rate, vnd_quantum)

        declared_subtotal = round_money(payload.declared_subtotal, quantum)
        declared_vat = round_money(payload.declared_vat, quantum)
        declared_total = round_money(payload.declared_total, quantum)

        discrepancies: list[str] = []
        if computed_subtotal != declared_subtotal:
            discrepancies.append(
                f"Subtotal mismatch: computed={computed_subtotal} vs declared={declared_subtotal}"
            )
        if computed_vat != declared_vat:
            discrepancies.append(
                f"VAT mismatch: computed={computed_vat} vs declared={declared_vat}"
            )
        if computed_total != declared_total:
            discrepancies.append(
                f"Total mismatch: computed={computed_total} vs declared={declared_total}"
            )

        is_valid_math = len(discrepancies) == 0

        return InvoiceValidateResponse(
            invoice_no=payload.invoice_no,
            actor_id=actor.actor_id,
            currency=payload.currency,
            computed_subtotal=computed_subtotal,
            discount_amount=discount,
            taxable_amount=taxable_amount,
            computed_vat=computed_vat,
            computed_total=computed_total,
            base_total_vnd=base_total_vnd,
            is_valid_math=is_valid_math,
            discrepancies=discrepancies,
            suggested_status=(
                InvoiceReviewStatus.AUTO_VALIDATED
                if is_valid_math
                else InvoiceReviewStatus.NEEDS_FINANCE_REVIEW
            ),
        )

    def check_approval_sod(
        self,
        payload: ApprovalCheckRequest,
        actor: ActorContext,
    ) -> ApprovalCheckResponse:
        """Stateless Day 1 SoD check (Day 2 uses DB-backed approve_invoice)."""
        if payload.created_by.strip().lower() == actor.actor_id.strip().lower():
            raise ForbiddenActionError(
                code="SOD_VIOLATION",
                message="Segregation of Duties: creator cannot approve their own invoice",
            )
        return ApprovalCheckResponse(
            invoice_no=payload.invoice_no,
            approved_by=actor.actor_id,
            status="APPROVED",
        )

    def submit_invoice(
        self,
        payload: InvoiceCreateRequest,
        actor: ActorContext,
        idempotency_key: str,
        request_id: str | None = None,
    ) -> tuple[InvoiceRecord, bool]:
        """Validates math + NUMERIC(18,2) bounds + 3-Way Matching, then persists atomically."""
        repo = self._require_repo()
        request_hash = _canonical_request_hash(payload)
        clean_key = idempotency_key.strip()

        existing = repo.get_by_idempotency_key(clean_key)
        if existing is not None:
            hashes: tuple[str, ...] = (request_hash, _legacy_request_hash(payload))
            if existing.legacy_invoice_no is not None and existing.invoice_no == payload.invoice_no:
                previous = payload.model_copy(update={"invoice_no": existing.legacy_invoice_no})
                hashes += (_canonical_request_hash(previous), _legacy_request_hash(previous))
            if existing.request_hash not in hashes:
                raise ConflictError(
                    code="IDEMPOTENCY_PAYLOAD_MISMATCH",
                    message="Idempotency-Key was already used with a different payload",
                )
            return existing, False

        math_res = self.validate_invoice_math(payload=payload, actor=actor)

        ledger_fields = (
            ("computed_subtotal", math_res.computed_subtotal),
            ("computed_vat", math_res.computed_vat),
            ("computed_total", math_res.computed_total),
            ("base_total_vnd", math_res.base_total_vnd),
        )
        for field_name, value in ledger_fields:
            if value > MAX_NUMERIC_18_2:
                raise DomainError(
                    code="AMOUNT_EXCEEDS_LEDGER_LIMIT",
                    message=f"{field_name} exceeds PostgreSQL NUMERIC(18,2) limit",
                    http_status=422,
                )

        def decide(
            po: PurchaseOrderSummary | None, possible_duplicate_ids: list[int]
        ) -> CreateInvoiceData:
            # Called by the repository inside the insert transaction while the PO row is
            # locked, so the cumulative billed totals cannot go stale between read and write.
            discrepancies = list(math_res.discrepancies)
            if payload.po_number is None:
                match_status = "NO_PO"
                discrepancies.append("Non-PO invoice requires Finance review")
            else:
                if po is None:
                    raise NotFoundError(
                        code="PO_NOT_FOUND",
                        message=f"Purchase order {payload.po_number} not found",
                    )
                po_issues = _evaluate_three_way_match(
                    payload=payload,
                    taxable_amount=math_res.taxable_amount,
                    po=po,
                )
                if po_issues:
                    match_status = "MISMATCH"
                    discrepancies.extend(po_issues)
                else:
                    match_status = "MATCHED"

            # Same vendor + number where template/series is missing on one side: possibly the
            # same document read twice, so never auto-validate (Zero Duplicate Payments).
            for dup_id in possible_duplicate_ids:
                discrepancies.append(
                    f"Possible duplicate of invoice #{dup_id} "
                    "(same vendor and number, missing template/series)"
                )

            final_status = (
                InvoiceReviewStatus.AUTO_VALIDATED.value
                if math_res.is_valid_math
                and match_status == "MATCHED"
                and not possible_duplicate_ids
                else InvoiceReviewStatus.NEEDS_FINANCE_REVIEW.value
            )

            return CreateInvoiceData(
                invoice_no=payload.invoice_no,
                vendor_tax_code=payload.vendor_tax_code,
                po_number=payload.po_number,
                currency=payload.currency.value,
                exchange_rate=payload.exchange_rate,
                discount_amount=math_res.discount_amount,
                vat_rate=payload.vat_rate,
                declared_subtotal=payload.declared_subtotal,
                declared_vat=payload.declared_vat,
                declared_total=payload.declared_total,
                computed_subtotal=math_res.computed_subtotal,
                computed_vat=math_res.computed_vat,
                computed_total=math_res.computed_total,
                base_total_vnd=math_res.base_total_vnd,
                line_items=[item.model_dump(mode="json") for item in payload.line_items],
                discrepancies=discrepancies,
                match_status=match_status,
                status=final_status,
                idempotency_key=clean_key,
                request_hash=request_hash,
                created_by=actor.actor_id,
                invoice_template_code=payload.invoice_template_code,
                invoice_series=payload.invoice_series,
            )

        return repo.create_invoice_matched_atomic(
            po_number=payload.po_number,
            identity=InvoiceIdentity(
                vendor_tax_code=payload.vendor_tax_code,
                invoice_no=payload.invoice_no,
                invoice_template_code=payload.invoice_template_code,
                invoice_series=payload.invoice_series,
            ),
            decide=decide,
            actor_role=actor.role.value,
            request_id=request_id,
        )

    def get_invoice_detail(self, invoice_id: int) -> tuple[InvoiceRecord, list[ApprovalLogRecord]]:
        repo = self._require_repo()
        record = repo.get_by_id(invoice_id)
        if record is None:
            raise NotFoundError(code="INVOICE_NOT_FOUND", message=f"Invoice {invoice_id} not found")
        return record, repo.list_approval_logs(invoice_id)

    def list_invoices(
        self, status_filter: str | None = None, limit: int = 50, offset: int = 0
    ) -> list[InvoiceRecord]:
        return self._require_repo().list_invoices(status=status_filter, limit=limit, offset=offset)

    def approve_invoice(
        self,
        invoice_id: int,
        payload: InvoiceApproveRequest,
        actor: ActorContext,
        request_id: str | None = None,
    ) -> InvoiceRecord:
        return self._require_repo().approve_invoice_atomic(
            invoice_id=invoice_id,
            expected_version=payload.expected_version,
            actor_id=actor.actor_id,
            actor_role=actor.role.value,
            request_id=request_id,
            note=payload.note,
        )

    def reject_invoice(
        self,
        invoice_id: int,
        payload: InvoiceRejectRequest,
        actor: ActorContext,
        request_id: str | None = None,
    ) -> InvoiceRecord:
        return self._require_repo().reject_invoice_atomic(
            invoice_id=invoice_id,
            expected_version=payload.expected_version,
            actor_id=actor.actor_id,
            actor_role=actor.role.value,
            reason=payload.reason,
            request_id=request_id,
        )

    def list_erp_outbox(self, limit: int = 50) -> list[ErpOutboxRecord]:
        return self._require_repo().list_outbox(limit=limit)
