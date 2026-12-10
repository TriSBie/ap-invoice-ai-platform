from dataclasses import dataclass
from types import TracebackType
from typing import Any, Protocol

import httpx


@dataclass(frozen=True, slots=True)
class ErpPostResult:
    success: bool
    external_ref: str | None = None
    error: str | None = None


class ErpClient(Protocol):
    """Outbound ERP/SAP posting boundary — invoked strictly outside DB transactions."""

    def post_invoice(
        self,
        *,
        idempotency_key: str,
        payload: dict[str, Any],
    ) -> ErpPostResult: ...


class SimulatedErpClient:
    """Deterministic idempotent SAP/ERP adapter for local dev, demos, and fault-injection tests."""

    def __init__(
        self,
        *,
        fail_invoice_ids: set[int] | None = None,
        always_fail: bool = False,
        failure_message: str = "Simulated ERP gateway 503 Service Unavailable",
    ) -> None:
        self._fail_invoice_ids: frozenset[int] = frozenset(fail_invoice_ids or set())
        self._always_fail = always_fail
        self._failure_message = failure_message

    def post_invoice(
        self,
        *,
        idempotency_key: str,
        payload: dict[str, Any],
    ) -> ErpPostResult:
        raw_invoice_id = payload.get("invoice_id")
        try:
            invoice_id = int(raw_invoice_id) if raw_invoice_id is not None else 0
        except (TypeError, ValueError):
            return ErpPostResult(
                success=False,
                error=f"Invalid invoice_id in outbox payload for key {idempotency_key}",
            )

        if self._always_fail or invoice_id in self._fail_invoice_ids:
            return ErpPostResult(success=False, error=self._failure_message)

        return ErpPostResult(
            success=True,
            external_ref=f"SAP-AP-{invoice_id:06d}",
        )


class HttpErpClient:
    """Production HTTP adapter for posting approved AP invoices to an external ERP/SAP gateway.

    Reuses a persistent keep-alive httpx.Client across batches to avoid repeated TLS handshakes.
    """

    def __init__(
        self,
        *,
        endpoint_url: str,
        api_key: str | None = None,
        timeout_seconds: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._endpoint_url = endpoint_url
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._client = httpx.Client(
            timeout=httpx.Timeout(
                connect=min(5.0, timeout_seconds),
                read=timeout_seconds,
                write=min(10.0, timeout_seconds),
                pool=min(5.0, timeout_seconds),
            ),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "HttpErpClient":
        return self

    def __exit__(
        self,
        _exc_type: type[BaseException] | None,
        _exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> None:
        self.close()

    def post_invoice(
        self,
        *,
        idempotency_key: str,
        payload: dict[str, Any],
    ) -> ErpPostResult:
        headers = {
            "Content-Type": "application/json",
            "Idempotency-Key": idempotency_key,
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        try:
            response = self._client.post(self._endpoint_url, headers=headers, json=payload)
            response.raise_for_status()
            body = response.json()
        except httpx.TimeoutException:
            return ErpPostResult(
                success=False,
                error=f"ERP request timed out after {self._timeout_seconds}s",
            )
        except httpx.HTTPStatusError as exc:
            return ErpPostResult(
                success=False,
                error=f"ERP gateway returned HTTP {exc.response.status_code}",
            )
        except (httpx.HTTPError, ValueError) as exc:
            return ErpPostResult(
                success=False,
                error=f"ERP client failure: {type(exc).__name__}",
            )

        if not isinstance(body, dict):
            return ErpPostResult(
                success=False,
                error="ERP response body must be a JSON object",
            )

        raw_ref = (
            body.get("external_erp_ref")
            or body.get("erp_document_no")
            or body.get("document_no")
            or body.get("external_ref")
        )
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            return ErpPostResult(
                success=False,
                error="ERP response missing external document reference",
            )

        return ErpPostResult(success=True, external_ref=raw_ref.strip())
