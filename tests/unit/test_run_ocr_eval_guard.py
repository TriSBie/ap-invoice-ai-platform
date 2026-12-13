"""Priority-3 regression tests for the ``scripts/run_ocr_eval.py`` guard.

The eval CLI must default to the local inner provider even when remote keys
are configured, construct a remote provider only for an explicit provider
choice carrying an explicit positive finite ``--max-calls`` cap, never
construct one for an ``xml``-only run, and keep the synthetic-manifest guard
ahead of any provider construction. No network, DB, or real keys are used:
settings and provider constructors are faked.
"""

import importlib.util
import json
import math
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from finance_ai_lab.modules.ai_extraction.providers import LocalStructuredInvoiceExtractor


def _load_script() -> Any:
    script_path = Path(__file__).resolve().parents[2] / "scripts" / "run_ocr_eval.py"
    spec = importlib.util.spec_from_file_location("run_ocr_eval_under_test", script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError("Cannot load scripts/run_ocr_eval.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SCRIPT: Any = _load_script()


def _fake_settings(*, gemini: bool = True, gateway: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        gemini_api_key=SecretStr("g" * 32) if gemini else None,
        ai_api_key=SecretStr("a" * 32) if gateway else None,
        ai_base_url="https://gateway.example.invalid/v1" if gateway else None,
        ai_model_name="test-model",
        ai_timeout_seconds=5.0,
        ai_prompt_version="test-prompt-v1",
        ai_min_confidence=Decimal("0.75"),
    )


def _forbid_remote_constructors(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    called: list[str] = []

    def _recording_boom(name: str) -> Any:
        def _ctor(**_kwargs: Any) -> Any:
            called.append(name)
            raise AssertionError(f"remote constructor must not be called: {name}")

        return _ctor

    monkeypatch.setattr(SCRIPT, "GeminiVisionInvoiceExtractor", _recording_boom("gemini"))
    monkeypatch.setattr(
        SCRIPT, "OpenAICompatibleInvoiceExtractor", _recording_boom("openai_compatible")
    )
    return called


def _write_manifest(tmp_path: Path, *, synthetic: bool = True) -> Path:
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps({"synthetic": synthetic, "cases": [], "xml_variants": []}),
        encoding="utf-8",
    )
    return manifest_path


def _install_main_fakes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, synthetic: bool = True
) -> tuple[Path, dict[str, Any], list[str]]:
    manifest_path = _write_manifest(tmp_path, synthetic=synthetic)
    captured: dict[str, Any] = {}

    def _fake_run(**kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(results=[], summary={})

    monkeypatch.setattr(SCRIPT, "run_einvoice_eval", _fake_run)
    monkeypatch.setattr(SCRIPT, "get_settings", lambda: _fake_settings())
    called = _forbid_remote_constructors(monkeypatch)
    return manifest_path, captured, called


def _run_main(
    monkeypatch: pytest.MonkeyPatch, manifest_path: Path, tmp_path: Path, *extra: str
) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_ocr_eval.py",
            "--manifest",
            str(manifest_path),
            "--out-dir",
            str(tmp_path / "out"),
            "--cache-dir",
            str(tmp_path / "cache"),
            *extra,
        ],
    )
    SCRIPT.main()


def _written_meta(tmp_path: Path) -> dict[str, Any]:
    reports = sorted((tmp_path / "out").glob("ocr-eval-*.json"))
    assert len(reports) == 1
    return dict(json.loads(reports[0].read_text(encoding="utf-8"))["metadata"])


def test_resolve_and_build_default_to_local_even_with_remote_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SCRIPT, "get_settings", lambda: _fake_settings())
    called = _forbid_remote_constructors(monkeypatch)

    assert SCRIPT._resolve_inner_choice("auto") == "local"
    assert SCRIPT._resolve_inner_choice("local") == "local"
    for choice in ("local", "auto"):
        provider, kind = SCRIPT._build_inner_provider(choice)
        assert kind == "local"
        assert isinstance(provider, LocalStructuredInvoiceExtractor)
    assert called == []


@pytest.mark.parametrize("choice", ["gemini", "openai_compatible"])
@pytest.mark.parametrize("cap", [None, 0, -2])
def test_remote_choice_requires_positive_cap(
    monkeypatch: pytest.MonkeyPatch, choice: str, cap: int | None
) -> None:
    monkeypatch.setattr(SCRIPT, "get_settings", lambda: _fake_settings())
    called = _forbid_remote_constructors(monkeypatch)

    with pytest.raises(SystemExit, match="--max-calls"):
        SCRIPT._build_inner_provider(choice, max_calls=cap)
    assert called == []


@pytest.mark.parametrize("cap", [math.inf, -math.inf, math.nan])
def test_cap_guard_rejects_non_finite_values(cap: float) -> None:
    with pytest.raises(SystemExit, match="--max-calls"):
        SCRIPT._require_positive_finite_cap("gemini", cap)
    # Local choices never need a cap, and a positive finite cap always passes.
    SCRIPT._require_positive_finite_cap("local", None)
    SCRIPT._require_positive_finite_cap("gemini", 1)


def test_explicit_remote_with_cap_constructs_only_selected_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SCRIPT, "get_settings", lambda: _fake_settings())
    sentinel = SimpleNamespace(model_name="test-model")
    gemini_calls: list[dict[str, Any]] = []

    def _fake_gemini(**kwargs: Any) -> SimpleNamespace:
        gemini_calls.append(kwargs)
        return sentinel

    monkeypatch.setattr(SCRIPT, "GeminiVisionInvoiceExtractor", _fake_gemini)
    monkeypatch.setattr(
        SCRIPT,
        "OpenAICompatibleInvoiceExtractor",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("gateway must not be built")),
    )
    provider, kind = SCRIPT._build_inner_provider("gemini", max_calls=3)
    assert provider is sentinel
    assert kind == "gemini"
    assert gemini_calls[0]["api_key"] == "g" * 32

    gateway_sentinel = SimpleNamespace(model_name="test-model")
    gateway_calls: list[dict[str, Any]] = []

    def _fake_gateway(**kwargs: Any) -> SimpleNamespace:
        gateway_calls.append(kwargs)
        return gateway_sentinel

    monkeypatch.setattr(SCRIPT, "OpenAICompatibleInvoiceExtractor", _fake_gateway)
    provider, kind = SCRIPT._build_inner_provider("openai_compatible", max_calls=2)
    assert provider is gateway_sentinel
    assert kind == "openai_compatible"
    assert gateway_calls[0]["api_key"] == "a" * 32
    assert gateway_calls[0]["base_url"] == "https://gateway.example.invalid/v1"


def test_explicit_remote_missing_key_fails_closed_without_local_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(SCRIPT, "get_settings", lambda: _fake_settings(gemini=False))
    with pytest.raises(SystemExit, match="GEMINI_API_KEY"):
        SCRIPT._build_inner_provider("gemini", max_calls=3)

    monkeypatch.setattr(SCRIPT, "get_settings", lambda: _fake_settings(gateway=False))
    with pytest.raises(SystemExit, match="AI_BASE_URL"):
        SCRIPT._build_inner_provider("openai_compatible", max_calls=3)


def test_xml_only_main_never_constructs_remote(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest_path, captured, called = _install_main_fakes(monkeypatch, tmp_path)

    _run_main(monkeypatch, manifest_path, tmp_path, "--branches", "xml")

    assert called == []
    assert isinstance(captured["branch_services"]["xml"]._provider, LocalStructuredInvoiceExtractor)
    assert _written_meta(tmp_path)["ocr_inner"] == "local"


def test_xml_only_main_with_explicit_remote_choice_constructs_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest_path, captured, called = _install_main_fakes(monkeypatch, tmp_path)

    _run_main(monkeypatch, manifest_path, tmp_path, "--branches", "xml", "--ocr-inner", "gemini")

    assert called == []
    assert "xml" in captured["branch_services"]
    assert _written_meta(tmp_path)["ocr_inner"] == "local"


@pytest.mark.parametrize("extra", [[], ["--ocr-inner", "auto"]])
def test_main_defaults_to_local_for_textlayer_even_with_remote_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: list[str]
) -> None:
    manifest_path, captured, called = _install_main_fakes(monkeypatch, tmp_path)

    _run_main(monkeypatch, manifest_path, tmp_path, "--branches", "textlayer", *extra)

    assert called == []
    provider = captured["branch_services"]["textlayer"]._provider
    assert isinstance(provider, LocalStructuredInvoiceExtractor)
    assert _written_meta(tmp_path)["ocr_inner"] == "local"


@pytest.mark.parametrize(
    "extra",
    [
        ["--ocr-inner", "gemini"],
        ["--ocr-inner", "gemini", "--max-calls", "0"],
        ["--ocr-inner", "openai_compatible", "--max-calls", "-1"],
    ],
)
def test_main_remote_without_positive_cap_fails_before_any_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, extra: list[str]
) -> None:
    manifest_path, captured, called = _install_main_fakes(monkeypatch, tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        _run_main(monkeypatch, manifest_path, tmp_path, "--branches", "textlayer", *extra)

    assert "--max-calls" in str(exc_info.value)
    assert called == []
    assert captured == {}


def test_main_remote_with_positive_cap_runs_selected_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest_path, captured, _called = _install_main_fakes(monkeypatch, tmp_path)
    sentinel = SimpleNamespace(model_name="test-model")
    gemini_calls: list[dict[str, Any]] = []

    def _fake_gemini(**kwargs: Any) -> SimpleNamespace:
        gemini_calls.append(kwargs)
        return sentinel

    monkeypatch.setattr(SCRIPT, "GeminiVisionInvoiceExtractor", _fake_gemini)

    _run_main(
        monkeypatch,
        manifest_path,
        tmp_path,
        "--branches",
        "textlayer",
        "--ocr-inner",
        "gemini",
        "--max-calls",
        "5",
    )

    assert len(gemini_calls) == 1
    assert captured["branch_services"]["textlayer"]._provider is sentinel
    assert captured["max_calls"] == 5
    assert _written_meta(tmp_path)["ocr_inner"] == "gemini"


def test_main_synthetic_guard_refuses_before_any_construction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest_path, captured, called = _install_main_fakes(monkeypatch, tmp_path, synthetic=False)

    with pytest.raises(SystemExit) as exc_info:
        _run_main(
            monkeypatch,
            manifest_path,
            tmp_path,
            "--branches",
            "textlayer",
            "--ocr-inner",
            "gemini",
            "--max-calls",
            "5",
        )

    assert exc_info.value.code == 2
    assert called == []
    assert captured == {}


def test_main_unknown_branch_fails_before_any_construction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    manifest_path, captured, called = _install_main_fakes(monkeypatch, tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        _run_main(
            monkeypatch,
            manifest_path,
            tmp_path,
            "--branches",
            "bogus",
            "--ocr-inner",
            "gemini",
            "--max-calls",
            "5",
        )

    assert exc_info.value.code == 2
    assert called == []
    assert captured == {}
