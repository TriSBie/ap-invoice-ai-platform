# Enterprise Finance AP & AI Automation Lab (`finance-ai-lab`)

Nền tảng tự động hóa **Tiếp nhận, Trích xuất AI/OCR, Đối chiếu 3 chiều (PO–GRN–Invoice), Phê duyệt SoD & Đồng bộ ERP Outbox** xây dựng theo chuẩn **Modular Monolith doanh nghiệp** (Python 3.11+ / FastAPI / Pydantic v2 / PostgreSQL 16 / Redis / React + NestJS BFF / n8n / Docker / kind local).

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
| **M2 — Ledger & 3-Way Match** | Lưu trữ PostgreSQL, đối chiếu PO–GRN–Invoice lũy kế trong 1 transaction có khóa PO, Idempotency Key, Optimistic Lock `409`, SoD hai tầng, chống trùng theo MST + mẫu số + ký hiệu + số hóa đơn (gắn cờ nghi trùng khi thiếu ký hiệu), bảng `erp_outbox` | `migrations/001..011`, `finance_ap/repository.py` |
| **M3 — AI Extraction & Eval** | Upload PDF/PNG/JPEG/TXT/XML kiểm tra magic bytes, chống trùng SHA-256, provider `local`, `gemini`, OpenAI-compatible, `ocr_gemini` (Tesseract local) và XML ký số, FinOps metrics (model lạ báo cost unknown), confidence từ check xác định, bộ 8 golden invoices + bộ dữ liệu giả lập einvoice (đo `false_accept_count` theo từng trường) | `modules/ai_extraction/` (gồm `einvoice_xml.py`), `migrations/003..004`, `evals/` |
| **M4 — n8n & HITL Portal** | Workflow n8n (Intake -> FastAPI -> Switch 4 nhánh -> Alert + Error Handler; Email Intake IMAP/GreenMail -> webhook intake) và giao diện duyệt Human-in-the-Loop cho Maker/Checker | `workflows/n8n/`, portal `apps/hitl-react` + `apps/portal-bff` (trang `/hitl` cũ đã gỡ, ADR-003) |
| **M5 — ERP Worker & Docker** | Worker chạy Outbox Pattern đồng bộ ERP (`--once` / `--interval`), lease + fencing, retry tối đa `ERP_OUTBOX_MAX_ATTEMPTS` & reconciliation; đóng gói Docker multi-stage non-root & Compose `--profile full` (gồm portal + redis) | `modules/erp_integration/`, `Dockerfile`, `docker-compose.yml` |
| **M6 — EInvoice/OCR/Email & Hardening** | PRD-002: XML ký số là đường chính, OCR dự phòng, eval theo trường; email intake qua GreenMail. Hardening: FinOps unknown-cost, `/ready`, advisory lock cho migration, harness phục hồi mail (K0), diễn tập restore (K1), triển khai kind local (K2) | `einvoice_xml.py`, `providers.py` (`ocr_gemini`), `tests/e2e/mail_recovery/`, `deploy/k8s/`, `docs/backlog-report.md` |

---

## 2. Quickstart (Windows PowerShell)

```powershell
cd finance-ai-lab

# 1. Cài dependencies (dev tools: pytest, ruff, mypy; eval extras: bộ sinh/chấm dữ liệu einvoice)
uv pip install --python .\.venv\Scripts\python.exe -e ".[dev,eval]"

# 2. Tạo .env và điền các key ngẫu nhiên khác nhau (>= 32 ký tự; SESSION_SECRET cho Portal BFF khi chạy full profile)
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print('N8N_API_KEY=' + secrets.token_urlsafe(32)); print('PORTAL_API_KEY=' + secrets.token_urlsafe(32)); print('SESSION_SECRET=' + secrets.token_urlsafe(48))"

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

Chạy trọn bộ bằng Docker (bỏ qua bước 4 và 6): `docker compose --profile full up -d --build` rồi mở portal tại `http://127.0.0.1:3000`. Hoặc chạy trên kind local: `.\scripts\kind-up.ps1` (xem mục 5).

> Thiếu `N8N_API_KEY` hoặc `PORTAL_API_KEY` (hoặc 2 key giống nhau) thì ứng dụng dừng ngay lúc khởi động (`ValidationError`).

---

## 3. Giao diện, Endpoints & Ma trận Xác thực

- **Finance AP Portal (HITL):** `http://127.0.0.1:3000` khi chạy `docker compose --profile full up` — soát xét hóa đơn `AUTO_VALIDATED` / `NEEDS_FINANCE_REVIEW`, trích xuất AI/OCR, Duyệt / Từ chối theo SoD, đồng bộ ERP.
  - `apps/hitl-react/`: React 19 + TypeScript + Redux Toolkit/RTK Query + React Router 8, type sinh từ OpenAPI, Vitest + MSW.
  - `apps/portal-bff/`: NestJS BFF — đăng nhập, phiên trong Redis (cookie `httpOnly`), chuyển tiếp `/api/v1/*` sang FastAPI kèm key và actor lấy từ phiên. Trình duyệt không giữ API key ([ADR-003](docs/adr/003-portal-bff.md)).
  - Chạy dev từng phần: xem README của hai thư mục trên.
- **Swagger / OpenAPI:** `http://127.0.0.1:8000/docs`
- **Health Check:** `http://127.0.0.1:8000/health`
- **Readiness Check:** `http://127.0.0.1:8000/ready` — 200 chỉ khi DB trả lời được `SELECT 1` (503 khi chưa cấu hình/không tới được DB); `/health` thuần liveness. Kubernetes dùng `/ready` làm readiness probe và `/health` làm liveness probe (mục 5).

| Client | Header gửi lên | Danh tính được gán |
| :--- | :--- | :--- |
| **n8n Automation** | `X-API-Key: <N8N_API_KEY>` | Cố định `svc-n8n` / `N8N_BOT` (bỏ qua mọi header role gửi kèm, không có quyền `APPROVE`) |
| **Portal qua BFF** | Trình duyệt chỉ gửi cookie phiên (`httpOnly`) + header `X-Portal-CSRF: 1` cho request đổi dữ liệu | BFF lấy actor/role từ phiên Redis và tự gắn `<PORTAL_API_KEY>` + `X-Actor-*` khi gọi FastAPI, nên SoD có hiệu lực thật (ADR-003, đã merge) |
| **Gọi API trực tiếp (dev/test)** | `X-API-Key: <PORTAL_API_KEY>` + `X-Actor-Id` + `X-Actor-Role` | `MAKER` / `CHECKER` / `ADMIN` (không được tự mạo danh `N8N_BOT`) |

> Giới hạn còn lại của portal: danh tính lab lấy từ file user của BFF (`config/dev-users.json`, production thay bằng OIDC), chưa có rate-limit đăng nhập; FastAPI vẫn publish cổng 8000 cho n8n (ADR-003 mục 3).

> **Trạng thái & giới hạn đã biết:** ERP mặc định là client mô phỏng (`SimulatedErpClient`, mục 5); T-208 (ảnh chụp điện thoại) chưa thực hiện; lookup nghi trùng chưa serialize giữa các invoice khác PO (gap đã ghi nhận trong code); email đã đọc không tự fetch lại — phục hồi bằng n8n execution retry từ binary đã giữ. Chi tiết và nhật ký triển khai: `docs/backlog-report.md`.

---

## 4. Tích hợp n8n (`workflows/n8n/`)

Ba workflow đã xuất sẵn dạng JSON sạch secret để import vào instance `n8n` local (`http://localhost:5678`):

- `workflows/n8n/ap-invoice-intake.workflow.json`: `Webhook Intake` -> `FastAPI AI Extract & Auto-Submit` (`POST /api/v1/ai-extraction/invoices?auto_submit=true`, retry 3 lần) -> `Switch` 4 nhánh (`AUTO_VALIDATED`, `NEEDS_FINANCE_REVIEW`, hóa đơn đã chốt để dedup không báo động, `MANUAL_ENTRY`) -> `Notify Ops / Finance` -> `Respond to Webhook`.
- `workflows/n8n/ap-invoice-error-handler.workflow.json`: `Error Trigger` -> `Format Incident` -> `Send Incident Alert`.
- `workflows/n8n/ap-invoice-email-intake.workflow.json`: `Email Trigger (IMAP)` -> tách/lọc đính kèm -> giải nén ZIP -> gom theo email ưu tiên XML -> POST webhook intake ở trên (IMAP secret chỉ nằm trong n8n Credentials; lab dùng GreenMail ở compose profile `mail`). Lab mail: `docker compose --profile mail up -d greenmail` rồi `python scripts/send_test_emails.py`; khi API gián đoạn, phục hồi bằng **n8n execution retry** từ binary đã giữ (đánh dấu lại thư chưa đọc không kích hoạt lại — trigger theo dõi UID cuối). Harness chứng minh: `tests/e2e/mail_recovery/`.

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
- Mặc định worker dùng `SimulatedErpClient` (không gọi ERP thật); chỉ khi truyền `--erp-endpoint <url>` mới gửi HTTP kèm `Idempotency-Key`. Trạng thái `POSTED_TO_ERP` trên dữ liệu mô phỏng chưa phải hạch toán ERP thật.

### Chạy trọn bộ stack bằng Docker Compose (`--profile full`)

File `Dockerfile` dùng multi-stage `python:3.11-slim`, chạy dưới user non-root `appuser`, có `HEALTHCHECK` tới `/health`. Các service `postgres` và `redis` mặc định vẫn giữ nguyên để không ảnh hưởng luồng dev local; khi muốn chạy đồng thời `postgres` + `redis` + `migrate` + `api` + `erp-worker` + `portal` (React + BFF tại `http://127.0.0.1:3000`; thêm `SESSION_SECRET` vào `.env`):

```powershell
# Đảm bảo đã có file .env hợp lệ và đã chạy migrate
docker compose --profile full up -d --build

# Xem trạng thái & log
docker compose --profile full ps
docker compose --profile full logs -f api erp-worker
```

### Chạy trên Kubernetes local (kind)

Manifest nằm ở `deploy/k8s/` (base + overlay `local`): PostgreSQL StatefulSet/PVC, Redis, migration Job, API, ERP worker và Portal BFF — không có Ingress hay NodePort, chỉ truy cập qua port-forward loopback. Script `scripts/kind-up.ps1` build/load image local vào cluster `finance-ai-lab`, cài Secret từ `.env` local (không in giá trị), rồi áp dụng theo thứ tự **DB -> migration Job -> workloads** (Kubernetes không có `depends_on`) và chờ rollout:

```powershell
.\scripts\kind-up.ps1
kubectl port-forward svc/finance-ai-lab-portal 3000:3000 -n finance-ai-lab   # http://127.0.0.1:3000
kubectl port-forward svc/finance-ai-lab-api 8000:8000 -n finance-ai-lab       # http://127.0.0.1:8000/ready
kind delete cluster --name finance-ai-lab                                     # phá toàn bộ cluster local
```

Cluster cấu hình `AI_PROVIDER=local` (không tốn quota). Kind một node chỉ chứng minh rollout/restart/thứ tự migration, không chứng minh high availability.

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
│   ├── study/                  # Bài học theo module + nhật ký thay đổi
│   ├── project-flow.md         # Toàn bộ luồng nghiệp vụ đầu-cuối + lộ trình ôn tập theo project
│   ├── manual-az.md            # Chạy project từ đầu đến cuối bằng tay (0 → web chạy được)
│   ├── backlog-report.md       # Backlog, review free-tier & nhật ký triển khai K0–K2
│   └── lab-notes.html          # Tài liệu ôn tập tương tác
├── evals/
│   ├── expected_manifest.json  # Kỳ vọng chuẩn cho bộ Eval AI
│   ├── golden_invoices/        # 8 hóa đơn mẫu (USD/VND/THB, lỗi VAT, ảnh mờ, prompt injection, 2 ca đọc sai số)
│   ├── einvoice/               # Spec sinh dữ liệu XML/OCR giả lập (generated/ và .pki/ được gitignore)
│   └── reports/                # Báo cáo eval OCR/e-invoice (cache thô được gitignore)
├── migrations/                 # SQL migrations có phiên bản (001..011)
├── scripts/
│   ├── check.ps1               # Quality gates: ruff check/format, mypy strict, pytest
│   ├── export_openapi.py       # Xuất OpenAPI (không cần server/DB) cho type của frontend
│   ├── kind-up.ps1             # Dựng stack trên kind local theo thứ tự DB -> migration -> workloads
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
│   ├── integration/            # FastAPI contract, PostgreSQL repository & hardening tests
│   └── e2e/                    # Harness E2E cô lập: mail recovery + restore drill (không collect bởi pytest thường)
├── deploy/k8s/                 # Manifest Kubernetes cho kind local (base + overlay local)
├── workflows/n8n/              # Export JSON workflow n8n + Runbook tiếng Việt
├── Dockerfile                  # Multi-stage python:3.11-slim, non-root appuser, HEALTHCHECK
└── docker-compose.yml          # postgres + redis mặc định; profile "full": migrate/api/erp-worker/portal; profile "mail": greenmail
```
