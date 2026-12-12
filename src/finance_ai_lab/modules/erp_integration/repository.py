from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from psycopg.types.json import Jsonb

from finance_ai_lab.core.db import Database
from finance_ai_lab.core.exceptions import ConflictError, NotFoundError

FINAL_ATTEMPT_LEASE_EXPIRED_ERROR = (
    "Lease expired on final attempt (worker likely crashed). ERP outcome unknown: "
    "check the ERP for this idempotency_key before manual retry."
)


@dataclass(frozen=True, slots=True)
class ErpOutboxRow:
    id: int
    aggregate_type: str
    aggregate_id: int
    event_type: str
    idempotency_key: str
    payload: dict[str, Any]
    status: str
    attempts: int
    last_error: str | None
    external_erp_ref: str | None
    next_retry_at: datetime
    created_at: datetime
    sent_at: datetime | None


@dataclass(frozen=True, slots=True)
class ReconciliationSummary:
    approved_invoices: int
    posted_invoices: int
    outbox_pending: int
    outbox_processing: int
    outbox_sent: int
    outbox_failed: int
    orphaned_approved_invoice_ids: list[int]
    in_sync: bool


class ErpOutboxRepository(Protocol):
    """Persistence contract for transactional ERP outbox claiming, posting, and reconciliation."""

    def claim_pending_batch(
        self,
        limit: int = 20,
        max_attempts: int = 5,
        lease_seconds: int = 300,
    ) -> list[ErpOutboxRow]: ...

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
    ) -> ErpOutboxRow: ...

    def mark_failed_with_backoff(
        self,
        *,
        outbox_id: int,
        error_message: str,
        backoff_seconds: int,
        expected_attempts: int | None = None,
    ) -> ErpOutboxRow: ...

    def reset_for_manual_retry(
        self, outbox_id: int, *, actor_id: str, actor_role: str, request_id: str | None
    ) -> ErpOutboxRow: ...

    def list_outbox(
        self,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ErpOutboxRow]: ...

    def get_reconciliation_summary(self) -> ReconciliationSummary: ...


def _row_to_outbox(row: dict[str, Any]) -> ErpOutboxRow:
    raw_ref = row.get("external_erp_ref")
    return ErpOutboxRow(
        id=int(row["id"]),
        aggregate_type=str(row["aggregate_type"]),
        aggregate_id=int(row["aggregate_id"]),
        event_type=str(row["event_type"]),
        idempotency_key=str(row["idempotency_key"]),
        payload=dict(row["payload"]),
        status=str(row["status"]),
        attempts=int(row["attempts"]),
        last_error=str(row["last_error"]) if row["last_error"] is not None else None,
        external_erp_ref=str(raw_ref) if raw_ref is not None else None,
        next_retry_at=row["next_retry_at"],
        created_at=row["created_at"],
        sent_at=row["sent_at"],
    )


class PostgresErpOutboxRepository:
    """PostgreSQL implementation using FOR UPDATE SKIP LOCKED and short atomic transactions."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def claim_pending_batch(
        self,
        limit: int = 20,
        max_attempts: int = 5,
        lease_seconds: int = 300,
    ) -> list[ErpOutboxRow]:
        """Claims eligible rows with a visibility-timeout lease (`next_retry_at`).

        If a worker crashes mid-flight while a row is in PROCESSING, once its lease
        expires (`next_retry_at <= NOW()`), another worker safely reclaims it.

        A row whose lease expired on its final attempt can no longer be reclaimed, so it is
        moved to FAILED first: reconciliation then reports it and an admin can retry it.
        The ERP may already have accepted that last call, hence the "outcome unknown" note.
        """
        expire_final_attempt_sql = """
            UPDATE erp_outbox
            SET status = 'FAILED',
                last_error = %s
            WHERE status = 'PROCESSING'
              AND attempts >= %s
              AND next_retry_at <= NOW()
        """
        sql = """
            WITH claimed AS (
                SELECT id
                FROM erp_outbox
                WHERE status IN ('PENDING', 'FAILED', 'PROCESSING')
                  AND attempts < %s
                  AND next_retry_at <= NOW()
                ORDER BY next_retry_at ASC, id ASC
                FOR UPDATE SKIP LOCKED
                LIMIT %s
            )
            UPDATE erp_outbox AS eo
            SET status = 'PROCESSING',
                attempts = eo.attempts + 1,
                next_retry_at = NOW() + (%s * INTERVAL '1 second')
            FROM claimed
            WHERE eo.id = claimed.id
            RETURNING eo.*
        """
        with self._db.transaction() as conn:
            conn.execute(
                expire_final_attempt_sql, (FINAL_ATTEMPT_LEASE_EXPIRED_ERROR, max_attempts)
            )
            rows = conn.execute(sql, (max_attempts, limit, lease_seconds)).fetchall()
        claimed_rows = [_row_to_outbox(r) for r in rows]
        claimed_rows.sort(key=lambda r: (r.next_retry_at, r.id))
        return claimed_rows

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
        with self._db.transaction() as conn:
            if expected_attempts is not None:
                outbox_row = conn.execute(
                    """
                    UPDATE erp_outbox
                    SET status = 'SENT',
                        external_erp_ref = %s,
                        last_error = NULL,
                        sent_at = NOW()
                    WHERE id = %s
                      AND status = 'PROCESSING'
                      AND attempts = %s
                    RETURNING *
                    """,
                    (external_erp_ref, outbox_id, expected_attempts),
                ).fetchone()
            else:
                outbox_row = conn.execute(
                    """
                    UPDATE erp_outbox
                    SET status = 'SENT',
                        external_erp_ref = %s,
                        last_error = NULL,
                        sent_at = NOW()
                    WHERE id = %s
                      AND status = 'PROCESSING'
                    RETURNING *
                    """,
                    (external_erp_ref, outbox_id),
                ).fetchone()
            if outbox_row is None:
                existing = conn.execute(
                    "SELECT status, attempts FROM erp_outbox WHERE id = %s",
                    (outbox_id,),
                ).fetchone()
                if existing is None:
                    raise NotFoundError(
                        code="OUTBOX_NOT_FOUND",
                        message=f"Outbox record {outbox_id} not found",
                    )
                raise ConflictError(
                    code="OUTBOX_LEASE_LOST",
                    message=(
                        f"Outbox record {outbox_id} lease was lost "
                        f"(current status={existing['status']}, attempts={existing['attempts']})"
                    ),
                )

            invoice_row = conn.execute(
                """
                UPDATE invoices
                SET status = 'POSTED_TO_ERP',
                    erp_document_no = %s,
                    version = version + 1,
                    updated_at = NOW()
                WHERE id = %s
                  AND status = 'APPROVED'
                RETURNING *
                """,
                (external_erp_ref, invoice_id),
            ).fetchone()

            if invoice_row is not None:
                snapshot: dict[str, Any] = {
                    "invoice_id": int(invoice_row["id"]),
                    "invoice_no": str(invoice_row["invoice_no"]),
                    "vendor_tax_code": str(invoice_row["vendor_tax_code"]),
                    "po_number": invoice_row["po_number"],
                    "currency": str(invoice_row["currency"]),
                    "computed_total": str(invoice_row["computed_total"]),
                    "base_total_vnd": str(invoice_row["base_total_vnd"]),
                    "match_status": str(invoice_row["match_status"]),
                    "status": str(invoice_row["status"]),
                    "version": int(invoice_row["version"]),
                    "erp_document_no": external_erp_ref,
                }
                conn.execute(
                    """
                    INSERT INTO approval_logs (
                        invoice_id, action, actor_id, actor_role,
                        from_status, to_status, request_id, note, snapshot_json
                    ) VALUES (
                        %s, 'POSTED_TO_ERP', %s, %s,
                        'APPROVED', 'POSTED_TO_ERP', %s, %s, %s
                    )
                    """,
                    (
                        invoice_id,
                        actor_id,
                        actor_role,
                        request_id,
                        f"Posted to ERP: {external_erp_ref}",
                        Jsonb(snapshot),
                    ),
                )

            return _row_to_outbox(outbox_row)

    def mark_failed_with_backoff(
        self,
        *,
        outbox_id: int,
        error_message: str,
        backoff_seconds: int,
        expected_attempts: int | None = None,
    ) -> ErpOutboxRow:
        truncated_error = error_message[:500]
        with self._db.transaction() as conn:
            if expected_attempts is not None:
                row = conn.execute(
                    """
                    UPDATE erp_outbox
                    SET status = 'FAILED',
                        last_error = %s,
                        next_retry_at = NOW() + (%s * INTERVAL '1 second')
                    WHERE id = %s
                      AND status = 'PROCESSING'
                      AND attempts = %s
                    RETURNING *
                    """,
                    (truncated_error, backoff_seconds, outbox_id, expected_attempts),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    UPDATE erp_outbox
                    SET status = 'FAILED',
                        last_error = %s,
                        next_retry_at = NOW() + (%s * INTERVAL '1 second')
                    WHERE id = %s
                      AND status = 'PROCESSING'
                    RETURNING *
                    """,
                    (truncated_error, backoff_seconds, outbox_id),
                ).fetchone()
            if row is None:
                existing = conn.execute(
                    "SELECT status, attempts FROM erp_outbox WHERE id = %s",
                    (outbox_id,),
                ).fetchone()
                if existing is None:
                    raise NotFoundError(
                        code="OUTBOX_NOT_FOUND",
                        message=f"Outbox record {outbox_id} not found",
                    )
                raise ConflictError(
                    code="OUTBOX_LEASE_LOST",
                    message=(
                        f"Outbox record {outbox_id} lease was lost "
                        f"(current status={existing['status']}, attempts={existing['attempts']})"
                    ),
                )
            return _row_to_outbox(row)

    def reset_for_manual_retry(
        self, outbox_id: int, *, actor_id: str, actor_role: str, request_id: str | None
    ) -> ErpOutboxRow:
        with self._db.transaction() as conn:
            current = conn.execute(
                "SELECT * FROM erp_outbox WHERE id = %s FOR UPDATE",
                (outbox_id,),
            ).fetchone()
            if current is None:
                raise NotFoundError(
                    code="OUTBOX_NOT_FOUND",
                    message=f"Outbox record {outbox_id} not found",
                )
            current_status = str(current["status"])
            if current_status != "FAILED":
                raise ConflictError(
                    code="OUTBOX_NOT_RETRYABLE",
                    message=(
                        f"Outbox record {outbox_id} is in status {current_status} "
                        "and can only be manually retried from FAILED"
                    ),
                )

            updated = conn.execute(
                """
                UPDATE erp_outbox
                SET status = 'PENDING',
                    attempts = 0,
                    last_error = NULL,
                    next_retry_at = NOW()
                WHERE id = %s
                RETURNING *
                """,
                (outbox_id,),
            ).fetchone()
            if updated is None:
                raise NotFoundError(
                    code="OUTBOX_NOT_FOUND",
                    message=f"Outbox record {outbox_id} not found",
                )
            conn.execute(
                """
                INSERT INTO approval_logs (
                    invoice_id, action, actor_id, actor_role,
                    from_status, to_status, request_id, snapshot_json
                ) VALUES (%s, 'ERP_OUTBOX_RETRIED', %s, %s, 'FAILED', 'PENDING', %s, %s)
                """,
                (
                    updated["aggregate_id"],
                    actor_id,
                    actor_role,
                    request_id,
                    Jsonb(
                        {
                            "outbox_id": outbox_id,
                            "previous_outbox_attempts": current["attempts"],
                            "outbox_attempts": updated["attempts"],
                        }
                    ),
                ),
            )
            return _row_to_outbox(updated)

    def list_outbox(
        self,
        *,
        status_filter: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[ErpOutboxRow]:
        with self._db.connection() as conn:
            if status_filter is not None:
                rows = conn.execute(
                    """
                    SELECT *
                    FROM erp_outbox
                    WHERE status = %s
                    ORDER BY id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (status_filter, limit, offset),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT *
                    FROM erp_outbox
                    ORDER BY id DESC
                    LIMIT %s OFFSET %s
                    """,
                    (limit, offset),
                ).fetchall()
        return [_row_to_outbox(r) for r in rows]

    def get_reconciliation_summary(self) -> ReconciliationSummary:
        with self._db.connection() as conn:
            inv_counts = conn.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE status = 'APPROVED') AS approved_invoices,
                    COUNT(*) FILTER (WHERE status = 'POSTED_TO_ERP') AS posted_invoices
                FROM invoices
                """
            ).fetchone()
            outbox_counts = conn.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE status = 'PENDING') AS outbox_pending,
                    COUNT(*) FILTER (WHERE status = 'PROCESSING') AS outbox_processing,
                    COUNT(*) FILTER (WHERE status = 'SENT') AS outbox_sent,
                    COUNT(*) FILTER (WHERE status = 'FAILED') AS outbox_failed
                FROM erp_outbox
                """
            ).fetchone()
            orphan_rows = conn.execute(
                """
                SELECT i.id
                FROM invoices i
                WHERE i.status = 'APPROVED'
                  AND (
                      NOT EXISTS (
                          SELECT 1
                          FROM erp_outbox eo
                          WHERE eo.aggregate_type = 'INVOICE'
                            AND eo.aggregate_id = i.id
                      )
                      OR EXISTS (
                          SELECT 1
                          FROM erp_outbox eo
                          WHERE eo.aggregate_type = 'INVOICE'
                            AND eo.aggregate_id = i.id
                            AND eo.status = 'SENT'
                      )
                      -- PROCESSING with an expired lease: no live worker owns the row.
                      OR EXISTS (
                          SELECT 1
                          FROM erp_outbox eo
                          WHERE eo.aggregate_type = 'INVOICE'
                            AND eo.aggregate_id = i.id
                            AND eo.status = 'PROCESSING'
                            AND eo.next_retry_at <= NOW()
                      )
                  )
                ORDER BY i.id ASC
                """
            ).fetchall()

        approved_invoices = int(inv_counts["approved_invoices"]) if inv_counts else 0
        posted_invoices = int(inv_counts["posted_invoices"]) if inv_counts else 0
        outbox_pending = int(outbox_counts["outbox_pending"]) if outbox_counts else 0
        outbox_processing = int(outbox_counts["outbox_processing"]) if outbox_counts else 0
        outbox_sent = int(outbox_counts["outbox_sent"]) if outbox_counts else 0
        outbox_failed = int(outbox_counts["outbox_failed"]) if outbox_counts else 0
        orphaned_ids = [int(r["id"]) for r in orphan_rows]

        return ReconciliationSummary(
            approved_invoices=approved_invoices,
            posted_invoices=posted_invoices,
            outbox_pending=outbox_pending,
            outbox_processing=outbox_processing,
            outbox_sent=outbox_sent,
            outbox_failed=outbox_failed,
            orphaned_approved_invoice_ids=orphaned_ids,
            in_sync=(outbox_failed == 0 and len(orphaned_ids) == 0),
        )
