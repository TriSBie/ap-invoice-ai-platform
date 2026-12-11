import pytest
from fastapi.testclient import TestClient

from db_support import recreate_test_database
from finance_ai_lab.core.config import Settings
from finance_ai_lab.main import create_app

N8N_TEST_KEY = "test-n8n-key-0123456789abcdefghijkl"
PORTAL_TEST_KEY = "test-portal-key-0123456789abcdefghij"


@pytest.fixture(scope="session", autouse=True)
def _fresh_test_database(request: pytest.FixtureRequest) -> None:
    """Integration sessions start from an empty, freshly migrated `*_test` database.

    Unit-only runs skip it. If Postgres is unreachable this is a no-op and DB-backed tests
    skip via their own probes.
    """
    if any("integration" in item.path.parts for item in request.session.items):
        recreate_test_database()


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
