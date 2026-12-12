import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from db_support import TEST_DSN, allow_audit_purge
from finance_ai_lab.core.config import Settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.core.exceptions import ConflictError, ServiceUnavailableError
from finance_ai_lab.main import create_app
from finance_ai_lab.modules.erp_integration.client import SimulatedErpClient
from finance_ai_lab.modules.erp_integration.repository import PostgresErpOutboxRepository

N8N_KEY = "test-n8n-api-key-minimum-32-characters-long"
PORTAL_KEY = "test-portal-api-key-minimum-32-characters-long"


def _cleanup_test_invoices() -> None:
    db = Database(TEST_DSN)
    db.open()
    try:
        with db.transaction() as conn:
            conn.execute(
                """
                DELETE FROM erp_outbox
                WHERE aggregate_id IN (
                    SELECT id FROM invoices WHERE invoice_no LIKE 'INV-ERP-E2E-%'
                )
                """
            )
            allow_audit_purge(conn)
            conn.execute(
                """
                DELETE FROM approval_logs
                WHERE invoice_id IN (
                    SELECT id FROM invoices WHERE invoice_no LIKE 'INV-ERP-E2E-%'
                )
                """
            )
            conn.execute("DELETE FROM invoices WHERE invoice_no LIKE 'INV-ERP-E2E-%'")
    finally:
        db.close()


@pytest.fixture
def erp_app_client() -> Iterator[tuple[FastAPI, TestClient]]:
    probe = Database(TEST_DSN)
    try:
        probe.open()
        probe.close()
    except Exception as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")

    settings = Settings(
        _env_file=None,
        n8n_api_key=SecretStr(N8N_KEY),
        portal_api_key=SecretStr(PORTAL_KEY),
        database_url=TEST_DSN,
    )
    app = create_app(settings=settings)
    with TestClient(app) as tc:
        try:
            yield app, tc
        finally:
            app.state.erp_client_override = None
            _cleanup_test_invoices()


def _headers(
    api_key: str,
    actor_id: str | None = None,
    role: str | None = None,
    idem_key: str | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = {"X-API-Key": api_key}
    if actor_id is not None:
        headers["X-Actor-Id"] = actor_id
    if role is not None:
        headers["X-Actor-Role"] = role
    if idem_key is not None:
        headers["Idempotency-Key"] = idem_key
    return headers


def _po1_invoice_payload(suffix: str) -> dict[str, Any]:
    return {
        "invoice_no": f"INV-ERP-E2E-{suffix}",
        "vendor_tax_code": "0301234567",
        "po_number": "PO-PEB-2026-001",
        "currency": "USD",
        "exchange_rate": "25450",
        "discount_amount": "0.00",
        "vat_rate": "0.08",
        "declared_subtotal": "1000.00",
        "declared_vat": "80.00",
        "declared_total": "1080.00",
        "line_items": [
            {"description": "Steel Plate H-Beam", "quantity": "2", "unit_price": "350.00"},
            {"description": "Anchor Bolts Set", "quantity": "10", "unit_price": "30.00"},
        ],
    }


def _submit_and_approve_invoice(tc: TestClient, suffix: str) -> int:
    create_res = tc.post(
        "/api/v1/finance-ap/invoices",
        headers=_headers(PORTAL_KEY, "u-erp-maker", "MAKER", idem_key=f"idem-erp-{suffix}"),
        json=_po1_invoice_payload(suffix),
    )
    assert create_res.status_code == 201
    inv_id = int(create_res.json()["id"])

    approve_res = tc.post(
        f"/api/v1/finance-ap/invoices/{inv_id}/approve",
        headers=_headers(PORTAL_KEY, "u-erp-checker", "CHECKER"),
        json={"expected_version": 1, "note": "Approved for ERP posting"},
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["status"] == "APPROVED"
    return inv_id


def test_full_erp_dispatch_lifecycle_and_reconciliation(
    erp_app_client: tuple[FastAPI, TestClient],
) -> None:
    _app, tc = erp_app_client
    suffix = uuid.uuid4().hex[:8]
    inv_id = _submit_and_approve_invoice(tc, suffix)
    expected_ref = f"SAP-AP-{inv_id:06d}"

    dispatch_res = tc.post(
        "/api/v1/erp-integration/outbox/dispatch",
        headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
        json={"limit": 50},
    )
    assert dispatch_res.status_code == 200
    batch = dispatch_res.json()
    assert batch["claimed"] >= 1
    assert batch["sent"] >= 1
    item_matches = [r for r in batch["results"] if r["invoice_id"] == inv_id]
    assert len(item_matches) == 1
    assert item_matches[0]["status"] == "SENT"
    assert item_matches[0]["external_erp_ref"] == expected_ref
    assert item_matches[0]["error"] is None

    outbox_res = tc.get(
        "/api/v1/erp-integration/outbox?status=SENT&limit=50",
        headers=_headers(PORTAL_KEY, "u-erp-checker", "CHECKER"),
    )
    assert outbox_res.status_code == 200
    sent_rows = [r for r in outbox_res.json() if r["aggregate_id"] == inv_id]
    assert len(sent_rows) == 1
    assert sent_rows[0]["external_erp_ref"] == expected_ref
    assert sent_rows[0]["sent_at"] is not None

    detail_res = tc.get(
        f"/api/v1/finance-ap/invoices/{inv_id}",
        headers=_headers(PORTAL_KEY, "u-erp-checker", "CHECKER"),
    )
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["invoice"]["status"] == "POSTED_TO_ERP"
    posted_logs = [log for log in detail["approval_logs"] if log["action"] == "POSTED_TO_ERP"]
    assert len(posted_logs) == 1
    assert posted_logs[0]["snapshot_json"]["erp_document_no"] == expected_ref

    recon_res = tc.get(
        "/api/v1/erp-integration/reconciliation",
        headers=_headers(PORTAL_KEY, "u-erp-checker", "CHECKER"),
    )
    assert recon_res.status_code == 200
    recon = recon_res.json()
    assert recon["posted_invoices"] >= 1
    assert recon["outbox_sent"] >= 1
    assert inv_id not in recon["orphaned_approved_invoice_ids"]
    assert recon["in_sync"] is True


def test_erp_failure_backoff_and_manual_retry(
    erp_app_client: tuple[FastAPI, TestClient],
) -> None:
    app, tc = erp_app_client
    suffix = uuid.uuid4().hex[:8]
    inv_id = _submit_and_approve_invoice(tc, suffix)
    expected_ref = f"SAP-AP-{inv_id:06d}"

    app.state.erp_client_override = SimulatedErpClient(always_fail=True)
    try:
        fail_dispatch = tc.post(
            "/api/v1/erp-integration/outbox/dispatch",
            headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
        )
        assert fail_dispatch.status_code == 200
        fail_matches = [r for r in fail_dispatch.json()["results"] if r["invoice_id"] == inv_id]
        assert len(fail_matches) == 1
        outbox_id = int(fail_matches[0]["outbox_id"])
        assert fail_matches[0]["status"] == "FAILED"
        assert fail_matches[0]["attempts"] == 1
        assert fail_matches[0]["error"] is not None

        recon_fail = tc.get(
            "/api/v1/erp-integration/reconciliation",
            headers=_headers(PORTAL_KEY, "u-erp-checker", "CHECKER"),
        )
        assert recon_fail.status_code == 200
        assert recon_fail.json()["outbox_failed"] >= 1
        assert recon_fail.json()["in_sync"] is False
    finally:
        app.state.erp_client_override = None

    retry_res = tc.post(
        f"/api/v1/erp-integration/outbox/{outbox_id}/retry",
        headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
    )
    assert retry_res.status_code == 200
    assert retry_res.json() == {
        "outbox_id": outbox_id,
        "status": "PENDING",
        "attempts": 0,
    }

    ok_dispatch = tc.post(
        "/api/v1/erp-integration/outbox/dispatch",
        headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
        json={"limit": 50},
    )
    assert ok_dispatch.status_code == 200
    ok_matches = [r for r in ok_dispatch.json()["results"] if r["invoice_id"] == inv_id]
    assert len(ok_matches) == 1
    assert ok_matches[0]["status"] == "SENT"
    assert ok_matches[0]["external_erp_ref"] == expected_ref

    # Already SENT outbox item cannot be retried -> 409 OUTBOX_NOT_RETRYABLE
    retry_conflict = tc.post(
        f"/api/v1/erp-integration/outbox/{outbox_id}/retry",
        headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
    )
    assert retry_conflict.status_code == 409
    assert retry_conflict.json()["error"]["code"] == "OUTBOX_NOT_RETRYABLE"
    detail = tc.get(
        f"/api/v1/finance-ap/invoices/{inv_id}",
        headers=_headers(PORTAL_KEY, "u-erp-checker", "CHECKER"),
    )
    assert detail.status_code == 200, detail.text
    retry_logs = [
        row for row in detail.json()["approval_logs"] if row["action"] == "ERP_OUTBOX_RETRIED"
    ]
    assert len(retry_logs) == 1
    audit = retry_logs[0]
    assert audit["actor_id"] == "u-erp-admin"
    assert audit["actor_role"] == "ADMIN"
    assert audit["request_id"] == retry_res.headers["X-Request-ID"]
    assert (audit["from_status"], audit["to_status"]) == ("FAILED", "PENDING")
    assert audit["snapshot_json"] == {
        "outbox_id": outbox_id,
        "previous_outbox_attempts": 1,
        "outbox_attempts": 0,
    }


def test_stale_processing_outbox_reclaimed_after_worker_crash(
    erp_app_client: tuple[FastAPI, TestClient],
) -> None:
    """Simulates a worker dying mid-flight in PROCESSING and verifies lease-expiry reclaim."""
    _app, tc = erp_app_client
    suffix = uuid.uuid4().hex[:8]
    inv_id = _submit_and_approve_invoice(tc, suffix)
    expected_ref = f"SAP-AP-{inv_id:06d}"

    # Force outbox row into PROCESSING with an expired visibility-timeout lease
    db = Database(TEST_DSN)
    db.open()
    try:
        with db.transaction() as conn:
            conn.execute(
                """
                UPDATE erp_outbox
                SET status = 'PROCESSING',
                    attempts = 1,
                    next_retry_at = NOW() - INTERVAL '10 seconds'
                WHERE aggregate_id = %s
                """,
                (inv_id,),
            )
    finally:
        db.close()

    dispatch_res = tc.post(
        "/api/v1/erp-integration/outbox/dispatch",
        headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
        json={"limit": 50},
    )
    assert dispatch_res.status_code == 200
    matches = [r for r in dispatch_res.json()["results"] if r["invoice_id"] == inv_id]
    assert len(matches) == 1
    assert matches[0]["status"] == "SENT"
    assert matches[0]["external_erp_ref"] == expected_ref
    assert matches[0]["attempts"] == 2


def test_stale_processing_on_final_attempt_becomes_failed_and_retryable(
    erp_app_client: tuple[FastAPI, TestClient],
) -> None:
    """Regression: a worker that dies on the last attempt must not leave the row stuck.

    Before the fix the row stayed PROCESSING forever (claim skips attempts >= max_attempts),
    was invisible to reconciliation and could not be retried (retry only accepts FAILED).
    Assertions target this row only, because reconciliation counters are database-wide.
    """
    _app, tc = erp_app_client
    suffix = uuid.uuid4().hex[:8]
    inv_id = _submit_and_approve_invoice(tc, suffix)
    expected_ref = f"SAP-AP-{inv_id:06d}"

    db = Database(TEST_DSN)
    db.open()
    try:
        with db.transaction() as conn:
            row = conn.execute(
                """
                UPDATE erp_outbox
                SET status = 'PROCESSING',
                    attempts = 5,
                    next_retry_at = NOW() - INTERVAL '10 seconds'
                WHERE aggregate_id = %s
                RETURNING id
                """,
                (inv_id,),
            ).fetchone()
            assert row is not None
            outbox_id = int(row["id"])

        dispatch_res = tc.post(
            "/api/v1/erp-integration/outbox/dispatch",
            headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
            json={"limit": 50},
        )
        assert dispatch_res.status_code == 200
        # Final attempt already spent: the row must not be sent again automatically.
        assert all(r["invoice_id"] != inv_id for r in dispatch_res.json()["results"])

        with db.connection() as conn:
            current = conn.execute(
                "SELECT status, attempts, last_error FROM erp_outbox WHERE id = %s",
                (outbox_id,),
            ).fetchone()
        assert current is not None
        assert current["status"] == "FAILED"
        assert current["attempts"] == 5
        assert "ERP outcome unknown" in str(current["last_error"])
    finally:
        db.close()

    retry_res = tc.post(
        f"/api/v1/erp-integration/outbox/{outbox_id}/retry",
        headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
    )
    assert retry_res.status_code == 200
    assert retry_res.json() == {"outbox_id": outbox_id, "status": "PENDING", "attempts": 0}

    ok_dispatch = tc.post(
        "/api/v1/erp-integration/outbox/dispatch",
        headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
        json={"limit": 50},
    )
    assert ok_dispatch.status_code == 200
    ok_matches = [r for r in ok_dispatch.json()["results"] if r["invoice_id"] == inv_id]
    assert len(ok_matches) == 1
    assert ok_matches[0]["status"] == "SENT"
    assert ok_matches[0]["external_erp_ref"] == expected_ref


def test_dispatch_endpoint_honours_erp_outbox_max_attempts_setting(
    erp_app_client: tuple[FastAPI, TestClient],
) -> None:
    """Regression: the API must use the same retry limit as the worker (one setting).

    With ERP_OUTBOX_MAX_ATTEMPTS=2 an expired PROCESSING row on attempt 2 is final and must
    become FAILED. A hard-coded limit of 5 would reclaim and SEND it instead.
    """
    _default_app, seed_tc = erp_app_client
    suffix = uuid.uuid4().hex[:8]
    inv_id = _submit_and_approve_invoice(seed_tc, suffix)

    settings = Settings(
        _env_file=None,
        n8n_api_key=SecretStr(N8N_KEY),
        portal_api_key=SecretStr(PORTAL_KEY),
        database_url=TEST_DSN,
        erp_outbox_max_attempts=2,
    )
    db = Database(TEST_DSN)
    db.open()
    try:
        with db.transaction() as conn:
            row = conn.execute(
                """
                UPDATE erp_outbox
                SET status = 'PROCESSING',
                    attempts = 2,
                    next_retry_at = NOW() - INTERVAL '10 seconds'
                WHERE aggregate_id = %s
                RETURNING id
                """,
                (inv_id,),
            ).fetchone()
            assert row is not None
            outbox_id = int(row["id"])

        with TestClient(create_app(settings=settings)) as tc:
            dispatch_res = tc.post(
                "/api/v1/erp-integration/outbox/dispatch",
                headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
                json={"limit": 50},
            )
        assert dispatch_res.status_code == 200
        assert all(r["invoice_id"] != inv_id for r in dispatch_res.json()["results"])

        with db.connection() as conn:
            current = conn.execute(
                "SELECT status, attempts FROM erp_outbox WHERE id = %s",
                (outbox_id,),
            ).fetchone()
        assert current is not None
        assert current["status"] == "FAILED"
        assert current["attempts"] == 2
    finally:
        db.close()


def test_reconciliation_flags_processing_row_with_expired_lease(
    erp_app_client: tuple[FastAPI, TestClient],
) -> None:
    """Regression: with no worker running, a PROCESSING row whose lease expired is owned by
    nobody, so reconciliation must list its invoice instead of reporting in_sync.
    """
    _app, tc = erp_app_client
    suffix = uuid.uuid4().hex[:8]
    inv_id = _submit_and_approve_invoice(tc, suffix)

    db = Database(TEST_DSN)
    db.open()
    try:
        with db.transaction() as conn:
            conn.execute(
                """
                UPDATE erp_outbox
                SET status = 'PROCESSING',
                    attempts = 1,
                    next_retry_at = NOW() - INTERVAL '10 seconds'
                WHERE aggregate_id = %s
                """,
                (inv_id,),
            )
    finally:
        db.close()

    recon = tc.get(
        "/api/v1/erp-integration/reconciliation",
        headers=_headers(PORTAL_KEY, "u-erp-checker", "CHECKER"),
    )
    assert recon.status_code == 200
    assert inv_id in recon.json()["orphaned_approved_invoice_ids"]
    assert recon.json()["in_sync"] is False

    # A worker that reclaims the row clears the flag again.
    dispatch_res = tc.post(
        "/api/v1/erp-integration/outbox/dispatch",
        headers=_headers(PORTAL_KEY, "u-erp-admin", "ADMIN"),
        json={"limit": 50},
    )
    assert dispatch_res.status_code == 200
    recon_after = tc.get(
        "/api/v1/erp-integration/reconciliation",
        headers=_headers(PORTAL_KEY, "u-erp-checker", "CHECKER"),
    )
    assert inv_id not in recon_after.json()["orphaned_approved_invoice_ids"]


def test_erp_integration_rbac(erp_app_client: tuple[FastAPI, TestClient]) -> None:
    _app, tc = erp_app_client
    n8n_hdrs = _headers(N8N_KEY)
    maker_hdrs = _headers(PORTAL_KEY, "u-maker-01", "MAKER")
    checker_hdrs = _headers(PORTAL_KEY, "u-checker-01", "CHECKER")

    for hdrs in (n8n_hdrs, maker_hdrs):
        r_outbox = tc.get("/api/v1/erp-integration/outbox", headers=hdrs)
        assert r_outbox.status_code == 403
        assert r_outbox.json()["error"]["code"] == "FORBIDDEN_ROLE"

        r_recon = tc.get("/api/v1/erp-integration/reconciliation", headers=hdrs)
        assert r_recon.status_code == 403
        assert r_recon.json()["error"]["code"] == "FORBIDDEN_ROLE"

    r_checker_recon = tc.get("/api/v1/erp-integration/reconciliation", headers=checker_hdrs)
    assert r_checker_recon.status_code == 200

    r_checker_dispatch = tc.post("/api/v1/erp-integration/outbox/dispatch", headers=checker_hdrs)
    assert r_checker_dispatch.status_code == 403
    assert r_checker_dispatch.json()["error"]["code"] == "FORBIDDEN_ROLE"

    r_checker_retry = tc.post("/api/v1/erp-integration/outbox/1/retry", headers=checker_hdrs)
    assert r_checker_retry.status_code == 403
    assert r_checker_retry.json()["error"]["code"] == "FORBIDDEN_ROLE"


def test_invalid_status_filter_returns_422(erp_app_client: tuple[FastAPI, TestClient]) -> None:
    _app, tc = erp_app_client
    res = tc.get(
        "/api/v1/erp-integration/outbox?status=BOGUS",
        headers=_headers(PORTAL_KEY, "u-checker-01", "CHECKER"),
    )
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "VALIDATION_ERROR"


def test_erp_endpoints_without_database_url_return_503() -> None:
    settings = Settings(
        _env_file=None,
        app_env="test",
        n8n_api_key=SecretStr(N8N_KEY),
        portal_api_key=SecretStr(PORTAL_KEY),
        database_url=None,
    )
    tc = TestClient(create_app(settings=settings))
    admin_hdrs = _headers(PORTAL_KEY, "u-admin-01", "ADMIN")

    for method, path in (
        ("GET", "/api/v1/erp-integration/outbox"),
        ("GET", "/api/v1/erp-integration/reconciliation"),
        ("POST", "/api/v1/erp-integration/outbox/dispatch"),
        ("POST", "/api/v1/erp-integration/outbox/1/retry"),
    ):
        res = tc.request(method, path, headers=admin_hdrs)
        assert res.status_code == 503
        assert res.json()["error"]["code"] == "DATABASE_NOT_CONFIGURED"


def test_postgres_outbox_fencing_blocks_stale_worker_overwrite(
    erp_app_client: tuple[FastAPI, TestClient],
) -> None:
    """Real PostgreSQL fencing check: stale Worker A cannot overwrite a SENT outbox row."""
    _app, tc = erp_app_client
    suffix = uuid.uuid4().hex[:8]
    inv_id = _submit_and_approve_invoice(tc, suffix)

    db = Database(TEST_DSN)
    db.open()
    try:
        repo = PostgresErpOutboxRepository(db)
        claimed = [r for r in repo.claim_pending_batch(limit=50) if r.aggregate_id == inv_id]
        assert len(claimed) == 1
        row = claimed[0]
        assert row.attempts == 1

        # Worker B finishes first
        repo.mark_sent_and_post_invoice(
            outbox_id=row.id,
            invoice_id=inv_id,
            external_erp_ref=f"SAP-AP-{inv_id:06d}",
            actor_id="svc-worker-b",
            actor_role="ADMIN",
            expected_attempts=1,
        )

        # Stale Worker A times out and tries to mark FAILED with stale attempts=1
        with pytest.raises(ConflictError) as exc_info:
            repo.mark_failed_with_backoff(
                outbox_id=row.id,
                error_message="Stale worker timeout",
                backoff_seconds=30,
                expected_attempts=1,
            )
        assert exc_info.value.code == "OUTBOX_LEASE_LOST"

        # Confirm row remained SENT in PostgreSQL
        after = [r for r in repo.list_outbox(status_filter="SENT", limit=50) if r.id == row.id]
        assert len(after) == 1
        assert after[0].status == "SENT"
    finally:
        db.close()


def test_fencing_blocks_stale_worker_while_new_owner_is_still_processing(
    erp_app_client: tuple[FastAPI, TestClient],
) -> None:
    """Worker A's lease expired and worker B re-claimed the row (attempts=2, still PROCESSING).
    A finishing late must not mark it SENT or FAILED: only `attempts` tells A and B apart,
    because the status is PROCESSING for both.
    """
    _app, tc = erp_app_client
    suffix = uuid.uuid4().hex[:8]
    inv_id = _submit_and_approve_invoice(tc, suffix)

    db = Database(TEST_DSN)
    db.open()
    try:
        repo = PostgresErpOutboxRepository(db)
        row_a = next(r for r in repo.claim_pending_batch(limit=50) if r.aggregate_id == inv_id)
        assert row_a.attempts == 1
        with db.transaction() as conn:
            conn.execute(
                "UPDATE erp_outbox SET next_retry_at = NOW() - INTERVAL '1 second' WHERE id = %s",
                (row_a.id,),
            )
        row_b = next(r for r in repo.claim_pending_batch(limit=50) if r.id == row_a.id)
        assert row_b.attempts == 2

        with pytest.raises(ConflictError) as sent_exc:
            repo.mark_sent_and_post_invoice(
                outbox_id=row_a.id,
                invoice_id=inv_id,
                external_erp_ref="SAP-AP-STALE",
                actor_id="svc-worker-a",
                actor_role="ADMIN",
                expected_attempts=1,
            )
        assert sent_exc.value.code == "OUTBOX_LEASE_LOST"
        with pytest.raises(ConflictError) as failed_exc:
            repo.mark_failed_with_backoff(
                outbox_id=row_a.id,
                error_message="Stale worker timeout",
                backoff_seconds=30,
                expected_attempts=1,
            )
        assert failed_exc.value.code == "OUTBOX_LEASE_LOST"

        with db.connection() as conn:
            state = conn.execute(
                "SELECT status, attempts, external_erp_ref FROM erp_outbox WHERE id = %s",
                (row_a.id,),
            ).fetchone()
        assert state is not None
        assert (state["status"], state["attempts"], state["external_erp_ref"]) == (
            "PROCESSING",
            2,
            None,
        )

        repo.mark_sent_and_post_invoice(
            outbox_id=row_b.id,
            invoice_id=inv_id,
            external_erp_ref=f"SAP-AP-{inv_id:06d}",
            actor_id="svc-worker-b",
            actor_role="ADMIN",
            expected_attempts=2,
        )
    finally:
        db.close()


def test_postgres_statement_timeout_maps_to_503_service_unavailable() -> None:
    """Verifies Database sets parameterized statement_timeout and maps QueryCanceled -> 503."""
    probe = Database(TEST_DSN, statement_timeout_ms=100, min_size=1, max_size=2)
    try:
        probe.open()
    except Exception as exc:
        pytest.skip(f"Local Postgres container not reachable: {exc}")

    try:
        with pytest.raises(ServiceUnavailableError) as exc_info, probe.transaction() as conn:
            conn.execute("SELECT pg_sleep(0.5)")
        assert exc_info.value.code == "DB_STATEMENT_TIMEOUT"
        assert exc_info.value.http_status == 503
    finally:
        probe.close()
