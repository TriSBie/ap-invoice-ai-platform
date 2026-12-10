"""AST-based architectural fitness tests enforcing Modular Monolith boundaries."""

from __future__ import annotations

import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PROJECT_ROOT / "src"
PACKAGE_ROOT = SRC_ROOT / "finance_ai_lab"
CORE_DIR = PACKAGE_ROOT / "core"
MODULES_DIR = PACKAGE_ROOT / "modules"


def _iter_imported_targets(file_path: Path) -> list[tuple[int, str]]:
    """Return (lineno, resolved_dotted_target) for every import statement in file_path."""
    tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
    rel_parts = list(file_path.relative_to(SRC_ROOT).with_suffix("").parts)
    package_parts = rel_parts if rel_parts[-1] == "__init__" else rel_parts[:-1]
    if package_parts and package_parts[-1] == "__init__":
        package_parts = package_parts[:-1]

    targets: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                up = node.level - 1
                prefix = package_parts[: len(package_parts) - up] if up > 0 else package_parts
                base = ".".join([*prefix, node.module] if node.module else prefix)

            if base:
                targets.append((node.lineno, base))
            for alias in node.names:
                if alias.name == "*":
                    continue
                full_target = f"{base}.{alias.name}" if base else alias.name
                targets.append((node.lineno, full_target))
    return targets


def test_module_services_do_not_import_web_frameworks() -> None:
    """Pure domain services must remain decoupled from FastAPI and Starlette."""
    service_files = sorted(MODULES_DIR.glob("*/service.py"))
    assert service_files, f"Expected module service.py files under {MODULES_DIR}"

    forbidden_roots = {"fastapi", "starlette"}
    violations: list[str] = []

    for service_file in service_files:
        for lineno, target in _iter_imported_targets(service_file):
            root = target.split(".", 1)[0]
            if root in forbidden_roots:
                rel = service_file.relative_to(PROJECT_ROOT)
                violations.append(f"{rel}:{lineno} imports forbidden web framework '{target}'")

    assert not violations, "\n".join(violations)


def test_core_never_imports_modules() -> None:
    """Shared core infrastructure must never depend on business domain modules."""
    core_files = sorted(CORE_DIR.rglob("*.py"))
    assert core_files, f"Expected Python files under {CORE_DIR}"

    violations: list[str] = []
    for core_file in core_files:
        for lineno, target in _iter_imported_targets(core_file):
            if target == "finance_ai_lab.modules" or target.startswith("finance_ai_lab.modules."):
                rel = core_file.relative_to(PROJECT_ROOT)
                violations.append(f"{rel}:{lineno} imports module layer '{target}'")

    assert not violations, "\n".join(violations)


def test_modules_do_not_import_other_module_repositories() -> None:
    """Cross-module collaboration must go through services/schemas, never another repository."""
    module_dirs = sorted(
        path for path in MODULES_DIR.iterdir() if path.is_dir() and not path.name.startswith("__")
    )
    assert module_dirs, f"Expected module directories under {MODULES_DIR}"

    violations: list[str] = []
    for module_dir in module_dirs:
        mod_a = module_dir.name
        for py_file in sorted(module_dir.rglob("*.py")):
            for lineno, target in _iter_imported_targets(py_file):
                parts = target.split(".")
                if (
                    len(parts) >= 4
                    and parts[0] == "finance_ai_lab"
                    and parts[1] == "modules"
                    and parts[2] != mod_a
                    and parts[3] == "repository"
                ):
                    rel = py_file.relative_to(PROJECT_ROOT)
                    violations.append(
                        f"{rel}:{lineno} directly imports repository from sibling module '{target}'"
                    )

    assert not violations, "\n".join(violations)
