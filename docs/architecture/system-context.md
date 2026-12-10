# System Context & Trust Boundaries

```mermaid
flowchart LR
  subgraph External["External / Automation Zone"]
    Mail["Email / Portal Upload"] --> N8N["n8n Workflow Engine"]
  end

  subgraph App["finance-ai-lab (Modular Monolith · FastAPI)"]
    MW["Middleware: X-Request-ID & Latency"]
    AUTH["Security: X-API-Key + RBAC + SoD"]
    AP["Module: finance_ap (Router -> Service -> Repo)"]
    AI["Module: ai_extraction (OCR/LLM + Token Log)"]
    ERP["Module: erp_integration (Outbox Staging)"]
    MW --> AUTH --> AP
    AUTH --> AI
    AP --> ERP
  end

  subgraph Data["Persistence & Downstream"]
    PG[("PostgreSQL (NUMERIC, Audit, Outbox)")]
    LLM["Vision LLM / OCR Engine"]
    SAP["Corporate ERP / SAP"]
  end

  N8N -->|"HTTPS + X-API-Key"| MW
  AI -->|"httpx timeout + schema"| LLM
  AP --> PG
  ERP --> PG
  ERP -.->|"Async Idempotent Sync"| SAP
```

## Trust Boundaries
1. **n8n / Portal → FastAPI:** Mỗi client có API key riêng (`N8N_API_KEY`, `PORTAL_API_KEY`), so sánh constant-time trên bytes (`hmac.compare_digest`). **Key quyết định danh tính, không phải header:** key n8n luôn là `svc-n8n` / `N8N_BOT`, nên n8n không thể tự khai `CHECKER` để duyệt. Chỉ Portal (đã xác thực người dùng bằng SSO) được chuyển tiếp `X-Actor-Id` / `X-Actor-Role` cho `MAKER` / `CHECKER` / `ADMIN`. Production thay header bằng token OIDC có chữ ký.
2. **LLM/OCR → Finance Domain:** Đầu ra AI được xem là **untrusted input** — bắt buộc đi qua Pydantic Schema (`extra="forbid"`) và tầng Deterministic Finance Validator trước khi lưu.
3. **Finance Domain → ERP:** Không gọi HTTP ERP trong DB transaction; ghi vào bảng `erp_outbox` để worker đồng bộ có retry & đối soát.
