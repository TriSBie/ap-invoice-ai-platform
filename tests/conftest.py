import pytest
from fastapi.testclient import TestClient

from finance_ai_lab.core.config import Settings
from finance_ai_lab.main import create_app

N8N_TEST_KEY = "test-n8n-key-0123456789abcdefghijkl"
PORTAL_TEST_KEY = "test-portal-key-0123456789abcdefghij"


@pytest.fixture
def settings() -> Settings:
    # _env_file=None: tests never depend on a developer's local .env
    return Settings(
        _env_file=None,
        app_env="test",
        n8n_api_key=N8N_TEST_KEY,
        portal_api_key=PORTAL_TEST_KEY,
    )


@pytest.fixture
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


@pytest.fixture
def maker_headers() -> dict[str, str]:
    return {
        "X-API-Key": PORTAL_TEST_KEY,
        "X-Actor-Id": "u-maker-01",
        "X-Actor-Role": "MAKER",
    }


@pytest.fixture
def checker_headers() -> dict[str, str]:
    return {
        "X-API-Key": PORTAL_TEST_KEY,
        "X-Actor-Id": "u-checker-02",
        "X-Actor-Role": "CHECKER",
    }


@pytest.fixture
def n8n_headers() -> dict[str, str]:
    return {"X-API-Key": N8N_TEST_KEY}
