# PRD-001: Tự động hóa Tiếp nhận, Đối chiếu & Phê duyệt Hóa đơn AP / Đề nghị thanh toán

- **Owner:** IT Enterprise Applications / Finance Ops
- **Status:** Active (M1–M5 complete — Demo & Mock Interview phase; chi tiết tiến độ trong `LAB.milestones` tại `docs/lab-notes.html`)
- **Target Domain:** Doanh nghiệp sản xuất – xây dựng đa dự án (B2B, đa tiền tệ VND/USD/THB)

## 1. Problem Statement (Bài toán nghiệp vụ)
Phòng Mua hàng và Kế toán công nợ phải trả (**Accounts Payable — AP**) mỗi ngày tiếp nhận hàng chục đến hàng trăm hóa đơn nhà cung cấp và đề nghị thanh toán qua Email/PDF. Nhân sự phải:
1. Gõ tay từng dòng hàng, MST, VAT, tỷ giá vào hệ thống nội bộ / ERP.
2. Tự kiểm tra cộng trừ, đối chiếu thủ công với Đơn đặt hàng (**PO**) và Phiếu nhập kho (**GRN**).
3. Gửi email qua lại để xin duyệt nhiều cấp, dễ sót đơn quá hạn hoặc khó truy vết khi kiểm toán.

## 2. Personas & Segregation of Duties (SoD)
| Vai trò (`ActorRole`) | Trách nhiệm | Giới hạn kiểm soát (SoD) |
| :--- | :--- | :--- |
| `MAKER` (Nhân viên/Mua hàng) | Tạo đề nghị thanh toán, tải chứng từ, chỉnh sửa bản nháp | **Không được** tự duyệt chứng từ do chính mình tạo |
| `CHECKER` (Kế toán AP / Trưởng phòng) | Soát lỗi sai lệch, đối chiếu PO–GRN–Invoice, Duyệt / Từ chối | Chỉ duyệt đơn do người khác tạo (`created_by != actor_id`) |
| `N8N_BOT` (Automation Service) | Tự động đẩy chứng từ từ Email/Webhook vào pipeline trích xuất | Không có quyền `APPROVE` chứng từ tài chính |
| `ADMIN` (IT / Finance Admin) | Quản trị danh mục, đối soát Outbox ERP lỗi, retry | Các bước của hóa đơn (SUBMITTED / APPROVED / REJECTED / POSTED_TO_ERP) ghi vào `approval_logs` append-only (migration 008). Retry thành công ghi `ERP_OUTBOX_RETRIED` cùng transaction với cập nhật outbox (migration 010). |

## 3. Functional Scope (Theo từng chặng)
- **Milestone 1 (Day 1 — Done):** API Validation tài chính dùng `Decimal` (đa tiền tệ, chiết khấu, VAT), RBAC + Service API Key, tách lớp Domain/Service/Router, bộ quality gates (`ruff`, `mypy`, `pytest`).
- **Milestone 2 (Day 2):** Lưu trữ PostgreSQL (`purchase_orders`, `invoices`, `approval_logs`, `erp_outbox`), 3-Way Matching, Idempotency key, Optimistic Lock `409`, luật SoD.
  - *Acceptance:* kiểm tra SoD lấy `created_by` từ bản ghi `invoices` trong DB, không nhận từ request body (Day 1 còn tin payload).
  - *Acceptance:* khóa chống trùng dùng `vendor_tax_code` đã chuẩn hóa (`0301234567` hoặc `0301234567-001`).
- **Milestone 3 (Day 3):** Microservice trích xuất AI/OCR ép Pydantic JSON Schema, ghi nhận token/cost/latency, bộ Eval 6 mẫu hóa đơn, fallback `MANUAL_ENTRY`.
  - *Bổ sung 2026-12-11:* cổng tự động dùng effective confidence từ check xác định (không tin riêng điểm LLM tự báo); eval 8 mẫu, `false_accept_count = 0`; trích xuất thêm mẫu số / ký hiệu.
- **Milestone 4 (Day 4–5):** Workflow `n8n` (Webhook → FastAPI → nhánh duyệt → Telegram/Discord → Error Workflow) + UI duyệt Human-in-the-Loop.
- **Milestone 5:** ERP Outbox worker (lease, fencing, backoff, tối đa `ERP_OUTBOX_MAX_ATTEMPTS`), API đối soát `in_sync` + orphan, Docker Compose.
- **Kế tiếp:** Portal React + NestJS BFF + Redis theo ADR-003 đã tích hợp vào `main` (merge `18afd27`; danh tính Portal lấy từ phiên, `/hitl` cũ đã gỡ). Luồng XML/OCR/email theo PRD-002 đã triển khai, chỉ còn T-208 (ảnh chụp điện thoại). Tích hợp Odoo đang hoãn.

## 4. Non-Functional Requirements (NFRs & Audit)
- **Zero Floating-Point Drift:** 100% tính toán tiền tệ dùng `Decimal` (`ROUND_HALF_UP`) và `NUMERIC(18,2)` trong DB.
- **Zero Duplicate Payments:** Chặn trùng chứng từ theo `(vendor_tax_code, invoice_template_code, invoice_series, invoice_no)` (mẫu số + ký hiệu theo NĐ 123/2020; hóa đơn không có hai trường này vẫn chặn theo `(vendor_tax_code, invoice_no)`) và `idempotency_key`. Cùng MST + số mà một bản thiếu mẫu số/ký hiệu thì không chặn cứng nhưng gắn cờ nghi trùng và bắt buộc `NEEDS_FINANCE_REVIEW`.
- **Immutability:** Hóa đơn ở trạng thái `APPROVED` / `POSTED_TO_ERP` không cho phép sửa đè hoặc xóa cứng; `approval_logs` chỉ được thêm dòng (trigger migration 008).
- **Concurrency:** Đối chiếu 3 chiều tuần tự theo PO (khóa dòng PO), không để các hóa đơn nộp đồng thời cùng vượt ngân sách.
- **Traceability:** Mọi HTTP request mang `X-Request-ID`; mọi lỗi trả format thống nhất, không lộ stack trace.

## 5. Business KPIs (Tiêu chí thành công)
- Giảm ≥ 60% thời gian nhập liệu thủ công mỗi hóa đơn.
- 100% hóa đơn lệch toán học hoặc lệch PO được chặn trước khi ghi vào ERP (`NEEDS_FINANCE_REVIEW`).
- 0 ca vi phạm SoD hoặc ghi trùng bút toán sang ERP.
