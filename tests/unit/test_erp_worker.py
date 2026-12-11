from pathlib import Path

import pytest

from finance_ai_lab.core.config import Settings
from finance_ai_lab.modules.erp_integration import worker


@pytest.fixture(autouse=True)
def _no_env_file(monkeypatch: pytest.MonkeyPatch) -> None:
    # Tests never depend on a developer's local .env or shell environment.
    monkeypatch.delenv("ERP_OUTBOX_MAX_ATTEMPTS", raising=False)
    monkeypatch.setattr(worker, "_read_env_file_value", lambda _path, _key: None)


def _resolved_max_attempts(argv: list[str]) -> int:
    args = worker.build_parser().parse_args(argv)
    return worker.resolve_max_attempts(args.max_attempts)


def test_worker_max_attempts_defaults_to_settings_default() -> None:
    default = Settings.model_fields["erp_outbox_max_attempts"].default
    assert _resolved_max_attempts(["--once"]) == default


def test_worker_max_attempts_reads_env_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ERP_OUTBOX_MAX_ATTEMPTS", "7")
    assert _resolved_max_attempts(["--once"]) == 7


def test_worker_max_attempts_reads_dotenv_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_read(_path: Path, key: str) -> str | None:
        return "9" if key == "ERP_OUTBOX_MAX_ATTEMPTS" else None

    monkeypatch.setattr(worker, "_read_env_file_value", fake_read)
    assert _resolved_max_attempts(["--once"]) == 9


def test_worker_cli_flag_overrides_env_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ERP_OUTBOX_MAX_ATTEMPTS", "7")
    assert _resolved_max_attempts(["--once", "--max-attempts", "3"]) == 3


@pytest.mark.parametrize("raw", ["0", "51", "abc"])
def test_worker_rejects_invalid_env_setting(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("ERP_OUTBOX_MAX_ATTEMPTS", raw)
    with pytest.raises(ValueError):
        _resolved_max_attempts(["--once"])


def test_project_env_path_points_to_repository_root_dotenv() -> None:
    # Regression: parents[3] resolved to src/.env, so a local worker silently ignored the
    # DATABASE_URL / ERP_OUTBOX_MAX_ATTEMPTS that the API reads from the root .env.
    repository_root = Path(__file__).resolve().parents[2]
    assert worker._project_env_path() == repository_root / ".env"
