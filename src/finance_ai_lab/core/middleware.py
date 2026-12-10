import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from finance_ai_lab.core.exceptions import internal_error_response

logger = logging.getLogger("finance_ai_lab.http")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}\Z")


def _resolve_request_id(raw_request_id: str | None) -> str:
    """Accepts safe ASCII request IDs (1..64 chars); rejects CRLF/spaces/oversize."""
    if raw_request_id and REQUEST_ID_PATTERN.fullmatch(raw_request_id):
        return raw_request_id
    return str(uuid.uuid4())


class RequestContextMiddleware(BaseHTTPMiddleware):
    """Attaches X-Request-ID and structured latency logging to every HTTP request."""

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = _resolve_request_id(request.headers.get("X-Request-ID"))
        request.state.request_id = request_id
        started = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            # Unhandled errors would otherwise skip this middleware and lose X-Request-ID.
            logger.exception("Unhandled error request_id=%s", request_id)
            response = internal_error_response(request_id)

        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Latency-Ms"] = str(latency_ms)
        logger.info(
            "request_id=%s method=%s path=%s status=%s latency_ms=%s",
            request_id,
            request.method,
            request.url.path,
            response.status_code,
            latency_ms,
        )
        return response
