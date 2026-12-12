import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from finance_ai_lab.core.config import Settings, get_settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.core.exceptions import register_exception_handlers
from finance_ai_lab.core.middleware import RequestContextMiddleware
from finance_ai_lab.modules.ai_extraction.router import router as ai_extraction_router
from finance_ai_lab.modules.erp_integration.router import router as erp_integration_router
from finance_ai_lab.modules.finance_ap.router import router as finance_ap_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory — tests pass their own Settings; no global state to patch.

    Run with: uvicorn --factory finance_ai_lab.main:create_app
    """
    app_settings = settings or get_settings()
    db = (
        Database(
            app_settings.database_url,
            lock_timeout_ms=app_settings.db_lock_timeout_ms,
            statement_timeout_ms=app_settings.db_statement_timeout_ms,
            min_size=app_settings.db_pool_min_size,
            max_size=app_settings.db_pool_max_size,
        )
        if app_settings.database_url
        else None
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.db = db
        if db is not None:
            db.open()
        try:
            yield
        finally:
            if db is not None:
                db.close()

    application = FastAPI(
        title=app_settings.app_name,
        version=app_settings.app_version,
        description="Modular Monolith — Finance AP, AI/OCR Extraction & ERP Integration",
        lifespan=lifespan,
    )
    application.state.db = db
    # Every Depends(get_settings) in this app resolves to the same injected instance.
    application.dependency_overrides[get_settings] = lambda: app_settings

    application.add_middleware(RequestContextMiddleware)
    register_exception_handlers(application)
    application.include_router(finance_ap_router)
    application.include_router(ai_extraction_router)
    application.include_router(erp_integration_router)

    @application.get("/health", tags=["System"])
    async def health_check() -> dict[str, str]:
        return {
            "status": "ok",
            "env": app_settings.app_env,
            "db": "configured" if db is not None else "disabled",
        }

    @application.get("/ready", tags=["System"])
    def readiness_check() -> JSONResponse:
        """Kubernetes readiness: receive traffic only when the DB answers.

        Deliberately separate from /health (liveness): /health stays 200 as
        long as the process runs, /ready fails closed with 503 when no
        database is configured or unreachable.
        """
        if db is None:
            return JSONResponse(status_code=503, content={"status": "not_ready", "db": "disabled"})
        try:
            with db.connection() as conn:
                conn.execute("SELECT 1")
        except Exception as exc:
            logger.warning("readiness DB check failed: %s", type(exc).__name__)
            return JSONResponse(
                status_code=503, content={"status": "not_ready", "db": "unreachable"}
            )
        return JSONResponse(content={"status": "ready", "db": "ok"})

    return application
