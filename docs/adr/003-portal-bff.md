# ADR-003: Portal BFF (NestJS + Redis) giữa React và FastAPI

- **Date:** 2026-12-11
- **Status:** Implemented trên nhánh `feat/portal-bff`. Cạnh tranh với ADR-002 (Proposed), cần chốt một trước khi merge (xem mục 4)

## 1. Context

`system-context.md` (trust boundary #1) quy định chỉ "Portal đã xác thực người dùng" được chuyển tiếp `X-Actor-Id` / `X-Actor-Role`. Trước ADR này chưa có portal như vậy:

- Trang `/hitl` và bản React đầu tiên bắt người dùng nhập `PORTAL_API_KEY` và **tự chọn vai trò**. Key nằm trong `sessionStorage`, script nào trên trang cũng đọc được.
- Ai có key đều xưng được `ADMIN`, nên SoD và RBAC của backend chỉ đúng khi người dùng trung thực.

## 2. Decisions

1. **Thêm `apps/portal-bff` (NestJS 12 trên Express 5)** làm Backend-for-Frontend. Trình duyệt chỉ gọi BFF cùng origin:
   - `POST /auth/login`, `GET /auth/me`, `POST /auth/logout`;
   - `/api/v1/*` được stream sang FastAPI.

   FastAPI **không đổi**: nó vẫn tin key PORTAL, giờ key đó chỉ nằm ở BFF.
2. **Phiên trong Redis, cookie `httpOnly; SameSite=Strict`.**
   - Login đổi session id (chống session fixation). Logout xoá phiên trong Redis, nên cookie bị sao chép cũng vô hiệu.
   - Idle timeout trượt, mặc định 30 phút.
   - Redis lỗi thì **fail-closed**: trả 503 `SESSION_STORE_UNAVAILABLE`, không fallback sang bộ nhớ.
3. **Danh tính chỉ lấy từ phiên.** Proxy dùng allowlist header: `Cookie`, `X-API-Key`, `X-Actor-*` do trình duyệt gửi đều bị bỏ, BFF tự gắn key và actor. Chỉ path `/api/v1/*` được chuyển tiếp, sau khi đã chuẩn hoá `..`.
4. **CSRF hai lớp:** `SameSite=Strict`, cộng thêm header bắt buộc `X-Portal-CSRF: 1` cho mọi request thay đổi trạng thái.
5. **Lỗi upstream không được gây vòng lặp đăng nhập.**
   - FastAPI trả 401 nghĩa là BFF cấu hình sai key, nên BFF đổi thành 502 `UPSTREAM_AUTH_FAILED` và giữ phiên.
   - Mất kết nối trả 502, quá thời gian trả 504.
   - `UPSTREAM_TIMEOUT_MS` mặc định 150 s, lớn hơn `AI_TIMEOUT_SECONDS` tối đa là 120 s.
6. **Proxy tự viết bằng `node:http` thay vì `http-proxy-middleware`.** Muốn đổi 401 thành 502 thì thư viện kia phải buffer toàn bộ response (`responseInterceptor`). Tự viết thì vẫn stream được, và kiểm soát được allowlist header cả hai chiều. Không có body parser trước `/api`, nên JSON và file upload đi qua nguyên byte.
7. **Mật khẩu lab dùng `crypto.scrypt`** (N=2^15, r=8, p=3 theo OWASP), không phụ thuộc native add-on. Username không tồn tại vẫn tốn một lần hash, để thời gian phản hồi không lộ username nào có thật.
8. **Gỡ trang `/hitl`.** Portal duy nhất là React + BFF. Link trong cảnh báo n8n trỏ tới `PORTAL_BASE_URL`.

## 3. Consequences

- **Lợi ích:**
  - Trình duyệt không giữ secret.
  - Vai trò do server quyết định, nên SoD và RBAC có ý nghĩa thật.
  - Một origin cho page và API: không cần CORS, cookie là first-party.
  - Envelope lỗi giống FastAPI, nên React xử lý một kiểu lỗi duy nhất.
- **Đánh đổi:**
  - Thêm một tiến trình Node và một Redis cần vận hành.
  - Mỗi request đi thêm một hop.
- **Giới hạn còn lại:**
  - Danh tính đến từ file user lab (`config/dev-users.json`). Production thay `UserDirectory` bằng OIDC (Keycloak/Entra ID); phần còn lại của BFF chỉ thấy `PortalActor` nên không đổi.
  - Chưa có rate limit cho login và chưa có hạn tuyệt đối cho phiên.
  - FastAPI vẫn publish cổng 8000 cho n8n. Production chỉ mở cổng BFF; n8n gọi FastAPI qua mạng nội bộ.

## 4. Quan hệ với ADR-002 (Proposed)

ADR-002 giải cùng bài toán, nhưng đặt phiên ngay trong FastAPI: bảng `portal_users`, cookie ký HMAC, và trả `400 ACTOR_HEADERS_NOT_ALLOWED` khi request Portal có `X-Actor-*`. Hai phương án loại trừ nhau. Riêng mục 2.5 của ADR-002 sẽ chặn đúng các header BFF này gửi lên.

| | ADR-002 (session trong FastAPI) | ADR-003 (BFF) |
| :-- | :-- | :-- |
| Thêm thành phần | 1 bảng + 1 secret | 1 tiến trình Node + Redis |
| Sửa FastAPI | `core/security.py`, migration, contract Portal đổi | Không |
| Thu hồi phiên | `session_version` trong DB | Xoá key trong Redis |
| Thể hiện kỹ năng theo JD | Python/FastAPI | Node/NestJS/Express + Redis |
| Đường lên OIDC | Login trong FastAPI | BFF làm OIDC client, FastAPI nhận token sau |

Nếu chọn ADR-003, ADR-002 chuyển sang Rejected. Bước tăng cứng hợp lý sau đó là FastAPI chỉ nhận portal key từ mạng nội bộ (hoặc mTLS) thay vì dựa vào việc giữ bí mật key.
