# Enterprise Finance AP & AI Automation Lab (`finance-ai-lab`)

Nền tảng tự động hóa **Tiếp nhận, Trích xuất AI/OCR, Đối chiếu 3 chiều (PO–GRN–Invoice), Phê duyệt SoD & Đồng bộ ERP Outbox** xây dựng theo chuẩn **Modular Monolith doanh nghiệp** (Python 3.11+ / FastAPI / Pydantic v2 / PostgreSQL 16 / n8n / Docker).

---

## 1. Kiến trúc & 5 Milestones (M1–M5)

### Nguyên tắc cốt lõi

- **Modular Monolith 4 lớp** (`router -> schemas -> service -> repository`): biên giới module và tầng `core/` được khóa tự động bằng `tests/unit/test_architecture_boundaries.py`.
- **Zero Floating-Point Drift**: 100% tính toán tiền tệ (VND/USD/THB, chiết khấu, VAT, quy đổi `base_total_vnd`) dùng `decimal.Decimal` (`ROUND_HALF_UP`, `NUMERIC(18,2)` guard).
- **Fail-Closed Security & Trust Boundaries**:
  - **Trust Boundary #1 (Client -> API)**: `N8N_API_KEY` và `PORTAL_API_KEY` bắt buộc ≥ 32 ký tự, tách biệt, so sánh constant-time (`hmac.compare_digest`). Key nào gắn cứng danh tính nấy (`svc-n8n` không bao giờ tự nâng quyền `CHECKER`/`ADMIN`).
  - **Trust Boundary #2 (AI/OCR -> Domain)**: mọi JSON từ LLM/OCR đi qua Pydantic `extra="forbid"`, kiểm tra toán học `Decimal` và ngưỡng `AI_MIN_CONFIDENCE` áp lên **effective confidence**: điểm LLM tự báo bị hạ về 0 nếu số đọc ra không cộng khớp (subtotal − chiết khấu + VAT ≠ tổng, hoặc tổng dòng hàng ≠ subtotal) hay vi phạm luật domain. Lỗi hoặc điểm thấp tự động fallback `MANUAL_ENTRY` (không đoán, không trả 500).
- **Defense-in-Depth SoD & Audit**: luật tách quyền Maker/Checker (`created_by != approved_by`) được cưỡng chế ở cả `service.py` lẫn ràng buộc PostgreSQL, kết hợp Optimistic Locking (`version` / `409 Conflict`), Idempotency Key và `approval_logs` bất biến (trigger ở `migrations/008_approval_logs_immutable.sql` chặn `UPDATE`/`DELETE`/`TRUNCATE`).

### Lộ trình 5 Milestones

| Milestone | Phạm vi chính | Thành phần tiêu biểu |
| :--- | :--- | :--- |
| **M1 — Core & Validation** | Toán học tài chính `Decimal` đa tiền tệ, chuẩn hóa MST VN (`10` / `10-3`), Auth/RBAC fail-closed, cổng CI local | `core/`, `modules/finance_ap/`, `scripts/check.ps1` |
| **M2 — Ledger & 3-Way Match** | Lưu trữ PostgreSQL, đối chiếu PO–GRN–Invoice lũy kế trong 1 transaction có khóa PO, Idempotency Key, Optimistic Lock `409`, SoD hai tầng, chống trùng theo MST + mẫu số + ký hiệu + số hóa đơn (gắn cờ nghi trùng khi thiếu ký hiệu), bảng `erp_outbox` | `migrations/001..002`, `007`, `finance_ap/repository.py` |
| **M3 — AI Extraction & Eval** | Upload PDF/PNG/JPEG/TXT kiểm tra magic bytes, chống trùng SHA-256, provider `local`, `gemini` & OpenAI-compatible, FinOps metrics, confidence từ check xác định, bộ 8 golden invoices (đo `false_accept_count`) | `modules/ai_extraction/`, `migrations/003..004`, `evals/` |
| **M4 — n8n & HITL Portal** | Workflow n8n (Intake -> FastAPI -> Switch 4 nhánh -> Alert + Error Handler) và giao diện duyệt Human-in-the-Loop cho Maker/Checker | `workflows/n8n/`, portal `apps/hitl-react` + `apps/portal-bff` (trang `/hitl` cũ đã gỡ, ADR-003) |
| **M5 — ERP Worker & Docker** | Worker chạy Outbox Pattern đồng bộ ERP (`--once` / `--interval`), lease + fencing, retry tối đa `ERP_OUTBOX_MAX_ATTEMPTS` & reconciliation; đóng gói Docker multi-stage non-root & Compose `--profile full` | `modules/erp_integration/`, `Dockerfile`, `docker-compose.yml` |

---

## 2. Quickstart (Windows PowerShell)

```powershell
cd finance-ai-lab

# 1. Cài dependencies (gồm dev tools: pytest, ruff, mypy)
uv pip install --python .\.venv\Scripts\python.exe -e ".[dev]"

# 2. Tạo .env và điền 2 key ngẫu nhiên khác nhau (>= 32 ký tự)
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print('N8N_API_KEY=' + secrets.token_urlsafe(32)); print('PORTAL_API_KEY=' + secrets.token_urlsafe(32))"

# 3. Khởi động PostgreSQL 16 (port 5439, không đụng 5432)
docker compose up -d postgres

# 4. Chạy toàn bộ SQL migrations (có bảng schema_migrations chống chạy lặp)
.\.venv\Scripts\python.exe scripts\migrate.py

# 5. Chạy 4 cổng chất lượng bắt buộc (ruff check, ruff format, mypy strict, pytest)
#    Integration test tự DROP/CREATE DB riêng `finance_ai_lab_test` mỗi lần chạy (không đụng DB dev).
#    Chạy song song nhiều worktree: đặt FINANCE_AI_LAB_TEST_DSN tới DB khác, tên bắt buộc kết thúc `_test`.
.\scripts\check.ps1

# 6. Chạy API server (dùng --host 0.0.0.0 nếu gọi từ container n8n)
.\.venv\Scripts\uvicorn.exe --factory finance_ai_lab.main:create_app --host 0.0.0.0 --port 8000 --reload
```

> Thiếu `N8N_API_KEY` hoặc `PORTAL_API_KEY` (hoặc 2 key giống nhau) thì ứng dụng dừng ngay lúc khởi động (`ValidationError`).

---

## 3. Giao diện, Endpoints & Ma trận Xác thực

- **Finance AP Portal (HITL):** `http://127.0.0.1:3000` khi chạy `docker compose --profile full up` — soát xét hóa đơn `AUTO_VALIDATED` / `NEEDS_FINANCE_REVIEW`, trích xuất AI/OCR, Duyệt / Từ chối theo SoD, đồng bộ ERP.
  - `apps/hitl-react/`: React 19 + TypeScript + Redux Toolkit/RTK Query + React Router 8, type sinh từ OpenAPI, Vitest + MSW.
  - `apps/portal-bff/`: NestJS BFF — đăng nhập, phiên trong Redis (cookie `httpOnly`), chuyển tiếp `/api/v1/*` sang FastAPI kèm key và actor lấy từ phiên. Trình duyệt không giữ API key ([ADR-003](docs/adr/003-portal-bff.md)).
  - Chạy dev từng phần: xem README của hai thư mục trên.
- **Swagger / OpenAPI:** `http://127.0.0.1:8000/docs`
- **Health Check:** `http://127.0.0.1:8000/health`

| Client | Header gửi lên | Danh tính được gán |
| :--- | :--- | :--- |
| **n8n Automation** | `X-API-Key: <N8N_API_KEY>` | Cố định `svc-n8n` / `N8N_BOT` (bỏ qua mọi header role gửi kèm, không có quyền `APPROVE`) |
| **Portal qua BFF** | Trình duyệt chỉ gửi cookie phiên (`httpOnly`) + header `X-Portal-CSRF: 1` cho request đổi dữ liệu | BFF lấy actor/role từ phiên Redis và tự gắn `<PORTAL_API_KEY>` + `X-Actor-*` khi gọi FastAPI, nên SoD có hiệu lực thật (ADR-003, đã merge) |
| **Gọi API trực tiếp (dev/test)** | `X-API-Key: <PORTAL_API_KEY>` + `X-Actor-Id` + `X-Actor-Role` | `MAKER` / `CHECKER` / `ADMIN` (không được tự mạo danh `N8N_BOT`) |

> Giới hạn còn lại của portal: danh tính lab lấy từ file user của BFF (`config/dev-users.json`, production thay bằng OIDC), chưa có rate-limit đăng nhập; FastAPI vẫn publish cổng 8000 cho n8n (ADR-003 mục 3).

---

## 4. Tích hợp n8n (`workflows/n8n/`)

Ba workflow đã xuất sẵn dạng JSON sạch secret để import vào instance `n8n` local (`http://localhost:5678`):

- `workflows/n8n/ap-invoice-intake.workflow.json`: `Webhook Intake` -> `FastAPI AI Extract & Auto-Submit` (`POST /api/v1/ai-extraction/invoices?auto_submit=true`, retry 3 lần) -> `Switch` 4 nhánh (`AUTO_VALIDATED`, `NEEDS_FINANCE_REVIEW`, hóa đơn đã chốt để dedup không báo động, `MANUAL_ENTRY`) -> `Notify Ops / Finance` -> `Respond to Webhook`.
- `workflows/n8n/ap-invoice-error-handler.workflow.json`: `Error Trigger` -> `Format Incident` -> `Send Incident Alert`.
- `workflows/n8n/ap-invoice-email-intake.workflow.json`: `Email Trigger (IMAP)` -> tách/lọc đính kèm -> giải nén ZIP -> gom theo email ưu tiên XML -> POST webhook intake ở trên (IMAP secret chỉ nằm trong n8n Credentials; lab dùng GreenMail ở compose profile `mail`).

Hướng dẫn chi tiết cấu hình `.env` cho `n8n-lab` và kịch bản test bằng `curl.exe` (happy path, chống trùng SHA-256, `MANUAL_ENTRY` fallback) nằm tại `workflows/n8n/README.md`.

```powershell
curl.exe -sS -X POST `
  -F "file=@evals/golden_invoices/01_peb_usd_po_matched.txt;type=text/plain" `
  http://localhost:5678/webhook/ap-invoice-intake
```

---

## 5. ERP Outbox Worker & Đóng gói Docker

### Chạy ERP Outbox Worker cục bộ

```powershell
# Xử lý 1 đợt các sự kiện PENDING trong erp_outbox rồi thoát (phù hợp cron / test)
.\.venv\Scripts\python.exe -m finance_ai_lab.modules.erp_integration.worker --once

# Chạy liên tục dạng daemon, poll mỗi 10 giây
.\.venv\Scripts\python.exe -m finance_ai_lab.modules.erp_integration.worker --interval 10
```

- Số lần thử tối đa lấy từ `ERP_OUTBOX_MAX_ATTEMPTS` (mặc định 5), dùng chung cho API `/outbox/dispatch` và worker; cờ `--max-attempts` của worker ghi đè.
- Worker chết giữa lúc gửi: dòng `PROCESSING` hết lease (300s) được claim lại; nếu đó đã là lần thử cuối thì chuyển `FAILED` với lỗi "ERP outcome unknown" để người kiểm ERP trước khi bấm Retry (không gửi lại mù).
- `GET /api/v1/erp-integration/reconciliation`: `in_sync` chỉ đúng khi không có outbox `FAILED` và không có hóa đơn orphan. Orphan = hóa đơn `APPROVED` mà không có dòng outbox, hoặc outbox đã `SENT` nhưng hóa đơn chưa `POSTED_TO_ERP`, hoặc outbox `PROCESSING` đã hết lease.

### Chạy trọn bộ stack bằng Docker Compose (`--profile full`)

File `Dockerfile` dùng multi-stage `python:3.11-slim`, chạy dưới user non-root `appuser`, có `HEALTHCHECK` tới `/health`. Service `postgres` mặc định vẫn giữ nguyên để không ảnh hưởng luồng dev local; khi muốn chạy đồng thời `postgres` + `redis` + `migrate` + `api` + `erp-worker` + `portal` (React + BFF tại `http://127.0.0.1:3000`; thêm `SESSION_SECRET` vào `.env`):

```powershell
# Đảm bảo đã có file .env hợp lệ và đã chạy migrate
docker compose --profile full up -d --build

# Xem trạng thái & log
docker compose --profile full ps
docker compose --profile full logs -f api erp-worker
```

---

## 6. Cấu trúc thư mục

```text
finance-ai-lab/
├── apps/hitl-react/            # Portal React 19 + Redux Toolkit + React Router (xem README riêng)
├── apps/portal-bff/            # NestJS BFF: đăng nhập, phiên Redis, proxy /api/v1 (xem README riêng)
├── docs/
│   ├── prd/                    # Product Requirements (Personas, SoD, KPIs)
│   ├── adr/                    # Architecture Decision Records
│   ├── architecture/           # System Context & Trust Boundaries
│   └── lab-notes.html          # Tài liệu ôn tập tương tác
├── evals/
│   ├── expected_manifest.json  # Kỳ vọng chuẩn cho bộ Eval AI
│   └── golden_invoices/        # 8 hóa đơn mẫu (USD/VND/THB, lỗi VAT, ảnh mờ, prompt injection, 2 ca đọc sai số)
├── migrations/                 # SQL migrations có phiên bản (001..008)
├── scripts/
│   ├── check.ps1               # Quality gates: ruff check/format, mypy strict, pytest
│   ├── export_openapi.py       # Xuất OpenAPI (không cần server/DB) cho type của frontend
│   └── migrate.py              # Migration runner idempotent
├── src/finance_ai_lab/
│   ├── core/                   # config, db, money, security, exceptions, middleware
│   └── modules/
│       ├── finance_ap/         # AP Ledger, 3-Way Match, SoD, Approval Logs
│       ├── ai_extraction/      # OCR/Vision LLM, Pydantic Firewall, SHA-256 Dedup, Eval
│       └── erp_integration/    # Transactional Outbox Worker & ERP Reconciliation
├── tests/
│   ├── db_support.py           # Tạo lại DB *_test cho integration + helper allow_audit_purge
│   ├── unit/                   # Pure domain, architecture boundaries, evals, n8n JSON tests
│   └── integration/            # FastAPI contract, PostgreSQL repository & hardening tests
├── workflows/n8n/              # Export JSON workflow n8n + Runbook tiếng Việt
├── Dockerfile                  # Multi-stage python:3.11-slim, non-root appuser, HEALTHCHECK
└── docker-compose.yml          # postgres mặc định + profile "full" (api + erp-worker)
```
