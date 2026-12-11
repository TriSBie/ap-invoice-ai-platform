# Finance AP Portal (`apps/hitl-react`)

Cổng duyệt Human-in-the-Loop cho Maker/Checker, viết bằng **React 19 + TypeScript + Redux Toolkit (RTK Query) + React Router 8**, gọi đúng REST API FastAPI của repo (không sửa backend). Đây là bản thay thế có cấu trúc cho `src/finance_ai_lab/static/hitl.html`.

| Màn hình          | Route           | Vai trò                                 | API                                                                                  |
| :---------------- | :-------------- | :-------------------------------------- | :----------------------------------------------------------------------------------- |
| Đăng nhập phiên   | `/session`      | ai cũng vào được                        | (không gọi API; 401 ở lần gọi đầu sẽ đưa về đây kèm lý do)                           |
| Sổ hóa đơn        | `/invoices`     | MAKER, CHECKER, ADMIN                   | `GET /finance-ap/invoices` (lọc `status`, phân trang qua URL)                        |
| Chi tiết + duyệt  | `/invoices/:id` | duyệt: CHECKER, ADMIN                   | `GET …/{id}`, `POST …/{id}/approve`, `POST …/{id}/reject`                            |
| Trích xuất AI/OCR | `/extraction`   | MAKER, CHECKER, ADMIN                   | `POST /ai-extraction/invoices` (multipart), `GET …/extractions`                      |
| Đồng bộ ERP       | `/erp`          | xem: CHECKER, ADMIN; gửi/thử lại: ADMIN | `GET /erp-integration/reconciliation`, `…/outbox`, `POST …/dispatch`, `…/{id}/retry` |

## Chạy local

```powershell
# Backend (từ thư mục gốc repo): Postgres + migrate + API ở cổng 8000
docker compose up -d postgres
.\.venv\Scripts\python.exe scripts\migrate.py
.\.venv\Scripts\uvicorn.exe --factory finance_ai_lab.main:create_app --port 8000

# Frontend
cd apps\hitl-react
npm ci
npm run dev        # http://127.0.0.1:5173 ; /api được proxy sang http://127.0.0.1:8000
```

Đăng nhập bằng `PORTAL_API_KEY` trong `.env` của backend, một Actor ID (ví dụ `u-checker-01`) và vai trò. Proxy trỏ sang API khác: đặt `API_PROXY_TARGET=http://host:port` trước `npm run dev`.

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
│   ├── session/     form đăng nhập, RequireSession / RequireRole, useActor()
│   ├── invoices/    danh sách, chi tiết, ApprovalPanel, approvalPolicy (SoD)
│   ├── extraction/  upload hóa đơn cho AI/OCR, kết quả + fallback MANUAL_ENTRY
│   └── erp/         đối soát AP ↔ ERP, outbox, gửi lô / thử lại
├── shared/     hạ tầng dùng chung, không phụ thuộc app/ hay features/
│   ├── api/         baseApi (RTK Query), apiError (envelope lỗi), schema.gen.ts
│   ├── session/     slice + lưu sessionStorage (giống core/security.py bên backend)
│   ├── lib/         format tiền/ngày
│   └── ui/          Alert, ApiErrorAlert, StatusBadge
├── styles/     design token + style phần tử dùng chung
└── test/       setup Vitest, MSW server, renderRoute, fixtures
```

Các quy ước, đều có công cụ kiểm tra:

- **Ranh giới module** (ESLint `no-restricted-imports`, giống `test_architecture_boundaries.py`): `shared/` không import `app/`/`features/`; một feature chỉ dùng feature khác qua `@/features/<tên>`.
- **Một gốc RTK Query**: `shared/api/baseApi.ts` giữ auth header, `X-Request-ID`, xử lý 401 và cache tag; mỗi feature tự `injectEndpoints`. Thêm feature mới: tạo thư mục, khai báo endpoint + route trong `index.ts`, ghép route ở `app/routes.tsx`.
- **Contract-first**: type DTO sinh từ OpenAPI của FastAPI, không gõ tay. CI xuất lại `openapi.json` (`scripts/export_openapi.py`) và sinh lại type; lệch thì build đỏ.
- **Tiền tệ không qua float**: Decimal của backend về dạng chuỗi, `formatMoney` đưa thẳng chuỗi vào `Intl.NumberFormat`.
- **Trạng thái trong URL** (lọc, trang) để chia sẻ/bookmark được; trạng thái server nằm trong cache RTK Query; Redux slice chỉ giữ phiên đăng nhập.

## Hành vi nghiệp vụ đáng chú ý

- **Optimistic lock**: Duyệt/Từ chối gửi `expected_version` = phiên bản đang hiển thị. Gặp `409` thì báo xung đột và chỉ tải lại khi người duyệt bấm, không tự retry trên bản mới mà họ chưa xem.
- **SoD**: người tạo hóa đơn thấy nút bị khóa kèm lý do; backend vẫn chặn ở service và ràng buộc DB.
- **Đổi/kết thúc phiên** xóa toàn bộ cache API, nên actor sau không thấy dữ liệu của actor trước.
- **Truy vết**: mỗi request mang `X-Request-ID`; lỗi hiển thị mã lỗi, HTTP status và request id khớp với log backend.

## Giới hạn hiện tại

- Khóa API nằm trong `sessionStorage` (giống `/hitl` cũ), chỉ phù hợp lab. Production: BFF + đăng nhập SSO/OIDC, cookie `httpOnly`, trình duyệt không giữ secret.
- Chưa đóng gói production (Docker/Nginx phục vụ `dist/` cùng origin với API) và chưa có E2E Playwright trong CI; luồng đăng nhập/401 mới được kiểm thủ công trên trình duyệt.
- Chưa có màn hình FinOps metrics (`GET /ai-extraction/metrics`) và nhập tay cho `MANUAL_ENTRY`.
