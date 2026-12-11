# AGENTS.md — Enterprise Finance AP & AI Automation Platform

Engineering contract for humans and AI coding agents working in `finance-ai-lab`.
Every change must obey these Modular Monolith, money, security, and quality-gate rules.

## 1. Modular Monolith & 4-Layer Architecture

Source layout follows PEP 621 (`src/finance_ai_lab/`):

- `core/` — shared infrastructure (`config`, `db`, `exceptions`, `middleware`, `money`, `security`).
  - **Hard boundary:** `core/` NEVER imports `finance_ai_lab.modules`.
- `modules/<bounded_context>/` (`finance_ap`, `ai_extraction`, `erp_integration`) — strict 4-layer structure:
  1. `router.py` — thin HTTP adapter using FastAPI `Annotated` DI; zero business logic.
     - Use `def` for sync / DB (`psycopg` sync pool) / CPU handlers so FastAPI offloads to the threadpool.
     - Use `async def` only for pure non-blocking async I/O (e.g., `httpx.AsyncClient`, `/health`).
  2. `schemas.py` — strict boundary DTOs (`extra="forbid"`, canonicalized identifiers, bounded lengths/digits).
  3. `service.py` — pure domain logic testable without HTTP.
     - **Hard boundary:** `service.py` NEVER imports `fastapi` or `starlette`. Raise `DomainError` subclasses instead of `HTTPException`.
  4. `repository.py` — persistence `Protocol` and PostgreSQL implementation.
     - **Hard boundary:** No module under `modules/<mod_a>/` may directly import `finance_ai_lab.modules.<mod_b>.repository` (`mod_a != mod_b`). Cross-module calls go through public `service.py` / `schemas.py` contracts.
- App construction uses the factory `create_app(settings: Settings | None = None)` with no global mutable state.

These architectural boundaries are enforced automatically by `tests/unit/test_architecture_boundaries.py`.

## 2. Money & Ledger Precision Rules

- Always represent money with `decimal.Decimal` via `core/money.py` (`ROUND_HALF_UP`, `MONEY_CONTEXT` with `prec=50`). **Never use binary `float` for monetary amounts, VAT, or exchange rates.**
- Respect ISO-4217 minor units (`CURRENCY_MINOR_UNITS`): `VND` has 0 decimals; `USD` and `THB` have 2 decimals. Use `currency_quantum()` and `fits_currency()`.
- Foreign-currency invoices (`USD`, `THB`) require an explicit `exchange_rate != 1` and snapshot `base_total_vnd` at document capture time.
- **PostgreSQL `NUMERIC(18,2)` guard:** Before persisting monetary figures, verify every ledger amount with `fits_ledger_numeric_18_2(*values)` (`0 <= v <= MAX_NUMERIC_18_2`, finite) so oversized intermediate calculations fail cleanly instead of triggering DB overflow errors.

## 3. Security & Trust Boundaries

- **Fail-closed secrets:** `N8N_API_KEY` and `PORTAL_API_KEY` have no defaults, require `min_length=32`, and must be distinct. `GEMINI_API_KEY` is mandatory when `AI_PROVIDER=gemini`. Missing DB config (`DATABASE_URL`) fails closed with HTTP `503` on persistence endpoints.
- **Key-bound identity:** Compare `X-API-Key` with constant-time `hmac.compare_digest` over UTF-8 bytes (never `str` comparison). The API key determines the client:
  - `N8N` key always resolves to `svc-n8n` (`ActorRole.N8N_BOT`) and can never self-declare `CHECKER`/`ADMIN`.
  - `PORTAL` key forwards human actors (`MAKER`, `CHECKER`, `ADMIN`) and may never assert `N8N_BOT`.
- **Header sanitization:**
  - `X-Request-ID`: must match `^[A-Za-z0-9._-]{1,64}$`; missing or invalid values (CRLF, spaces, >64 chars) are discarded and replaced with a freshly generated UUID4.
  - `X-Actor-Id`: trimmed of spaces and validated against `^[A-Za-z0-9._:@-]{1,64}$`; missing/blank returns HTTP `401` (`MISSING_ACTOR_HEADERS`), malformed/oversize/control chars return HTTP `400` (`INVALID_ACTOR_ID`).
- **File upload validation:** Enforce byte-size cap, MIME allowlist, path-stripped filenames, and **magic bytes** verification (never trust client `Content-Type` headers alone).
- **Untrusted AI output (Trust Boundary #2):** Treat LLM/OCR JSON as untrusted input; validate through Pydantic schemas, deterministic math checks, and confidence thresholds, routing failures to `MANUAL_ENTRY`.
- **Defense-in-depth:** Enforce Segregation of Duties (SoD) in both `service.py` and PostgreSQL constraints, and return uniform error envelopes without leaking stack traces or SQL internals.
- **Append-only audit trail:** `approval_logs` is INSERT-only. Migration `008_approval_logs_immutable.sql` rejects `UPDATE` always and `DELETE`/`TRUNCATE` with SQLSTATE `23001` (`restrict_violation`) unless the transaction ran `SET LOCAL finance_ai_lab.allow_audit_purge = 'on'`.
  - Application code (`src/`) must **never** set `finance_ai_lab.allow_audit_purge`; it exists only for test cleanup (`tests/db_support.allow_audit_purge`, called in the same transaction as the `DELETE`) and an explicitly approved retention job.
  - The trigger guards against accidental app writes, not a DBA (the lab role is a superuser). In production the app role must also be granted only `SELECT`/`INSERT` on `approval_logs`.

## 4. Database Migrations

- Keep all schema changes as idempotent, ordered SQL files in `migrations/` (`NNN_name.sql`).
- Apply migrations via `python scripts/migrate.py` (supports `--dsn`, `DATABASE_URL`, and `.env` fallback); never mutate production schemas manually without recording in `schema_migrations`.

## 5. Mandatory Quality Gates

Run the full check suite before finishing any task:

```powershell
.\scripts\check.ps1
```

This runs, fail-fast and in order:
1. `ruff check src tests`
2. `ruff format --check src tests`
3. `mypy src tests` (`strict = true` in `pyproject.toml`)
4. `pytest -v`

Integration tests recreate a disposable database (`finance_ai_lab_test` by default, see `tests/db_support.py`) at the start of each pytest session; the name must end in `_test`. Parallel worktrees set `FINANCE_AI_LAB_TEST_DSN` to their own `*_test` database. Never point it at the dev database.
