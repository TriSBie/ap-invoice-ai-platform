import threading
import time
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
        # Concurrent dispatch posts several rows at once; a bare bool/list would race.
        # State and the event log use separate locks so recording an event never
        # waits on a row mutation (and the other way around).
        self._lock = threading.Lock()
        self._event_lock = threading.Lock()
        self._tx_depth = 0
        self.events: list[str] = []
        self.recorded_backoffs: dict[int, int] = {}

    @property
    def in_tx(self) -> bool:
        with self._event_lock:
            return self._tx_depth > 0

    def _enter_tx(self, event: str) -> None:
        with self._event_lock:
            self._tx_depth += 1
            self.events.append(event)

    def _leave_tx(self, event: str) -> None:
        with self._event_lock:
            self.events.append(event)
            self._tx_depth -= 1

    def claim_pending_batch(
        self,
        limit: int = 20,
        max_attempts: int = 5,
        lease_seconds: int = 300,
    ) -> list[ErpOutboxRow]:
        self._enter_tx("claim_begin")
        try:
            with self._lock:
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
            self._leave_tx("claim_end")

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
        self._enter_tx(f"mark_sent_begin:{outbox_id}")
        try:
            with self._lock:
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
            self._leave_tx(f"mark_sent_end:{outbox_id}")

    def mark_failed_with_backoff(
        self,
        *,
        outbox_id: int,
        error_message: str,
        backoff_seconds: int,
        expected_attempts: int | None = None,
    ) -> ErpOutboxRow:
        self._enter_tx(f"mark_failed_begin:{outbox_id}")
        try:
            with self._lock:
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
            self._leave_tx(f"mark_failed_end:{outbox_id}")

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
            # Simulate Worker B reclaiming and completing the row while Worker A was mid-flight.
            # Goes through the same lock the fake uses for its own mutations.
            with repo._lock:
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


def test_dispatch_pending_batch_concurrency_is_bounded_and_preserves_claim_order() -> None:
    repo = FakeErpOutboxRepository(
        rows=[_sample_outbox_row(outbox_id, 100 + outbox_id) for outbox_id in range(1, 7)]
    )

    class SlowErpClient:
        """Slow ERP client tracking how many calls are in flight at once."""

        def __init__(self) -> None:
            self._lock = threading.Lock()
            self._current = 0
            self.max_concurrent = 0

        def post_invoice(
            self,
            *,
            idempotency_key: str,
            payload: dict[str, Any],
        ) -> ErpPostResult:
            invoice_id = int(payload["invoice_id"])
            with self._lock:
                self._current += 1
                self.max_concurrent = max(self.max_concurrent, self._current)
            try:
                # Earlier-claimed rows sleep longest, so completion order differs
                # from claim order; results must still follow claim order.
                time.sleep(0.05 * (107 - invoice_id))
                return ErpPostResult(success=True, external_ref=f"SAP-AP-{invoice_id:06d}")
            finally:
                with self._lock:
                    self._current -= 1

    slow_client = SlowErpClient()
    service = ErpIntegrationService(repo=repo, erp_client=slow_client)
    actor = ActorContext(actor_id="svc-erp-worker", role=ActorRole.ADMIN)

    batch = service.dispatch_pending_batch(limit=10, actor=actor, concurrency=3)

    assert 1 < slow_client.max_concurrent <= 3
    assert batch.claimed == 6
    assert batch.sent == 6
    assert batch.failed == 0
    assert [result.outbox_id for result in batch.results] == [1, 2, 3, 4, 5, 6]
    assert [result.invoice_id for result in batch.results] == [101, 102, 103, 104, 105, 106]


def test_dispatch_pending_batch_one_failure_does_not_drop_sibling_rows() -> None:
    """A failing ERP post must not cancel the other rows already claimed in the same batch."""
    repo = FakeErpOutboxRepository(
        rows=[_sample_outbox_row(outbox_id, 100 + outbox_id) for outbox_id in range(1, 5)]
    )
    failing_invoice_id = 102

    class MixedErpClient:
        def post_invoice(
            self,
            *,
            idempotency_key: str,
            payload: dict[str, Any],
        ) -> ErpPostResult:
            invoice_id = int(payload["invoice_id"])
            if invoice_id == failing_invoice_id:
                return ErpPostResult(success=False, error="ERP rejected invoice 102")
            return ErpPostResult(success=True, external_ref=f"SAP-AP-{invoice_id:06d}")

    service = ErpIntegrationService(repo=repo, erp_client=MixedErpClient())
    actor = ActorContext(actor_id="svc-erp-worker", role=ActorRole.ADMIN)

    batch = service.dispatch_pending_batch(limit=10, actor=actor, concurrency=3)

    assert batch.claimed == 4
    assert batch.sent == 3
    assert batch.failed == 1
    assert [result.outbox_id for result in batch.results] == [1, 2, 3, 4]
    failed = next(result for result in batch.results if result.outbox_id == 2)
    assert failed.status == OutboxStatus.FAILED
    assert failed.error == "ERP rejected invoice 102"
    assert repo.recorded_backoffs[2] == compute_backoff_seconds(1)
    assert {result.status for result in batch.results if result.outbox_id != 2} == {
        OutboxStatus.SENT
    }


def test_dispatch_pending_batch_rejects_invalid_concurrency() -> None:
    repo = FakeErpOutboxRepository(rows=[_sample_outbox_row(1, 101)])
    service = ErpIntegrationService(repo=repo)
    actor = ActorContext(actor_id="svc-erp-worker", role=ActorRole.ADMIN)

    with pytest.raises(ValueError, match="concurrency"):
        service.dispatch_pending_batch(limit=10, actor=actor, concurrency=0)
    assert repo.events == []
