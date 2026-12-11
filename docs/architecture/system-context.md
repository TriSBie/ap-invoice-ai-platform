# System Context & Trust Boundaries

```mermaid
flowchart LR
  subgraph External["External / Automation Zone"]
    Mail["Email / Webhook Upload"] --> N8N["n8n Workflow Engine"]
    Human["Maker / Checker / Admin"] --> HITL["Portal /hitl (và app React đang làm)"]
  end

  subgraph App["finance-ai-lab (Modular Monolith · FastAPI)"]
    MW["Middleware: X-Request-ID & Latency"]
    AUTH["Security: X-API-Key + RBAC + SoD"]
    AP["Module: finance_ap (Router -> Service -> Repo)"]
    AI["Module: ai_extraction (OCR/LLM + Token Log)"]
    ERP["Module: erp_integration (Outbox + Reconciliation API)"]
    MW --> AUTH --> AP
    AUTH --> AI
    AP --> ERP
  end

  subgraph Data["Persistence & Downstream"]
    PG[("PostgreSQL (NUMERIC, approval_logs append-only, Outbox)")]
    WORKER["ERP Outbox Worker (process riêng)"]
    LLM["Vision LLM / OCR Engine"]
    SAP["Corporate ERP / SAP"]
  end

  N8N -->|"HTTPS + X-API-Key (N8N_BOT)"| MW
  HITL -->|"PORTAL key + X-Actor-* (ADR-002: session cookie)"| MW
  AI -->|"httpx timeout + schema"| LLM
  AP --> PG
  ERP --> PG
  WORKER -->|"Claim SKIP LOCKED + lease + fencing"| PG
  WORKER -.->|"HTTP ngoài DB Tx + Idempotency-Key"| SAP
```

## Trust Boundaries
1. **n8n / Portal → FastAPI:** Mỗi client có API key riêng (`N8N_API_KEY`, `PORTAL_API_KEY`), so sánh constant-time trên bytes (`hmac.compare_digest`). **Key quyết định danh tính, không phải header:** key n8n luôn là `svc-n8n` / `N8N_BOT`, nên n8n không thể tự khai `CHECKER` để duyệt. Portal chuyển tiếp `X-Actor-Id` / `X-Actor-Role` cho `MAKER` / `CHECKER` / `ADMIN`. **Giới hạn hiện tại:** lab chưa có bước đăng nhập, danh tính Portal là tự khai, nên ai giữ portal key có thể đóng hai vai Maker/Checker. ADR-002 (Proposed) thay bằng session cookie `HttpOnly` có chữ ký, server lấy actor từ session; production nâng tiếp lên OIDC.
2. **LLM/OCR → Finance Domain:** Đầu ra AI được xem là **untrusted input** — bắt buộc đi qua Pydantic Schema (`extra="forbid"`) và tầng Deterministic Finance Validator trước khi lưu. Cổng tự động dùng **effective confidence**: điểm LLM tự báo bị hạ về 0 khi các phép cộng (subtotal − chiết khấu + VAT = tổng; tổng dòng hàng = subtotal) hoặc luật domain không đạt, vì LLM có thể đọc sai số mà vẫn tự báo 0.97.
3. **Finance Domain → ERP:** Không gọi HTTP ERP trong DB transaction; ghi vào bảng `erp_outbox` để worker đồng bộ có retry & đối soát. Claim đặt lease 300s; ghi kết quả có fencing theo `attempts`; dòng kẹt `PROCESSING` ở lần thử cuối chuyển `FAILED` ("ERP outcome unknown") thay vì gửi lại mù. Trần thử lại là `ERP_OUTBOX_MAX_ATTEMPTS`, dùng chung cho API và worker.

## Data Integrity Guards (ngoài trust boundary)
| Rủi ro | Chốt chặn | Vị trí |
| :--- | :--- | :--- |
| Nhiều hóa đơn cùng PO nộp đồng thời vượt ngân sách | Đọc lũy kế + quyết định + INSERT trong 1 transaction, khóa dòng PO `FOR NO KEY UPDATE` | `finance_ap/repository.py · create_invoice_matched_atomic` |
| Trả tiền trùng | Unique `(MST, mẫu số, ký hiệu, số)` → `409`; bản thiếu mẫu số/ký hiệu trùng MST + số → `NEEDS_FINANCE_REVIEW` | `migrations/007`, `finance_ap/service.py` |
| Sửa lịch sử duyệt | Trigger chặn `UPDATE`/`DELETE`/`TRUNCATE` trên `approval_logs` (production thêm: app role chỉ `SELECT`/`INSERT`) | `migrations/008` |
| SoD bị lách ở tầng app | `CHECK chk_invoices_sod` trong DB | `migrations/001` |

Khoảng hở đã biết: hai request đồng thời cùng MST + số hóa đơn, một có một không có ký hiệu, thuộc hai PO khác nhau (hoặc không PO) thì bước tìm nghi trùng không được tuần tự hóa.
