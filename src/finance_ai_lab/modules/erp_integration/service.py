import logging
from concurrent.futures import ThreadPoolExecutor

from finance_ai_lab.core.exceptions import ConflictError
from finance_ai_lab.core.security import ActorContext
from finance_ai_lab.modules.erp_integration.client import (
    ErpClient,
    ErpPostResult,
    SimulatedErpClient,
)
from finance_ai_lab.modules.erp_integration.repository import (
    ErpOutboxRepository,
    ErpOutboxRow,
)
from finance_ai_lab.modules.erp_integration.schemas import (
    DispatchBatchResultDTO,
    DispatchItemResultDTO,
    OutboxRetryResponse,
    OutboxStatus,
    ReconciliationReportDTO,
)

logger = logging.getLogger("finance_ai_lab.erp_integration")


def compute_backoff_seconds(
    attempts: int,
    base_seconds: int = 30,
    max_seconds: int = 3600,
) -> int:
    """Exponential retry backoff capped at max_seconds: base * 2^(max(0, attempts - 1))."""
    delay = base_seconds * (2 ** max(0, attempts - 1))
    return int(min(delay, max_seconds))


class ErpIntegrationService:
    """Pure domain orchestration for ERP outbox dispatch, retry, and reconciliation.

    CRITICAL ARCHITECTURE:
    - Step 1: Claim eligible rows in a short atomic DB transaction (SKIP LOCKED).
    - Step 2: Invoke external ERP/SAP HTTP/client calls strictly OUTSIDE any DB transaction
      so slow network I/O never holds PostgreSQL row locks or exhausts pool connections.
    - Step 3: Commit SENT (+ invoice POSTED_TO_ERP + audit log) or FAILED (+ backoff)
      in a separate short atomic DB transaction per item.
    """

    def __init__(
        self,
        repo: ErpOutboxRepository,
        erp_client: ErpClient | None = None,
        max_attempts: int = 5,
    ) -> None:
        self._repo = repo
        self._erp_client: ErpClient = erp_client or SimulatedErpClient()
        self._max_attempts = max_attempts

    def dispatch_pending_batch(
        self,
        *,
        limit: int = 20,
        actor: ActorContext,
        request_id: str | None = None,
        concurrency: int = 1,
    ) -> DispatchBatchResultDTO:
        if concurrency < 1:
            raise ValueError(f"concurrency must be >= 1, got {concurrency}")
        # Short atomic DB transaction ends as soon as claim_pending_batch returns.
        claimed_rows = self._repo.claim_pending_batch(
            limit=limit,
            max_attempts=self._max_attempts,
        )

        if concurrency > 1 and len(claimed_rows) > 1:
            # Each claimed row is fenced by its expected attempts, so rows can be
            # posted concurrently without weakening the lease-lost skip semantics.
            # Futures are collected in submission order, preserving claim order.
            with ThreadPoolExecutor(max_workers=min(concurrency, len(claimed_rows))) as executor:
                futures = [
                    executor.submit(
                        self._dispatch_claimed_row,
                        row,
                        actor=actor,
                        request_id=request_id,
                    )
                    for row in claimed_rows
                ]
                outcomes = [future.result() for future in futures]
        else:
            outcomes = [
                self._dispatch_claimed_row(row, actor=actor, request_id=request_id)
                for row in claimed_rows
            ]

        results = [outcome for outcome in outcomes if outcome is not None]
        return DispatchBatchResultDTO(
            claimed=len(claimed_rows),
            sent=sum(1 for result in results if result.status == OutboxStatus.SENT),
            failed=sum(1 for result in results if result.status == OutboxStatus.FAILED),
            results=results,
        )

    def _dispatch_claimed_row(
        self,
        row: ErpOutboxRow,
        *,
        actor: ActorContext,
        request_id: str | None,
    ) -> DispatchItemResultDTO | None:
        outbound_payload = dict(row.payload)
        outbound_payload.setdefault("invoice_id", row.aggregate_id)

        # Outbound ERP call happens strictly outside any open DB transaction.
        try:
            post_result = self._erp_client.post_invoice(
                idempotency_key=row.idempotency_key,
                payload=outbound_payload,
            )
        except Exception as exc:
            post_result = ErpPostResult(
                success=False,
                error=f"Unexpected ERP client error: {type(exc).__name__}: {exc}",
            )

        if post_result.success and post_result.external_ref:
            try:
                updated = self._repo.mark_sent_and_post_invoice(
                    outbox_id=row.id,
                    invoice_id=row.aggregate_id,
                    external_erp_ref=post_result.external_ref,
                    actor_id=actor.actor_id,
                    actor_role=actor.role.value,
                    request_id=request_id,
                    expected_attempts=row.attempts,
                )
            except ConflictError as exc:
                if exc.code == "OUTBOX_LEASE_LOST":
                    logger.warning(
                        "Skipping stale SENT update outbox_id=%s attempts=%s: %s",
                        row.id,
                        row.attempts,
                        exc.message,
                    )
                    return None
                raise
            return DispatchItemResultDTO(
                outbox_id=updated.id,
                invoice_id=updated.aggregate_id,
                status=OutboxStatus(updated.status),
                external_erp_ref=updated.external_erp_ref,
                error=None,
                attempts=updated.attempts,
            )

        error_msg = post_result.error or "ERP posting failed without error details"
        backoff = compute_backoff_seconds(row.attempts)
        try:
            updated = self._repo.mark_failed_with_backoff(
                outbox_id=row.id,
                error_message=error_msg,
                backoff_seconds=backoff,
                expected_attempts=row.attempts,
            )
        except ConflictError as exc:
            if exc.code == "OUTBOX_LEASE_LOST":
                logger.warning(
                    "Skipping stale FAILED update outbox_id=%s attempts=%s: %s",
                    row.id,
                    row.attempts,
                    exc.message,
                )
                return None
            raise
        return DispatchItemResultDTO(
            outbox_id=updated.id,
            invoice_id=updated.aggregate_id,
            status=OutboxStatus(updated.status),
            external_erp_ref=None,
            error=updated.last_error,
            attempts=updated.attempts,
        )

    def retry_failed_item(
        self, outbox_id: int, *, actor: ActorContext, request_id: str | None = None
    ) -> OutboxRetryResponse:
        updated = self._repo.reset_for_manual_retry(
            outbox_id, actor_id=actor.actor_id, actor_role=actor.role.value, request_id=request_id
        )
        return OutboxRetryResponse(
            outbox_id=updated.id,
            status=OutboxStatus(updated.status),
            attempts=updated.attempts,
        )

    def list_outbox(
        self,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ErpOutboxRow]:
        return self._repo.list_outbox(
            status_filter=status_filter,
            limit=limit,
            offset=offset,
        )

    def get_reconciliation_report(self) -> ReconciliationReportDTO:
        summary = self._repo.get_reconciliation_summary()
        in_sync = summary.outbox_failed == 0 and len(summary.orphaned_approved_invoice_ids) == 0
        return ReconciliationReportDTO(
            approved_invoices=summary.approved_invoices,
            posted_invoices=summary.posted_invoices,
            outbox_pending=summary.outbox_pending,
            outbox_processing=summary.outbox_processing,
            outbox_sent=summary.outbox_sent,
            outbox_failed=summary.outbox_failed,
            orphaned_approved_invoice_ids=list(summary.orphaned_approved_invoice_ids),
            in_sync=in_sync,
        )
