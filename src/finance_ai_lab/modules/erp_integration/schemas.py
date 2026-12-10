from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class OutboxStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    SENT = "SENT"
    FAILED = "FAILED"


class OutboxItemDTO(BaseModel):
    id: int
    aggregate_type: str
    aggregate_id: int
    event_type: str
    idempotency_key: str
    payload: dict[str, Any]
    status: OutboxStatus
    attempts: int
    last_error: str | None = None
    external_erp_ref: str | None = None
    next_retry_at: datetime
    created_at: datetime
    sent_at: datetime | None = None


class OutboxDispatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=20, ge=1, le=100)


class DispatchItemResultDTO(BaseModel):
    outbox_id: int
    invoice_id: int
    status: OutboxStatus
    external_erp_ref: str | None = None
    error: str | None = None
    attempts: int


class DispatchBatchResultDTO(BaseModel):
    claimed: int
    sent: int
    failed: int
    results: list[DispatchItemResultDTO]


class OutboxRetryResponse(BaseModel):
    outbox_id: int
    status: OutboxStatus
    attempts: int


class ReconciliationReportDTO(BaseModel):
    approved_invoices: int
    posted_invoices: int
    outbox_pending: int
    outbox_processing: int
    outbox_sent: int
    outbox_failed: int
    orphaned_approved_invoice_ids: list[int]
    in_sync: bool
