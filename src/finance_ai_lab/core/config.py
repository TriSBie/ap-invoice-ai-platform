from decimal import Decimal
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Shared with the standalone ERP worker, which reads it without building Settings (no API keys).
ErpOutboxMaxAttempts = Annotated[int, Field(ge=1, le=50)]
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


class Settings(BaseSettings):
    """Typed environment configuration — equivalent to NestJS ConfigService.

    API keys have no default on purpose: a deploy that forgets them must fail at
    startup instead of running with a key that is published in the repository.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Enterprise Finance AP & AI Automation Platform"
    app_env: str = "local"
    app_version: str = "1.0.0"
    # Each client gets its own key; the key, not a request header, decides the role.
    n8n_api_key: SecretStr = Field(min_length=32)
    portal_api_key: SecretStr = Field(min_length=32)
    default_currency: str = "VND"
    # Optional at startup so stateless unit/contract tests run without Postgres;
    # DB-backed endpoints fail closed with 503 if DATABASE_URL is not configured.
    database_url: str | None = None
    db_lock_timeout_ms: int = Field(default=3000, ge=100, le=30000)
    db_statement_timeout_ms: int = Field(default=10000, ge=100, le=60000)
    db_pool_min_size: int = Field(default=2, ge=1, le=50)
    db_pool_max_size: int = Field(default=20, ge=2, le=100)
    # One retry limit for the API dispatch endpoint and the ERP worker: claiming marks an
    # expired PROCESSING row FAILED once attempts reach it, so both sides must agree.
    erp_outbox_max_attempts: ErpOutboxMaxAttempts = 5

    # AI Extraction configuration (Trust Boundary #2: LLM output is always untrusted input)
    ai_provider: Literal["local", "gemini", "openai_compatible", "ocr_gemini"] = "local"
    ai_model_name: str = DEFAULT_GEMINI_MODEL
    ai_prompt_version: str = "ap-invoice-v2"
    ai_timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    ai_max_file_bytes: int = Field(default=5 * 1024 * 1024, ge=1024, le=10 * 1024 * 1024)
    ocr_dpi: int = Field(default=300, ge=72, le=600)
    ai_min_confidence: Decimal = Field(default=Decimal("0.75"), ge=Decimal("0"), le=Decimal("1"))
    gemini_api_key: SecretStr | None = None
    # OpenAI-compatible AI Gateway (e.g. 9router http://127.0.0.1:20128/v1, LiteLLM, OpenRouter)
    ai_base_url: str | None = None
    ai_api_key: SecretStr | None = None
    company_tax_code: str | None = None
    einvoice_trusted_ca_pem: str | None = None
    einvoice_allow_sha1: bool = False

    @model_validator(mode="after")
    def validate_security_and_provider(self) -> "Settings":
        if self.n8n_api_key.get_secret_value() == self.portal_api_key.get_secret_value():
            raise ValueError("N8N_API_KEY and PORTAL_API_KEY must be different")
        if self.ai_provider in {"gemini", "ocr_gemini"} and self.gemini_api_key is None:
            raise ValueError("GEMINI_API_KEY is required when AI_PROVIDER=gemini or ocr_gemini")
        if self.ai_provider == "openai_compatible" and (
            self.ai_api_key is None or not (self.ai_base_url or "").strip()
        ):
            raise ValueError(
                "AI_BASE_URL and AI_API_KEY are required when AI_PROVIDER=openai_compatible"
            )
        if self.ai_min_confidence == 0 and self.ai_provider != "local":
            raise ValueError(
                "AI_MIN_CONFIDENCE must be > 0 for non-local providers; "
                "the confidence gate must not be disabled on a paid path"
            )
        if self.db_pool_min_size > self.db_pool_max_size:
            raise ValueError("DB_POOL_MIN_SIZE must be less than or equal to DB_POOL_MAX_SIZE")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
