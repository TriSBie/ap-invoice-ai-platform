import select
import threading
from pathlib import Path
from typing import Any

import psycopg
import pytest

from finance_ai_lab.core.config import Settings
from finance_ai_lab.modules.erp_integration import worker
from finance_ai_lab.modules.erp_integration.schemas import DispatchBatchResultDTO


@pytest.fixture(autouse=True)
def _no_env_file(monkeypatch: pytest.MonkeyPatch) -> None:
    # Tests never depend on a developer's local .env or shell environment.
    monkeypatch.delenv("ERP_OUTBOX_MAX_ATTEMPTS", raising=False)
    monkeypatch.delenv("ERP_DISPATCH_CONCURRENCY", raising=False)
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


def _resolved_concurrency(argv: list[str]) -> int:
    args = worker.build_parser().parse_args(argv)
    return worker.resolve_concurrency(args.concurrency)


def test_worker_concurrency_defaults_to_one() -> None:
    assert _resolved_concurrency(["--once"]) == 1


def test_worker_concurrency_reads_env_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ERP_DISPATCH_CONCURRENCY", "3")
    assert _resolved_concurrency(["--once"]) == 3


def test_worker_concurrency_cli_flag_overrides_env_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ERP_DISPATCH_CONCURRENCY", "3")
    assert _resolved_concurrency(["--once", "--concurrency", "2"]) == 2


@pytest.mark.parametrize("raw", ["0", "-2", "abc"])
def test_worker_rejects_invalid_concurrency_env_setting(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv("ERP_DISPATCH_CONCURRENCY", raw)
    with pytest.raises(ValueError):
        _resolved_concurrency(["--once"])


def test_worker_rejects_invalid_concurrency_cli_flag() -> None:
    with pytest.raises(ValueError):
        _resolved_concurrency(["--once", "--concurrency", "0"])


def test_project_env_path_points_to_repository_root_dotenv() -> None:
    # Regression: parents[3] resolved to src/.env, so a local worker silently ignored the
    # DATABASE_URL / ERP_OUTBOX_MAX_ATTEMPTS that the API reads from the root .env.
    repository_root = Path(__file__).resolve().parents[2]
    assert worker._project_env_path() == repository_root / ".env"


class _DummyDatabase:
    def __init__(self, _dsn: str) -> None:
        self.closed = False

    def open(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def test_wait_for_notification_drains_buffered_backlog_without_select(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BufferedListener:
        def notifies(self, *, timeout: float = 0) -> list[psycopg.Notify]:
            assert timeout == 0
            return [psycopg.Notify("erp_outbox_pending", "42", 1)]

    def unexpected_select(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("select.select must not be called when backlog already holds a notify")

    monkeypatch.setattr(select, "select", unexpected_select)
    assert (
        worker._wait_for_notification(
            BufferedListener(),  # type: ignore[arg-type]
            timeout_seconds=5.0,
            stop_event=threading.Event(),
        )
        is True
    )


def test_run_worker_drains_full_batch_without_waiting_then_falls_back_on_listener_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop_event = threading.Event()
    claimed_sequence = [2, 1, 0, 0]
    calls: list[dict[str, Any]] = []
    listener_connect_attempts = 0
    wait_calls = 0

    class FakeService:
        def __init__(self, *, repo: Any, erp_client: Any, max_attempts: int) -> None:
            del repo, erp_client, max_attempts

        def dispatch_pending_batch(
            self,
            *,
            limit: int,
            actor: Any,
            request_id: str | None = None,
            concurrency: int = 1,
        ) -> DispatchBatchResultDTO:
            calls.append({"limit": limit, "request_id": request_id, "concurrency": concurrency})
            del actor
            claimed = claimed_sequence.pop(0) if claimed_sequence else 0
            if len(calls) >= 4:
                stop_event.set()
            return DispatchBatchResultDTO(claimed=claimed, sent=claimed, failed=0, results=[])

    class FakeListener:
        def __init__(self, label: str) -> None:
            self.label = label
            self.closed = False

        def close(self) -> None:
            self.closed = True

    def fake_connect_listener(_dsn: str) -> Any:
        nonlocal listener_connect_attempts
        listener_connect_attempts += 1
        # First connect fails; reconnect on later poll succeeds.
        if listener_connect_attempts == 1:
            raise RuntimeError("listener temporarily unavailable")
        return FakeListener(f"listener-{listener_connect_attempts}")

    def fake_wait_for_notification(
        _listener: Any, *, timeout_seconds: float, stop_event: threading.Event
    ) -> bool:
        nonlocal wait_calls
        del timeout_seconds, stop_event
        wait_calls += 1
        if wait_calls == 1:
            raise RuntimeError("listener socket dropped")
        return False

    monkeypatch.setattr(worker, "Database", _DummyDatabase)
    monkeypatch.setattr(worker, "PostgresErpOutboxRepository", lambda db: db)
    monkeypatch.setattr(worker, "ErpIntegrationService", FakeService)
    monkeypatch.setattr(worker, "_connect_listener", fake_connect_listener)
    monkeypatch.setattr(worker, "_wait_for_notification", fake_wait_for_notification)

    rc = worker.run_worker(
        dsn="postgresql://unused",
        interval_seconds=0.1,
        batch_size=2,
        concurrency=3,
        stop_event=stop_event,
    )

    assert rc == 0
    assert [call["concurrency"] for call in calls] == [3, 3, 3, 3]
    # Cycle 1 claimed == batch_size (2) -> drained Cycle 2 immediately without waiting.
    # Cycle 2 claimed 1 (< 2) -> reconnected listener -> wait 1 failed -> poll-fallback ran Cycle 3.
    # Cycle 3 claimed 0 -> reconnected listener -> wait 2 ran -> Cycle 4 stopped cleanly.
    # Cycle 4 still runs one wait after setting stop before the while condition exits.
    assert listener_connect_attempts == 3
    assert wait_calls == 3
