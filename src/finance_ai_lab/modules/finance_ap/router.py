from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status

from finance_ai_lab.core.db import Database, require_database
from finance_ai_lab.core.security import ActorContext, ActorRole, require_roles
from finance_ai_lab.modules.finance_ap.repository import (
    ApprovalLogRecord,
    ErpOutboxRecord,
    InvoiceRecord,
    PostgresInvoiceRepository,
)
from finance_ai_lab.modules.finance_ap.schemas import (
    ApprovalCheckRequest,
    ApprovalCheckResponse,
    ApprovalLogDTO,
    ErpOutboxDTO,
    InvoiceApproveRequest,
    InvoiceCreateRequest,
    InvoiceDetailResponse,
    InvoiceDTO,
    InvoiceLedgerStatus,
    InvoiceRejectRequest,
    InvoiceValidateRequest,
    InvoiceValidateResponse,
)
from finance_ai_lab.modules.finance_ap.service import FinanceAPService

router = APIRouter(prefix="/api/v1/finance-ap", tags=["Finance AP"])


def get_stateless_service() -> FinanceAPService:
    return FinanceAPService()


def build_finance_ap_service(db: Database) -> FinanceAPService:
    return FinanceAPService(repo=PostgresInvoiceRepository(db))


def get_db_service(request: Request) -> FinanceAPService:
    db = require_database(getattr(request.app.state, "db", None))
    return build_finance_ap_service(db)


StatelessServiceDep = Annotated[FinanceAPService, Depends(get_stateless_service)]
DbServiceDep = Annotated[FinanceAPService, Depends(get_db_service)]
SubmitActorDep = Annotated[
    ActorContext,
    Depends(require_roles(ActorRole.MAKER, ActorRole.CHECKER, ActorRole.ADMIN, ActorRole.N8N_BOT)),
]
ApproveActorDep = Annotated[
    ActorContext,
    Depends(require_roles(ActorRole.CHECKER, ActorRole.ADMIN)),
]


def _to_invoice_dto(rec: InvoiceRecord) -> InvoiceDTO:
    return InvoiceDTO.model_validate(asdict(rec))


def _to_log_dto(rec: ApprovalLogRecord) -> ApprovalLogDTO:
    return ApprovalLogDTO.model_validate(asdict(rec))


def _to_outbox_dto(rec: ErpOutboxRecord) -> ErpOutboxDTO:
    return ErpOutboxDTO.model_validate(asdict(rec))


@router.post("/invoices/validate", response_model=InvoiceValidateResponse)
def validate_invoice(
    payload: InvoiceValidateRequest,
    actor: SubmitActorDep,
    service: StatelessServiceDep,
) -> InvoiceValidateResponse:
    """Stateless Finance math validation (no DB write)."""
    return service.validate_invoice_math(payload=payload, actor=actor)


@router.post("/invoices/approval-check", response_model=ApprovalCheckResponse)
def check_invoice_approval(
    payload: ApprovalCheckRequest,
    actor: ApproveActorDep,
    service: StatelessServiceDep,
) -> ApprovalCheckResponse:
    """Stateless Day 1 SoD check."""
    return service.check_approval_sod(payload=payload, actor=actor)


@router.post(
    "/invoices",
    response_model=InvoiceDTO,
    status_code=status.HTTP_201_CREATED,
)
def create_invoice(
    payload: InvoiceCreateRequest,
    request: Request,
    response: Response,
    actor: SubmitActorDep,
    service: DbServiceDep,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=128)],
) -> InvoiceDTO:
    """Submits an AP invoice with 3-Way Matching, idempotency replay, and audit log."""
    request_id = getattr(request.state, "request_id", None)
    record, created = service.submit_invoice(
        payload=payload,
        actor=actor,
        idempotency_key=idempotency_key,
        request_id=request_id,
    )
    if not created:
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotency-Replayed"] = "true"
    return _to_invoice_dto(record)


@router.get("/invoices", response_model=list[InvoiceDTO])
def list_invoices(
    _actor: SubmitActorDep,
    service: DbServiceDep,
    status_filter: Annotated[InvoiceLedgerStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[InvoiceDTO]:
    records = service.list_invoices(
        status_filter=status_filter.value if status_filter is not None else None,
        limit=limit,
        offset=offset,
    )
    return [_to_invoice_dto(r) for r in records]


@router.get("/invoices/{invoice_id}", response_model=InvoiceDetailResponse)
def get_invoice_detail(
    invoice_id: int,
    _actor: SubmitActorDep,
    service: DbServiceDep,
) -> InvoiceDetailResponse:
    record, logs = service.get_invoice_detail(invoice_id)
    return InvoiceDetailResponse(
        invoice=_to_invoice_dto(record),
        approval_logs=[_to_log_dto(log) for log in logs],
    )


@router.post("/invoices/{invoice_id}/approve", response_model=InvoiceDTO)
def approve_invoice(
    invoice_id: int,
    payload: InvoiceApproveRequest,
    request: Request,
    actor: ApproveActorDep,
    service: DbServiceDep,
) -> InvoiceDTO:
    """Approves an invoice atomically: DB SoD -> 409 optimistic lock -> audit log + ERP outbox."""
    request_id = getattr(request.state, "request_id", None)
    updated = service.approve_invoice(
        invoice_id=invoice_id,
        payload=payload,
        actor=actor,
        request_id=request_id,
    )
    return _to_invoice_dto(updated)


@router.post("/invoices/{invoice_id}/reject", response_model=InvoiceDTO)
def reject_invoice(
    invoice_id: int,
    payload: InvoiceRejectRequest,
    request: Request,
    actor: ApproveActorDep,
    service: DbServiceDep,
) -> InvoiceDTO:
    """Rejects a pending invoice with optimistic concurrency check and audit trail."""
    request_id = getattr(request.state, "request_id", None)
    updated = service.reject_invoice(
        invoice_id=invoice_id,
        payload=payload,
        actor=actor,
        request_id=request_id,
    )
    return _to_invoice_dto(updated)


@router.get("/erp-outbox", response_model=list[ErpOutboxDTO], deprecated=True)
def list_erp_outbox(
    _actor: ApproveActorDep,
    service: DbServiceDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ErpOutboxDTO]:
    """Legacy M2 read-only view of erp_outbox. Prefer GET /api/v1/erp-integration/outbox."""
    return [_to_outbox_dto(r) for r in service.list_erp_outbox(limit=limit)]
