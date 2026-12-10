import logging

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = logging.getLogger("finance_ai_lab.exceptions")


class DomainError(Exception):
    """Base domain exception — keeps business services decoupled from HTTP."""

    def __init__(self, code: str, message: str, http_status: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class ForbiddenActionError(DomainError):
    """Raised on RBAC or Segregation of Duties (SoD) violations."""

    def __init__(self, code: str, message: str):
        super().__init__(code=code, message=message, http_status=status.HTTP_403_FORBIDDEN)


class ConflictError(DomainError):
    """Raised on optimistic lock version mismatch (409) or duplicate idempotency conflicts."""

    def __init__(self, code: str, message: str):
        super().__init__(code=code, message=message, http_status=status.HTTP_409_CONFLICT)


class NotFoundError(DomainError):
    """Raised when a requested finance resource (invoice, PO) does not exist."""

    def __init__(self, code: str, message: str):
        super().__init__(code=code, message=message, http_status=status.HTTP_404_NOT_FOUND)


class ServiceUnavailableError(DomainError):
    """Raised when a required backing dependency (e.g. PostgreSQL) is not configured/available."""

    def __init__(self, code: str, message: str):
        super().__init__(
            code=code, message=message, http_status=status.HTTP_503_SERVICE_UNAVAILABLE
        )


def internal_error_response(request_id: str | None) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "error": {"code": "INTERNAL_SERVER_ERROR", "message": "Internal server error"},
            "request_id": request_id,
        },
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Uniform error envelope — never leaks stack traces or internal SQL details."""

    @app.exception_handler(DomainError)
    async def domain_error_handler(request: Request, exc: DomainError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        return JSONResponse(
            status_code=exc.http_status,
            content={"error": {"code": exc.code, "message": exc.message}, "request_id": request_id},
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        detail = (
            exc.detail
            if isinstance(exc.detail, dict)
            else {"code": "HTTP_ERROR", "message": str(exc.detail)}
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": detail, "request_id": request_id},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request payload failed schema validation",
                    "fields": [
                        {"loc": ".".join(str(part) for part in err["loc"]), "msg": err["msg"]}
                        for err in exc.errors()
                    ],
                },
                "request_id": request_id,
            },
        )

    # Route errors are caught earlier by RequestContextMiddleware (so the 500 keeps its
    # X-Request-ID header); this handler only covers errors raised outside that middleware.
    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.exception("Unhandled error request_id=%s", request_id)
        return internal_error_response(request_id)
