# ADR-001: Tiêu chuẩn Kiến trúc Modular Monolith & Tiền tệ Doanh nghiệp

- **Date:** 2026-12-09
- **Status:** Accepted

## 1. Context
Hệ thống cần phục vụ đồng thời nhiều mảng nghiệp vụ (Finance AP, trích xuất AI/OCR, tích hợp ERP Outbox) nhưng đội ngũ tinh gọn. Nếu tách ngay thành 4 microservice rời sẽ tăng mạnh chi phí vận hành và debug; ngược lại nếu viết phẳng hết vào 1 thư mục `app/` sẽ nhanh chóng thành spaghetti code không test được độc lập.

## 2. Decisions
1. **Modular Monolith với `src/` layout (PEP 621):**
   - Tách rõ `core/` (hạ tầng dùng chung: config, security, money, exceptions, middleware) khỏi `modules/<bounded_context>/` (`finance_ap`, `ai_extraction`, `erp_integration`).
   - Mỗi module tuân thủ ranh giới 4 lớp: `router.py` (HTTP mỏng, 0 logic nghiệp vụ) → `schemas.py` (DTO biên, `extra="forbid"`) → `service.py` (Pure domain logic, test không cần HTTP) → `repository.py` (Protocol persistence).
2. **App Factory (`create_app()`) + FastAPI `Annotated` DI:**
   - Khởi tạo ứng dụng qua `create_app(settings: Settings | None = None)`: test truyền `Settings` riêng, app gắn vào `dependency_overrides[get_settings]` nên không dùng global mutable state. Server chạy bằng `uvicorn --factory finance_ai_lab.main:create_app`.
   - *(Cập nhật 2026-12-10)* API key không có giá trị mặc định: thiếu key thì app dừng lúc khởi động.
3. **Chuẩn tiền tệ `Decimal` + `ROUND_HALF_UP`:**
   - Mọi tính toán tiền dùng `core/money.py` (`Decimal`), cấm `float`. Chốt `exchange_rate` và `base_total_vnd` ngay tại thời điểm ghi nhận chứng từ.
   - *(Cập nhật 2026-12-10)* Làm tròn theo số lẻ của từng loại tiền (ISO 4217): VND 0 số lẻ, USD/THB 2 số lẻ; `base_total_vnd` làm tròn tới đồng. Hóa đơn ngoại tệ bắt buộc gửi `exchange_rate` (khác 1).
   - *(Cập nhật 2026-12-10)* Mọi field tiền giới hạn `max_digits=18` để khớp `NUMERIC(18,2)`; phép tính chạy trong `MONEY_CONTEXT` (precision 50) nên giá trị lớn nhất được chấp nhận cũng không làm `quantize()` lỗi.
4. **Quy tắc `def` vs `async def` trong FastAPI:**
   - Handler chỉ chạy logic đồng bộ / CPU / DB driver sync dùng `def` (FastAPI đưa sang threadpool, không block Event Loop).
   - Handler thuần async non-blocking (như `httpx.AsyncClient`, `/health`) dùng `async def`.
5. **Cổng chất lượng bắt buộc (CI Quality Gates):**
   - Mọi thay đổi phải pass cả 3 cổng: `ruff check`, `mypy --strict`, `pytest` (tách `tests/unit` và `tests/integration`).

## 3. Consequences
- **Lợi ích:** Dễ mở rộng từng module, tách riêng được microservice AI nếu sau này tải GPU/OCR tăng cao, onboard dev mới nhanh nhờ cấu trúc thống nhất.
- **Đánh đổi:** Thêm một chút cấu trúc thư mục ban đầu so với 1 file script đơn lẻ — hoàn toàn xứng đáng cho phần mềm doanh nghiệp vận hành nhiều năm.
