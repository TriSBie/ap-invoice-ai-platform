# Portal BFF (`apps/portal-bff`)

Backend-for-Frontend của Finance AP Portal, viết bằng **NestJS 12 (Express 5) + Redis**. Trình duyệt chỉ nói chuyện với BFF cùng origin. BFF lo đăng nhập, giữ phiên, rồi chuyển tiếp `/api/v1/*` sang FastAPI kèm `PORTAL_API_KEY` và actor lấy từ phiên. Lý do và các đánh đổi: [ADR-003](../../docs/adr/003-portal-bff.md).

| Route               | Việc                                                                            |
| :------------------ | :------------------------------------------------------------------------------ |
| `POST /auth/login`  | Kiểm mật khẩu (scrypt), đổi session id, set cookie `fap.sid` (httpOnly, Strict) |
| `GET /auth/me`      | Actor của phiên hiện tại, hoặc 401                                              |
| `POST /auth/logout` | Xoá phiên trong Redis và xoá cookie                                             |
| `/api/v1/*`         | Stream sang FastAPI; header danh tính chỉ lấy từ phiên                          |
| `GET /health`       | Redis + FastAPI; 503 khi Redis down                                             |

## Chạy local

```powershell
docker compose up -d redis              # từ thư mục gốc repo (Redis ở cổng 6380)
cd apps\portal-bff
npm ci
copy .env.example .env                  # điền PORTAL_API_KEY (trùng FastAPI) và SESSION_SECRET
npm run dev                             # http://127.0.0.1:3000, tự reload khi sửa src/
```

Tài khoản lab trong `config/dev-users.json` đều dùng mật khẩu `Portal@Dev2026!`. Đây là mật khẩu chỉ dành cho môi trường lab, không dùng ở nơi khác:

| Username       | Vai trò | Dùng để                                   |
| :------------- | :------ | :---------------------------------------- |
| `maker.an`     | MAKER   | upload hoá đơn                            |
| `checker.binh` | CHECKER | duyệt; tự upload rồi tự duyệt để thấy SoD |
| `checker.chi`  | CHECKER | người duyệt thứ hai                       |
| `admin.dung`   | ADMIN   | gửi lô / thử lại ERP outbox               |

Thêm user: `echo "mat-khau-dai-it-nhat-12" | npm run --silent hash-password`, rồi chép hash vào file users.

## Lệnh

| Lệnh            | Việc                                                                                               |
| :-------------- | :------------------------------------------------------------------------------------------------- |
| `npm run check` | ESLint (strict type-checked) → Prettier → `tsc` → Vitest → build                                   |
| `npm test`      | Unit test và e2e: app thật, Redis thật (`TEST_REDIS_URL`, mặc định DB 15 ở cổng 6380), FastAPI giả |
| `npm run build` | `tsc` ra `dist/`; `npm start` chạy bản build                                                       |

## Cấu trúc

```text
src/
├── main.ts            đọc env (sai hoặc thiếu thì dừng), createApp, listen
├── app.setup.ts       thứ tự middleware: request id → kiểm Redis → session → CSRF → proxy/auth
├── config/            schema zod cho env, APP_CONFIG token
├── common/            envelope lỗi giống FastAPI, request id, ZodValidationPipe, exception filter
├── session/           Redis client (fail-closed), express-session + connect-redis, CSRF
├── auth/              controller, AuthService, UserDirectory (file lab, sau này đổi sang OIDC), scrypt
├── proxy/             UpstreamProxy (node:http, stream), allowlist header hai chiều
└── health/            /health
test/                  e2e qua supertest với FastAPI giả (test/support)
```

## Image

`docker compose --profile full up` build `portal-bff/Dockerfile` (context `apps/`). Image chứa BFF cùng bản build React, phục vụ tại `http://127.0.0.1:3000`, chạy bằng user `node` và có healthcheck. `.env` ở gốc repo cần thêm `SESSION_SECRET`.

## Giới hạn

- Danh tính lấy từ file user lab, chưa có OIDC.
- Chưa có rate limit cho login và chưa có hạn tuyệt đối cho phiên.
