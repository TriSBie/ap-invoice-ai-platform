from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from finance_ai_lab.core.exceptions import ConflictError, NotFoundError
from finance_ai_lab.core.security import ActorContext, ActorRole
from finance_ai_lab.modules.erp_integration.client import (
    ErpPostResult,
    HttpErpClient,
    SimulatedErpClient,
)
from finance_ai_lab.modules.erp_integration.repository import (
    ErpOutboxRow,
    ReconciliationSummary,
)
from finance_ai_lab.modules.erp_integration.schemas import OutboxStatus
from finance_ai_lab.modules.erp_integration.service import (
    ErpIntegrationService,
    compute_backoff_seconds,
)


class FakeErpOutboxRepository:
    """In-memory repository tracking DB transaction boundaries and event ordering."""

    def __init__(
        self,
        rows: list[ErpOutboxRow] | None = None,
        summary: ReconciliationSummary | None = None,
    ) -> None:
        self._rows: dict[int, ErpOutboxRow] = {r.id: r for r in (rows or [])}
        self._summary = summary
        self.in_tx: bool = False
        self.events: list[str] = []
        self.recorded_backoffs: dict[int, int] = {}

    def claim_pending_batch(
        self,
        limit: int = 20,
        max_attempts: int = 5,
        lease_seconds: int = 300,
    ) -> list[ErpOutboxRow]:
        self.in_tx = True
        self.events.append("claim_begin")
        try:
            now = datetime.now(UTC)
            eligible = [
                r
                for r in self._rows.values()
                if r.status in {"PENDING", "FAILED", "PROCESSING"}
                and r.attempts < max_attempts
                and r.next_retry_at <= now
            ]
            eligible.sort(key=lambda r: (r.next_retry_at, r.id))
            claimed: list[ErpOutboxRow] = []
            for row in eligible[:limit]:
                updated = ErpOutboxRow(
                    id=row.id,
                    aggregate_type=row.aggregate_type,
                    aggregate_id=row.aggregate_id,
                    event_type=row.event_type,
                    idempotency_key=row.idempotency_key,
                    payload=row.payload,
                    status="PROCESSING",
                    attempts=row.attempts + 1,
                    last_error=row.last_error,
                    external_erp_ref=row.external_erp_ref,
                    next_retry_at=row.next_retry_at,
                    created_at=row.created_at,
                    sent_at=row.sent_at,
                )
                self._rows[row.id] = updated
                claimed.append(updated)
            return claimed
        finally:
            self.events.append("claim_end")
            self.in_tx = False

    def mark_sent_and_post_invoice(
        self,
        *,
        outbox_id: int,
        invoice_id: int,
        external_erp_ref: str,
        actor_id: str,
        actor_role: str,
        request_id: str | None = None,
        expected_attempts: int | None = None,
    ) -> ErpOutboxRow:
        self.in_tx = True
        self.events.append(f"mark_sent_begin:{outbox_id}")
        try:
            row = self._rows.get(outbox_id)
            if row is None:
                raise NotFoundError(
                    code="OUTBOX_NOT_FOUND",
                    message=f"Outbox record {outbox_id} not found",
                )
            if row.status != "PROCESSING" or (
                expected_attempts is not None and row.attempts != expected_attempts
            ):
                raise ConflictError(
                    code="OUTBOX_LEASE_LOST",
                    message=f"Outbox record {outbox_id} lease was lost",
                )
            updated = ErpOutboxRow(
                id=row.id,
                aggregate_type=row.aggregate_type,
                aggregate_id=invoice_id,
                event_type=row.event_type,
                idempotency_key=row.idempotency_key,
                payload=row.payload,
                status="SENT",
                attempts=row.attempts,
                last_error=None,
                external_erp_ref=external_erp_ref,
                next_retry_at=row.next_retry_at,
                created_at=row.created_at,
                sent_at=datetime.now(UTC),
            )
            self._rows[outbox_id] = updated
            return updated
        finally:
            self.events.append(f"mark_sent_end:{outbox_id}")
            self.in_tx = False

    def mark_failed_with_backoff(
        self,
        *,
        outbox_id: int,
        error_message: str,
        backoff_seconds: int,
        expected_attempts: int | None = None,
    ) -> ErpOutboxRow:
        self.in_tx = True
        self.events.append(f"mark_failed_begin:{outbox_id}")
        try:
            row = self._rows.get(outbox_id)
            if row is None:
                raise NotFoundError(
                    code="OUTBOX_NOT_FOUND",
                    message=f"Outbox record {outbox_id} not found",
                )
            if row.status != "PROCESSING" or (
                expected_attempts is not None and row.attempts != expected_attempts
            ):
                raise ConflictError(
                    code="OUTBOX_LEASE_LOST",
                    message=f"Outbox record {outbox_id} lease was lost",
                )
            self.recorded_backoffs[outbox_id] = backoff_seconds
            updated = ErpOutboxRow(
                id=row.id,
                aggregate_type=row.aggregate_type,
                aggregate_id=row.aggregate_id,
                event_type=row.event_type,
                idempotency_key=row.idempotency_key,
                payload=row.payload,
                status="FAILED",
                attempts=row.attempts,
                last_error=error_message[:500],
                external_erp_ref=row.external_erp_ref,
                next_retry_at=datetime.now(UTC) + timedelta(seconds=backoff_seconds),
                created_at=row.created_at,
                sent_at=row.sent_at,
            )
            self._rows[outbox_id] = updated
            return updated
        finally:
            self.events.append(f"mark_failed_end:{outbox_id}")
            self.in_tx = False

    def reset_for_manual_retry(
        self, outbox_id: int, *, actor_id: str, actor_role: str, request_id: str | None
    ) -> ErpOutboxRow:
        row = self._rows.get(outbox_id)
        if row is None:
            raise NotFoundError(
                code="OUTBOX_NOT_FOUND",
                message=f"Outbox record {outbox_id} not found",
            )
        if row.status != "FAILED":
            raise ConflictError(
                code="OUTBOX_NOT_RETRYABLE",
                message=f"Outbox record {outbox_id} is in status {row.status}",
            )
        updated = ErpOutboxRow(
            id=row.id,
            aggregate_type=row.aggregate_type,
            aggregate_id=row.aggregate_id,
            event_type=row.event_type,
            idempotency_key=row.idempotency_key,
            payload=row.payload,
            status="PENDING",
            attempts=0,
            last_error=None,
            external_erp_ref=row.external_erp_ref,
            next_retry_at=datetime.now(UTC),
            created_at=row.created_at,
            sent_at=row.sent_at,
        )
        self._rows[outbox_id] = updated
        return updated

    def list_outbox(
        self,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ErpOutboxRow]:
        items = list(self._rows.values())
        if status_filter is not None:
            items = [r for r in items if r.status == status_filter]
        items.sort(key=lambda r: r.id, reverse=True)
        return items[offset : offset + limit]

    def get_reconciliation_summary(self) -> ReconciliationSummary:
        if self._summary is not None:
            return self._summary
        return ReconciliationSummary(
            approved_invoices=0,
            posted_invoices=0,
            outbox_pending=0,
            outbox_processing=0,
            outbox_sent=0,
            outbox_failed=0,
            orphaned_approved_invoice_ids=[],
            in_sync=True,
        )


def _sample_outbox_row(
    outbox_id: int,
    invoice_id: int,
    *,
    status: str = "PENDING",
    attempts: int = 0,
) -> ErpOutboxRow:
    now = datetime.now(UTC) - timedelta(seconds=5)
    return ErpOutboxRow(
        id=outbox_id,
        aggregate_type="INVOICE",
        aggregate_id=invoice_id,
        event_type="INVOICE_APPROVED_FOR_ERP",
        idempotency_key=f"erp-post-invoice-{invoice_id}",
        payload={"invoice_id": invoice_id, "invoice_no": f"INV-{invoice_id}"},
        status=status,
        attempts=attempts,
        last_error=None,
        external_erp_ref=None,
        next_retry_at=now,
        created_at=now,
        sent_at=None,
    )


def test_compute_backoff_seconds_exponential_and_capped() -> None:
    assert compute_backoff_seconds(0) == 30
    assert compute_backoff_seconds(1) == 30
    assert compute_backoff_seconds(2) == 60
    assert compute_backoff_seconds(3) == 120
    assert compute_backoff_seconds(4) == 240
    assert compute_backoff_seconds(5) == 480
    assert compute_backoff_seconds(10) == 3600
    assert compute_backoff_seconds(20, base_seconds=10, max_seconds=500) == 500


def test_dispatch_invokes_erp_client_outside_db_transaction() -> None:
    repo = FakeErpOutboxRepository(
        rows=[
            _sample_outbox_row(1, 101),
            _sample_outbox_row(2, 102, attempts=1),
            _sample_outbox_row(3, 103),
        ]
    )
    delegate = SimulatedErpClient(fail_invoice_ids={102})

    class TxAssertingErpClient:
        def post_invoice(
            self,
            *,
            idempotency_key: str,
            payload: dict[str, Any],
        ) -> ErpPostResult:
            # CRITICAL: External network call must NEVER run inside a DB transaction.
            assert repo.in_tx is False
            invoice_id = int(payload["invoice_id"])
            repo.events.append(f"erp_post:{invoice_id}")
            if invoice_id == 103:
                raise RuntimeError("Socket reset by peer")
            return delegate.post_invoice(idempotency_key=idempotency_key, payload=payload)

    service = ErpIntegrationService(repo=repo, erp_client=TxAssertingErpClient())
    actor = ActorContext(actor_id="svc-erp-worker", role=ActorRole.ADMIN)

    batch = service.dispatch_pending_batch(limit=10, actor=actor, request_id="req-unit-1")

    assert batch.claimed == 3
    assert batch.sent == 1
    assert batch.failed == 2

    by_id = {item.outbox_id: item for item in batch.results}
    assert by_id[1].status == OutboxStatus.SENT
    assert by_id[1].external_erp_ref == "SAP-AP-000101"
    assert by_id[1].error is None

    assert by_id[2].status == OutboxStatus.FAILED
    assert by_id[2].attempts == 2
    assert by_id[2].error is not None
    assert repo.recorded_backoffs[2] == 60

    assert by_id[3].status == OutboxStatus.FAILED
    assert by_id[3].attempts == 1
    assert by_id[3].error is not None
    assert "RuntimeError" in by_id[3].error
    assert repo.recorded_backoffs[3] == 30

    assert repo.events == [
        "claim_begin",
        "claim_end",
        "erp_post:101",
        "mark_sent_begin:1",
        "mark_sent_end:1",
        "erp_post:102",
        "mark_failed_begin:2",
        "mark_failed_end:2",
        "erp_post:103",
        "mark_failed_begin:3",
        "mark_failed_end:3",
    ]


def test_http_erp_client_sends_idempotency_key_and_parses_ref() -> None:
    captured_headers: dict[str, str] = {}
    captured_method: str = ""
    captured_url: str = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_method, captured_url
        captured_method = request.method
        captured_url = str(request.url)
        captured_headers.update(dict(request.headers))
        return httpx.Response(200, json={"external_erp_ref": "SAP-DOC-2026-0007"})

    client = HttpErpClient(
        endpoint_url="https://erp.internal.example/api/ap/post",
        api_key="erp-bearer-token-value",
        timeout_seconds=5.0,
        transport=httpx.MockTransport(handler),
    )
    result = client.post_invoice(
        idempotency_key="erp-post-invoice-7",
        payload={"invoice_id": 7, "invoice_no": "INV-007"},
    )

    assert result.success is True
    assert result.external_ref == "SAP-DOC-2026-0007"
    assert result.error is None
    assert captured_method == "POST"
    assert captured_url == "https://erp.internal.example/api/ap/post"
    assert captured_headers.get("idempotency-key") == "erp-post-invoice-7"
    assert captured_headers.get("authorization") == "Bearer erp-bearer-token-value"


def test_http_erp_client_handles_503_and_timeout_cleanly() -> None:
    def handler_503(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"detail": "SAP maintenance window"})

    client_503 = HttpErpClient(
        endpoint_url="https://erp.internal.example/api/ap/post",
        timeout_seconds=5.0,
        transport=httpx.MockTransport(handler_503),
    )
    res_503 = client_503.post_invoice(
        idempotency_key="erp-post-invoice-8",
        payload={"invoice_id": 8},
    )
    assert res_503.success is False
    assert res_503.external_ref is None
    assert res_503.error is not None
    assert "503" in res_503.error

    def handler_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out reading ERP response", request=request)

    client_timeout = HttpErpClient(
        endpoint_url="https://erp.internal.example/api/ap/post",
        timeout_seconds=2.5,
        transport=httpx.MockTransport(handler_timeout),
    )
    res_timeout = client_timeout.post_invoice(
        idempotency_key="erp-post-invoice-9",
        payload={"invoice_id": 9},
    )
    assert res_timeout.success is False
    assert res_timeout.external_ref is None
    assert res_timeout.error is not None
    assert "timed out" in res_timeout.error.lower()


def test_reconciliation_in_sync_logic() -> None:
    healthy_repo = FakeErpOutboxRepository(
        summary=ReconciliationSummary(
            approved_invoices=1,
            posted_invoices=5,
            outbox_pending=1,
            outbox_processing=0,
            outbox_sent=5,
            outbox_failed=0,
            orphaned_approved_invoice_ids=[],
            in_sync=True,
        )
    )
    healthy = ErpIntegrationService(repo=healthy_repo).get_reconciliation_report()
    assert healthy.in_sync is True
    assert healthy.outbox_pending == 1

    failed_repo = FakeErpOutboxRepository(
        summary=ReconciliationSummary(
            approved_invoices=1,
            posted_invoices=5,
            outbox_pending=0,
            outbox_processing=0,
            outbox_sent=5,
            outbox_failed=1,
            orphaned_approved_invoice_ids=[],
            in_sync=False,
        )
    )
    failed = ErpIntegrationService(repo=failed_repo).get_reconciliation_report()
    assert failed.in_sync is False

    orphan_repo = FakeErpOutboxRepository(
        summary=ReconciliationSummary(
            approved_invoices=1,
            posted_invoices=5,
            outbox_pending=0,
            outbox_processing=0,
            outbox_sent=5,
            outbox_failed=0,
            orphaned_approved_invoice_ids=[42],
            in_sync=False,
        )
    )
    orphaned = ErpIntegrationService(repo=orphan_repo).get_reconciliation_report()
    assert orphaned.in_sync is False
    assert orphaned.orphaned_approved_invoice_ids == [42]


def test_retry_failed_item_resets_and_enforces_state_guards() -> None:
    repo = FakeErpOutboxRepository(
        rows=[
            _sample_outbox_row(10, 201, status="FAILED", attempts=3),
            _sample_outbox_row(11, 202, status="SENT", attempts=1),
        ]
    )
    service = ErpIntegrationService(repo=repo)
    actor = ActorContext(actor_id="u-erp-admin", role=ActorRole.ADMIN)

    retried = service.retry_failed_item(10, actor=actor)
    assert retried.outbox_id == 10
    assert retried.status == OutboxStatus.PENDING
    assert retried.attempts == 0

    with pytest.raises(ConflictError) as conflict_exc:
        service.retry_failed_item(11, actor=actor)
    assert conflict_exc.value.code == "OUTBOX_NOT_RETRYABLE"

    with pytest.raises(NotFoundError) as not_found_exc:
        service.retry_failed_item(999, actor=actor)
    assert not_found_exc.value.code == "OUTBOX_NOT_FOUND"


def test_stale_worker_cannot_overwrite_sent_row_back_to_failed() -> None:
    """Fencing guard: if Worker B already completed a reclaimed row as SENT,
    stale Worker A timing out later must not overwrite status back to FAILED.
    """
    repo = FakeErpOutboxRepository(rows=[_sample_outbox_row(1, 301)])

    class LeaseStealingErpClient:
        def post_invoice(
            self,
            *,
            idempotency_key: str,
            payload: dict[str, Any],
        ) -> ErpPostResult:
            # Simulate Worker B reclaiming and completing the row while Worker A was mid-flight
            current = repo._rows[1]
            repo._rows[1] = ErpOutboxRow(
                id=current.id,
                aggregate_type=current.aggregate_type,
                aggregate_id=current.aggregate_id,
                event_type=current.event_type,
                idempotency_key=current.idempotency_key,
                payload=current.payload,
                status="SENT",
                attempts=current.attempts + 1,
                last_error=None,
                external_erp_ref="SAP-AP-000301",
                next_retry_at=current.next_retry_at,
                created_at=current.created_at,
                sent_at=datetime.now(UTC),
            )
            return ErpPostResult(success=False, error="Stale Worker A timeout")

    service = ErpIntegrationService(repo=repo, erp_client=LeaseStealingErpClient())
    actor = ActorContext(actor_id="svc-erp-worker-a", role=ActorRole.ADMIN)

    batch = service.dispatch_pending_batch(limit=5, actor=actor, request_id="req-stale-a")
    assert batch.claimed == 1
    assert batch.sent == 0
    assert batch.failed == 0
    assert batch.results == []
    assert repo._rows[1].status == "SENT"
    assert repo._rows[1].external_erp_ref == "SAP-AP-000301"
