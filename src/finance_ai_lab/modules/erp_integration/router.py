from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from finance_ai_lab.core.config import Settings, get_settings
from finance_ai_lab.core.db import require_database
from finance_ai_lab.core.security import ActorContext, ActorRole, require_roles
from finance_ai_lab.modules.erp_integration.client import ErpClient
from finance_ai_lab.modules.erp_integration.repository import (
    ErpOutboxRow,
    PostgresErpOutboxRepository,
)
from finance_ai_lab.modules.erp_integration.schemas import (
    DispatchBatchResultDTO,
    OutboxDispatchRequest,
    OutboxItemDTO,
    OutboxRetryResponse,
    OutboxStatus,
    ReconciliationReportDTO,
)
from finance_ai_lab.modules.erp_integration.service import ErpIntegrationService

router = APIRouter(prefix="/api/v1/erp-integration", tags=["ERP Integration"])


def get_erp_service(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> ErpIntegrationService:
    db = require_database(getattr(request.app.state, "db", None))
    erp_client: ErpClient | None = getattr(request.app.state, "erp_client_override", None)
    return ErpIntegrationService(
        repo=PostgresErpOutboxRepository(db),
        erp_client=erp_client,
        max_attempts=settings.erp_outbox_max_attempts,
    )


ErpServiceDep = Annotated[ErpIntegrationService, Depends(get_erp_service)]
ViewerActorDep = Annotated[
    ActorContext,
    Depends(require_roles(ActorRole.CHECKER, ActorRole.ADMIN)),
]
AdminActorDep = Annotated[
    ActorContext,
    Depends(require_roles(ActorRole.ADMIN)),
]


def _to_outbox_dto(row: ErpOutboxRow) -> OutboxItemDTO:
    return OutboxItemDTO.model_validate(asdict(row))


@router.get("/outbox", response_model=list[OutboxItemDTO])
def list_outbox(
    _actor: ViewerActorDep,
    service: ErpServiceDep,
    status_filter: Annotated[OutboxStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[OutboxItemDTO]:
    """Lists ERP outbox records with optional status filtering and pagination."""
    rows = service.list_outbox(
        status_filter=status_filter.value if status_filter is not None else None,
        limit=limit,
        offset=offset,
    )
    return [_to_outbox_dto(row) for row in rows]


@router.post("/outbox/dispatch", response_model=DispatchBatchResultDTO)
def dispatch_outbox_batch(
    request: Request,
    actor: AdminActorDep,
    service: ErpServiceDep,
    payload: OutboxDispatchRequest | None = None,
) -> DispatchBatchResultDTO:
    """Claims eligible outbox rows, posts to ERP outside DB locks, and updates ledger state."""
    dispatch_req = payload or OutboxDispatchRequest()
    request_id = getattr(request.state, "request_id", None)
    return service.dispatch_pending_batch(
        limit=dispatch_req.limit,
        actor=actor,
        request_id=request_id,
    )


@router.post("/outbox/{outbox_id}/retry", response_model=OutboxRetryResponse)
def retry_failed_outbox_item(
    request: Request,
    outbox_id: int,
    actor: AdminActorDep,
    service: ErpServiceDep,
) -> OutboxRetryResponse:
    """Resets a FAILED outbox record back to PENDING for immediate re-dispatch."""
    return service.retry_failed_item(
        outbox_id, actor=actor, request_id=getattr(request.state, "request_id", None)
    )


@router.get("/reconciliation", response_model=ReconciliationReportDTO)
def get_reconciliation_report(
    _actor: ViewerActorDep,
    service: ErpServiceDep,
) -> ReconciliationReportDTO:
    """Returns Finance AP vs ERP outbox reconciliation counts and drift detection."""
    return service.get_reconciliation_report()
