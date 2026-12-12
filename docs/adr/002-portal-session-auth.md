# ADR-002: Xác thực người dùng Portal bằng session cookie, bỏ danh tính tự khai

- **Date:** 2026-12-11
- **Status:** Superseded (2026-12-12) bởi ADR-003 trên nhánh `feat/portal-bff`.
- **Owner đề xuất:** backend làm phần API + `/hitl`; phiên React làm phần `apps/hitl-react` cùng đợt

Hướng tích hợp đã chọn là React + NestJS BFF + Redis. BFF lấy actor từ phiên và giữ `PORTAL_API_KEY` ở phía server, nên có thể giữ hợp đồng FastAPI và tích hợp n8n hiện tại. Nhánh Portal đã tích hợp vào `main` ngày 2026-12-12 (merge `18afd27`); bản `/hitl` vanilla đã gỡ, portal duy nhất là React + BFF tại cổng 3000.

## 1. Context

Hiện tại Portal gọi API bằng `PORTAL_API_KEY` dùng chung, kèm `X-Actor-Id` và `X-Actor-Role` do trình duyệt tự gửi (`core/security.py:64-103`). Hệ quả:

- **SoD chưa có hiệu lực thật.** Ai có portal key cũng có thể tạo hóa đơn với `X-Actor-Id: a` rồi duyệt với `X-Actor-Id: b`, `X-Actor-Role: CHECKER`. Ràng buộc `created_by != approved_by` ở service và DB đều đúng, nhưng danh tính đưa vào chúng là tự khai.
- **Secret nằm trong trình duyệt.** `/hitl` và app React (`shared/session/session.ts`) giữ portal key trong `sessionStorage`, script nào trên trang cũng đọc được.
- Comment trong code đã ghi hướng production: "OIDC session held by a BFF (httpOnly cookie)". ADR này chốt cách làm cho lab theo đúng hướng đó.

## 2. Decision (đề xuất)

### 2.1 Luồng

1. `POST /api/v1/auth/login` nhận `{ "username", "password" }`. Server tra bảng `portal_users`, kiểm mật khẩu, trả `204` kèm cookie phiên.
2. Mọi request của Portal chỉ mang cookie đó. Server lấy `actor_id` và `role` **từ session**, không từ header.
3. `GET /api/v1/auth/me` trả `{ actor_id, role, expires_at }` để UI hiển thị và phân quyền nút bấm.
4. `POST /api/v1/auth/logout` xóa cookie.
5. n8n giữ nguyên: `X-API-Key: <N8N_API_KEY>` luôn là `svc-n8n` / `N8N_BOT`.

### 2.2 Session cookie

- Tên `fal_session`, thuộc tính `HttpOnly; SameSite=Strict; Path=/api; Secure` (bỏ `Secure` khi `APP_ENV=local` qua HTTP).
- Giá trị: token ký HMAC-SHA256 bằng stdlib (`hmac`, `base64`, `json`), nội dung `{ "sub", "role", "iat", "exp", "ver" }`, hạn 8 giờ. Khóa ký là `PORTAL_SESSION_SECRET` (≥ 32 ký tự, không mặc định, fail-closed như các key hiện có).
- `ver` khớp cột `session_version` của user. Tăng cột này để thu hồi mọi phiên của user (khóa tài khoản, đổi quyền) mà không cần lưu session phía server.
- Không thêm thư viện JWT: chỉ một bên ký và một bên kiểm, stdlib là đủ.

### 2.3 CSRF

Cookie tự đi kèm request nên các request đổi dữ liệu (`POST`/`PUT`/`PATCH`/`DELETE`) bắt buộc header `X-CSRF-Token`. Đây là double-submit: lúc login server đặt thêm cookie `fal_csrf` (không `HttpOnly`), client đọc rồi gửi lại trong header, server so sánh constant-time. `SameSite=Strict` đã chặn phần lớn trường hợp; CSRF token là lớp thứ hai.

### 2.4 Dữ liệu

Migration mới (số kế tiếp sau `008`): bảng `portal_users(actor_id PK, role, password_hash, is_active, session_version, created_at)`, `role` chỉ nhận `MAKER | CHECKER | ADMIN`. Mật khẩu băm bằng `hashlib.scrypt` (stdlib) với salt riêng. User demo tạo bằng script `scripts/create_portal_user.py`, **không** seed mật khẩu trong migration.

### 2.5 Thay đổi `core/security.py`

- `get_actor`: client là `PORTAL` thì đọc cookie, kiểm chữ ký, `exp`, `ver`, user còn active. Lỗi trả `401 SESSION_INVALID` hoặc `401 SESSION_EXPIRED`.
- Request Portal có `X-Actor-Id` hoặc `X-Actor-Role` trả `400 ACTOR_HEADERS_NOT_ALLOWED`, để client cũ hỏng rõ ràng thay vì âm thầm bị bỏ qua.
- `PORTAL_API_KEY` không còn dùng cho trình duyệt. Giữ hay bỏ hẳn tùy việc có BFF tách riêng hay không; với lab chạy chung process thì bỏ.

## 3. Phần việc của app React (`apps/hitl-react`)

- Bỏ `apiKey`, ô nhập actor và chọn role khỏi `Session` và form. Thay bằng trang đăng nhập và dữ liệu từ `GET /auth/me`.
- `baseApi.ts`: bỏ `X-API-Key` và `X-Actor-*`, thêm `credentials: "same-origin"` và header `X-CSRF-Token` cho request đổi dữ liệu. Nhận `401` thì chuyển về trang đăng nhập.
- Không lưu gì nhạy cảm trong `sessionStorage`.
- Vite đã proxy `/api` cùng origin (`vite.config.ts`), nên cookie hoạt động trong dev mà không cần CORS.
- Chạy lại `scripts/export_openapi.py` và `npm run api:types`. Đợt này `invoices` còn thêm field định danh hóa đơn VN (`invoice_template_code`, `invoice_series`), nên types cũng phải cập nhật.

## 4. Test bắt buộc (backend)

1. **Hồi quy SoD:** user C (CHECKER) tự tạo hóa đơn rồi tự duyệt thì bị `403 SOD_VIOLATION`; C gửi kèm `X-Actor-Id: someone-else` để lách thì bị `400 ACTOR_HEADERS_NOT_ALLOWED`; user D (CHECKER khác) duyệt được. User A (MAKER) gọi approve thì bị `403 FORBIDDEN_ROLE`.
2. Role lấy từ DB: đổi role user rồi tăng `session_version`, phiên cũ trả `401`.
3. Token sai chữ ký, hết hạn, user bị khóa: `401`.
4. Request đổi dữ liệu thiếu hoặc sai `X-CSRF-Token`: `403 CSRF_INVALID`.
5. Đường n8n không đổi: các test hiện có cho `N8N_BOT` vẫn xanh.

## 5. Consequences

- **Lợi ích:** SoD có hiệu lực thật; secret ra khỏi trình duyệt; đường nâng lên OIDC rõ ràng (chỉ thay bước login, giữ nguyên cách server lấy actor từ session).
- **Đánh đổi:** API Portal đổi contract (breaking) nên backend và React phải ra cùng đợt. Thêm một bảng và một secret cấu hình.
- **Ngoài phạm vi:** OIDC/SSO thật, MFA, rate limit đăng nhập (nên thêm trước khi public), audit đăng nhập.
