import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from finance_ai_lab.core.config import Settings, get_settings
from finance_ai_lab.core.db import Database
from finance_ai_lab.core.exceptions import register_exception_handlers
from finance_ai_lab.core.middleware import RequestContextMiddleware
from finance_ai_lab.modules.ai_extraction.router import router as ai_extraction_router
from finance_ai_lab.modules.erp_integration.router import router as erp_integration_router
from finance_ai_lab.modules.finance_ap.router import router as finance_ap_router

HITL_HTML_PATH = Path(__file__).resolve().parent / "static" / "hitl.html"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)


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

    @application.get("/hitl", response_class=HTMLResponse, tags=["Portal UI"])
    def finance_hitl_console() -> HTMLResponse:
        """Serves the minimal Finance Human-in-the-Loop approval & reconciliation console."""
        return HTMLResponse(
            content=HITL_HTML_PATH.read_text(encoding="utf-8"),
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @application.get("/health", tags=["System"])
    async def health_check() -> dict[str, str]:
        return {
            "status": "ok",
            "env": app_settings.app_env,
            "db": "configured" if db is not None else "disabled",
        }

    return application
