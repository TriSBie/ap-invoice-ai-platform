"""Run the PRD-002 einvoice eval (T-206/T-207) and write a dated report.

Branches: ``xml`` (signed XML + error variants, fully local $0),
``textlayer`` (clean PDF text layer -> inner text provider), and
``ocr-<level>`` (Tesseract OCR of generated scans -> inner provider).
The inner provider for text is chosen with ``--ocr-inner`` (default
``local``, even when remote keys are configured; the legacy ``auto`` value
is a fail-safe alias that also resolves to ``local`` and never infers a
remote provider from the environment). A remote inner provider
(``gemini`` / ``openai_compatible``) is constructed only when explicitly
selected *and* ``--max-calls`` gives an explicit positive finite cap, and
the inner provider is not constructed at all for an ``xml``-only run.
There is no fallback between local and remote choices: an explicit remote
choice without its key or cap fails closed instead of silently downgrading.
Nothing here needs a paid endpoint: the local/XML branches are $0, and any
remote inner provider only ever sees synthetic documents (the runner
refuses non-synthetic manifests).

Examples:
    python scripts/run_ocr_eval.py --branches xml
    python scripts/run_ocr_eval.py --branches xml,textlayer,ocr-clean
    # inside the api container (has the tesseract binary):
    docker exec finance-ai-lab-api python scripts/run_ocr_eval.py --branches ocr-clean,ocr-noisy,ocr-bad
"""

import argparse
import json
import math
import shutil
import sys
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from finance_ai_lab.core.config import get_settings  # noqa: E402
from finance_ai_lab.modules.ai_extraction.eval_runner import (  # noqa: E402
    run_einvoice_eval,
)
from finance_ai_lab.modules.ai_extraction.einvoice_xml import (  # noqa: E402
    XmlEInvoiceExtractor,
)
from finance_ai_lab.modules.ai_extraction.providers import (  # noqa: E402
    GeminiVisionInvoiceExtractor,
    InvoiceExtractorProvider,
    LocalStructuredInvoiceExtractor,
    OpenAICompatibleInvoiceExtractor,
)
from finance_ai_lab.modules.ai_extraction.service import AIExtractionService  # noqa: E402


_REMOTE_INNER_CHOICES = frozenset({"gemini", "openai_compatible"})


def _resolve_inner_choice(choice: str) -> str:
    """Resolve ``--ocr-inner`` without ever inferring a remote provider.

    ``auto`` is kept only as a fail-safe alias for ``local`` so older
    invocations cannot silently spend quota just because a key happens to
    be present in the environment.
    """
    return "local" if choice == "auto" else choice


def _require_positive_finite_cap(choice: str, max_calls: int | None) -> None:
    """Fail closed unless a remote choice carries an explicit positive cap."""
    if choice not in _REMOTE_INNER_CHOICES:
        return
    if max_calls is None or not math.isfinite(max_calls) or max_calls <= 0:
        raise SystemExit(
            f"ERROR: --ocr-inner {choice} requires an explicit positive "
            "--max-calls cap (remote inner providers are opt-in and capped)"
        )


def _build_inner_provider(
    choice: str, *, max_calls: int | None = None
) -> tuple[InvoiceExtractorProvider, str]:
    choice = _resolve_inner_choice(choice)
    _require_positive_finite_cap(choice, max_calls)
    if choice == "local":
        return LocalStructuredInvoiceExtractor(), "local"
    settings = get_settings()
    if choice == "gemini":
        if settings.gemini_api_key is None:
            raise SystemExit("ERROR: --ocr-inner gemini requires GEMINI_API_KEY in env")
        return (
            GeminiVisionInvoiceExtractor(
                api_key=settings.gemini_api_key.get_secret_value(),
                model_name=settings.ai_model_name,
                timeout_seconds=settings.ai_timeout_seconds,
            ),
            "gemini",
        )
    if choice == "openai_compatible":
        if settings.ai_api_key is None or not (settings.ai_base_url or "").strip():
            raise SystemExit(
                "ERROR: --ocr-inner openai_compatible requires AI_BASE_URL + AI_API_KEY"
            )
        return (
            OpenAICompatibleInvoiceExtractor(
                base_url=(settings.ai_base_url or "").strip(),
                api_key=settings.ai_api_key.get_secret_value(),
                model_name=settings.ai_model_name,
                timeout_seconds=settings.ai_timeout_seconds,
            ),
            "openai_compatible",
        )
    # Unreachable via argparse choices; fail closed rather than falling back.
    raise SystemExit(f"ERROR: unknown --ocr-inner {choice!r}")


def _render_markdown(report: Any, meta: dict[str, Any]) -> str:
    lines: list[str] = [
        "# OCR/e-invoice eval report (PRD-002 T-207)",
        "",
        f"- Generated: {meta['generated_at']}",
        f"- Manifest: `{meta['manifest']}` (synthetic={meta['synthetic']}, "
        f"seed={meta['seed']}, scan_dpi={meta['scan_dpi']}, "
        f"scan_backend={meta['scan_backend']})",
        f"- Branches: {', '.join(meta['branches'])}",
        f"- OCR inner provider: {meta['ocr_inner']}; XML SHA1 allowed: {meta['allow_sha1']}",
        f"- Min confidence gate: {meta['min_confidence']}; prompt version: {meta['prompt_version']}",
        f"- Cache hits: {meta['cache_hits']}; calls made (uncached): {meta['calls_made_estimate']}",
        f"- Known total cost USD: {meta['total_known_cost_usd']} "
        f"(unknown-cost cases: {meta['unknown_cost_count']})",
        "",
        "## Per branch / level summary",
        "",
        "| Branch | Level | Cases | Doc exact | False accept | False reject | "
        "Lines acc. | Desc. sim. | Input tok | Output tok | Known cost | Unknown cost | Avg ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for branch, levels in sorted(report.summary.items()):
        for level, s in sorted(levels.items()):
            lines.append(
                f"| {branch} | {level} | {s['cases']} | {s['document_exact_rate']} | "
                f"{s['false_accept_count']} | {s['false_reject_count']} | "
                f"{s['line_item_accuracy']} | {s['description_similarity_avg']} | "
                f"{s['total_input_tokens']} | {s['total_output_tokens']} | "
                f"{s['total_known_cost_usd']} | {s['unknown_cost_count']} | {s['avg_latency_ms']} |"
            )
    lines += ["", "## Per-field accuracy", ""]
    for branch, levels in sorted(report.summary.items()):
        for level, s in sorted(levels.items()):
            fields = s["field_accuracy"]
            if fields:
                rendered = ", ".join(f"{k}={v}" for k, v in sorted(fields.items()))
                lines.append(f"- **{branch} / {level}**: {rendered}")
    lines += [
        "",
        "## Limitations",
        "",
        "- Synthetic documents only: generated scans (backend above) approximate, "
        "but do not equal, real-world scans/photos. T-208 phone photos are pending.",
        "- OCR served by the locally installed Tesseract binary; results vary "
        "with Tesseract/tessdata versions.",
        "- Costs for models without configured pricing are counted as unknown, "
        "never as $0 (see unknown-cost counts above).",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        type=Path,
        default=ROOT / "evals" / "einvoice" / "generated" / "manifest.json",
    )
    parser.add_argument(
        "--branches",
        default="xml,textlayer,ocr-clean,ocr-noisy,ocr-bad",
        help="Comma-separated: xml, textlayer, ocr-clean, ocr-noisy, ocr-bad",
    )
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "evals" / "reports" / "cache")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "evals" / "reports")
    parser.add_argument(
        "--max-calls",
        type=int,
        default=None,
        help="Cap uncached provider calls (explicit positive cap required for remote)",
    )
    parser.add_argument("--throttle-seconds", type=float, default=0.0)
    parser.add_argument("--allow-sha1", action="store_true")
    parser.add_argument(
        "--ocr-inner",
        choices=("auto", "gemini", "openai_compatible", "local"),
        default="local",
        help=(
            "Inner provider for text/OCR branches (default local, even when "
            "remote keys are configured; 'auto' also resolves to local). "
            "Remote choices require --max-calls > 0."
        ),
    )
    args = parser.parse_args()

    branches = [b.strip() for b in args.branches.split(",") if b.strip()]
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if manifest.get("synthetic") is not True:
        parser.error("manifest is not marked synthetic:true; refusing to run (O6)")

    # Validate branch names before constructing any provider so a typo can
    # never trigger remote construction (the synthetic guard above already
    # ran, before any provider construction).
    for branch in branches:
        if not (branch == "xml" or branch == "textlayer" or branch.startswith("ocr-")):
            parser.error(f"unknown branch {branch!r}")

    settings = get_settings()
    # Lazy inner construction: an xml-only run never needs (and must never
    # construct) the text/OCR inner provider, remote or otherwise. A remote
    # inner is built only for text/OCR branches, and _build_inner_provider
    # fail-closes unless the choice was explicit and --max-calls is a
    # positive finite cap.
    inner: InvoiceExtractorProvider | None = None
    inner_kind = "local"
    if any(branch != "xml" for branch in branches):
        inner, inner_kind = _build_inner_provider(args.ocr_inner, max_calls=args.max_calls)

    xml_provider = XmlEInvoiceExtractor(
        company_tax_code=str(manifest.get("company_tax_code") or "") or None,
        trusted_ca_pem=str(args.manifest.parent / str(manifest.get("trusted_ca") or "")),
        allow_sha1=args.allow_sha1,
    )

    def _service(provider: InvoiceExtractorProvider) -> AIExtractionService:
        return AIExtractionService(
            provider=provider,
            xml_provider=xml_provider,
            prompt_version=settings.ai_prompt_version,
            min_confidence=settings.ai_min_confidence,
        )

    branch_services: dict[str, AIExtractionService] = {}
    for branch in branches:
        if branch == "xml":
            branch_services[branch] = _service(LocalStructuredInvoiceExtractor())
        elif branch == "textlayer" or branch.startswith("ocr-"):
            if inner is None:  # pragma: no cover - guarded by needs-inner above
                parser.error(f"internal error: no inner provider for branch {branch!r}")
            branch_services[branch] = _service(inner)
        else:  # pragma: no cover - pre-validated above
            parser.error(f"unknown branch {branch!r}")

    if any(b.startswith("ocr-") for b in branches) and shutil.which("tesseract") is None:
        parser.error(
            "tesseract binary not found; install tesseract-ocr-vie or run inside "
            "the finance-ai-lab-api container"
        )

    report = run_einvoice_eval(
        manifest_path=args.manifest,
        branch_services=branch_services,
        cache_dir=args.cache_dir,
        max_calls=args.max_calls,
        throttle_seconds=args.throttle_seconds,
    )

    total_known = sum(
        (r.estimated_cost_usd or Decimal("0")) for r in report.results if not r.skipped_budget
    )
    meta: dict[str, Any] = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "manifest": str(args.manifest),
        "synthetic": manifest.get("synthetic"),
        "seed": manifest.get("seed"),
        "scan_dpi": manifest.get("scan_dpi"),
        "scan_backend": manifest.get("scan_backend"),
        "branches": branches,
        "ocr_inner": inner_kind,
        "allow_sha1": args.allow_sha1,
        "min_confidence": str(settings.ai_min_confidence),
        "prompt_version": settings.ai_prompt_version,
        "cache_hits": sum(1 for r in report.results if r.from_cache),
        "calls_made_estimate": sum(
            1 for r in report.results if not r.from_cache and not r.skipped_budget
        ),
        "total_known_cost_usd": str(total_known),
        "unknown_cost_count": sum(
            1 for r in report.results if r.estimated_cost_usd is None and not r.skipped_budget
        ),
    }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    json_path = args.out_dir / f"ocr-eval-{stamp}.json"
    md_path = args.out_dir / f"ocr-eval-{stamp}.md"
    json_path.write_text(
        json.dumps(
            {
                "metadata": meta,
                "summary": report.summary,
                "results": [asdict(r) for r in report.results],
            },
            ensure_ascii=False,
            indent=2,
            default=str,
        )
        + "\n",
        encoding="utf-8",
    )
    md_path.write_text(_render_markdown(report, meta), encoding="utf-8")
    print(md_path)
    print(json_path)
    for branch, levels in sorted(report.summary.items()):
        for level, s in sorted(levels.items()):
            print(
                f"{branch}/{level}: cases={s['cases']} doc_exact={s['document_exact_rate']} "
                f"false_accept={s['false_accept_count']} false_reject={s['false_reject_count']}"
            )


if __name__ == "__main__":
    main()
