# Finance AP Portal (`apps/hitl-react`)

Cổng duyệt Human-in-the-Loop cho Maker/Checker, viết bằng **React 19 + TypeScript + Redux Toolkit (RTK Query) + React Router 8**. Trình duyệt chỉ nói chuyện với **Portal BFF** (`apps/portal-bff`, NestJS) cùng origin: BFF giữ phiên (cookie `httpOnly` + Redis) và API key, rồi chuyển tiếp `/api/v1/*` sang FastAPI. Xem [ADR-003](../../docs/adr/003-portal-bff.md).

| Màn hình          | Route           | Vai trò                                 | API                                                                                  |
| :---------------- | :-------------- | :-------------------------------------- | :----------------------------------------------------------------------------------- |
| Đăng nhập         | `/session`      | ai cũng vào được                        | BFF: `POST /auth/login`, `GET /auth/me`, `POST /auth/logout`                         |
| Sổ hóa đơn        | `/invoices`     | MAKER, CHECKER, ADMIN                   | `GET /finance-ap/invoices` (lọc `status`, phân trang qua URL)                        |
| Chi tiết + duyệt  | `/invoices/:id` | duyệt: CHECKER, ADMIN                   | `GET …/{id}`, `POST …/{id}/approve`, `POST …/{id}/reject`                            |
| Trích xuất AI/OCR | `/extraction`   | MAKER, CHECKER, ADMIN                   | `POST /ai-extraction/invoices` (multipart), `GET …/extractions`                      |
| Đồng bộ ERP       | `/erp`          | xem: CHECKER, ADMIN; gửi/thử lại: ADMIN | `GET /erp-integration/reconciliation`, `…/outbox`, `POST …/dispatch`, `…/{id}/retry` |

## Chạy local

```powershell
# 1. Backend (từ thư mục gốc repo): Postgres + Redis + migrate + API ở cổng 8000
docker compose up -d postgres redis
.\.venv\Scripts\python.exe scripts\migrate.py
.\.venv\Scripts\uvicorn.exe --factory finance_ai_lab.main:create_app --port 8000

# 2. Portal BFF ở cổng 3000 (cấu hình: apps/portal-bff/.env, xem README của nó)
cd apps\portal-bff; npm ci; npm run dev

# 3. Frontend
cd apps\hitl-react; npm ci
npm run dev        # http://127.0.0.1:5173 ; /api và /auth được proxy sang BFF
```

Tài khoản lab nằm trong `apps/portal-bff/README.md`. BFF ở địa chỉ khác: đặt `BFF_PROXY_TARGET=http://host:port` trước `npm run dev`. Bản đóng gói (BFF phục vụ luôn `dist/`): `docker compose --profile full up` → `http://127.0.0.1:3000`.

## Lệnh

| Lệnh                | Việc                                                                         |
| :------------------ | :--------------------------------------------------------------------------- |
| `npm run check`     | Cổng chất lượng đầy đủ: ESLint → Prettier → Vitest → `tsc -b` → `vite build` |
| `npm test`          | Vitest + Testing Library + MSW (mock ở tầng mạng)                            |
| `npm run api:types` | Sinh lại `src/shared/api/schema.gen.ts` từ `openapi.json`                    |

## Kiến trúc

```text
src/
├── app/        composition root: store, typed hooks, cây route, layout, error page
├── features/   mỗi bounded context một thư mục, chỉ lộ ra ngoài qua index.ts
│   ├── session/     đăng nhập/đăng xuất qua BFF, fetchCurrentSession, RequireSession / RequireRole
│   ├── invoices/    danh sách, chi tiết, ApprovalPanel, approvalPolicy (SoD)
│   ├── extraction/  upload hóa đơn cho AI/OCR, kết quả + fallback MANUAL_ENTRY
│   └── erp/         đối soát AP ↔ ERP, outbox, gửi lô / thử lại
├── shared/     hạ tầng dùng chung, không phụ thuộc app/ hay features/
│   ├── api/         baseApi (RTK Query), apiError (envelope lỗi), schema.gen.ts
│   ├── session/     slice phiên (actor do BFF trả về; không lưu gì ở storage)
│   ├── lib/         format tiền/ngày
│   └── ui/          Alert, ApiErrorAlert, StatusBadge
├── styles/     design token + style phần tử dùng chung
└── test/       setup Vitest, MSW server, renderRoute, fixtures
```

Các quy ước, đều có công cụ kiểm tra:

- **Ranh giới module** (ESLint `no-restricted-imports`, giống `test_architecture_boundaries.py`): `shared/` không import `app/`/`features/`; một feature chỉ dùng feature khác qua `@/features/<tên>`.
- **Một gốc RTK Query**: `shared/api/baseApi.ts` giữ `X-Request-ID`, header CSRF, xử lý 401 và cache tag; mỗi feature tự `injectEndpoints`. Thêm feature mới: tạo thư mục, khai báo endpoint + route trong `index.ts`, ghép route ở `app/routes.tsx`.
- **Contract-first**: type DTO sinh từ OpenAPI của FastAPI, không gõ tay. CI xuất lại `openapi.json` (`scripts/export_openapi.py`) và sinh lại type; lệch thì build đỏ.
- **Tiền tệ không qua float**: Decimal của backend về dạng chuỗi, `formatMoney` đưa thẳng chuỗi vào `Intl.NumberFormat`.
- **Trạng thái trong URL** (lọc, trang) để chia sẻ/bookmark được; trạng thái server nằm trong cache RTK Query; Redux slice chỉ giữ phiên đăng nhập.

## Hành vi nghiệp vụ đáng chú ý

- **Optimistic lock**: Duyệt/Từ chối gửi `expected_version` = phiên bản đang hiển thị. Gặp `409` thì báo xung đột và chỉ tải lại khi người duyệt bấm, không tự retry trên bản mới mà họ chưa xem.
- **SoD**: người tạo hóa đơn thấy nút bị khóa kèm lý do; backend vẫn chặn ở service và ràng buộc DB.
- **Phiên**: tải lại trang vẫn giữ phiên nhờ `GET /auth/me` trước lần render đầu; BFF không trả lời được thì hiện màn lỗi kết nối, không đẩy về trang đăng nhập. Đăng xuất gọi BFF xóa phiên trong Redis trước rồi mới xóa state.
- **Đổi/kết thúc phiên** xóa toàn bộ cache API, nên actor sau không thấy dữ liệu của actor trước. 401 chỉ kết thúc phiên khi đang đăng nhập; sai mật khẩu là lỗi form bình thường.
- **Truy vết**: mỗi request mang `X-Request-ID`; lỗi hiển thị mã lỗi, HTTP status và request id khớp với log backend.

## Giới hạn hiện tại

- Danh tính đến từ file user lab của BFF; production thay bằng OIDC (ADR-003).
- Chưa có E2E Playwright trong CI; luồng đăng nhập → upload → duyệt → SoD mới được kiểm thủ công trên trình duyệt.
- Chưa có màn hình FinOps metrics (`GET /ai-extraction/metrics`) và nhập tay cho `MANUAL_ENTRY`.
