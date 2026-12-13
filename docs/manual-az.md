# Chạy project từ đầu đến cuối bằng tay (A–Z)

Tài liệu này dành cho người **chưa biết project này gồm những phần nào và chưa
từng chạy nó**. Làm theo đúng thứ tự, mỗi bước đều có lệnh để sao chép, kết quả
đúng phải nhìn thấy là gì, và lỗi thường gặp kèm cách xử lý.

Đường ngắn nhất để thấy web chạy: **bước 1 → 2 → 3 → 8**. Các bước 4–7 là đường
dev chạy từng phần (API chạy trực tiếp bằng uvicorn) để hiểu bên trong hoạt động
ra sao. n8n, email và Kubernetes là phần nâng cao ở bước 9–10, muốn chạy web
thôi thì bỏ qua được.

Trước khi bắt đầu, hiểu ba mốc kiểm tra sẽ lặp lại nhiều lần trong tài liệu:

- **`docker compose ps` báo `healthy`** nghĩa là tiến trình còn sống và cổng
  đã mở — chưa bảo đảm nghiệp vụ đúng.
- **`/ready` trả 200** nghĩa là API trả lời được và truy vấn được PostgreSQL.
  Đây là mốc “sẵn sàng phục vụ thật”.
- **Đăng nhập portal được bằng tài khoản lab** nghĩa là cả chuỗi
  trình duyệt → BFF → Redis → API đều thông.

---

## Bước 0 — Cài bốn công cụ nền

Máy cần có: **Git** (lấy code), **Docker Desktop** (chạy PostgreSQL và toàn bộ
stack), **Python 3.11+** và **uv** (quản lý môi trường Python và gói thư viện),
**PowerShell** (đã có sẵn trên Windows).

Kiểm tra từng công cụ (mở PowerShell, gõ từng dòng):

```powershell
git --version
docker --version
docker compose version
python --version
uv --version
```

*Kết quả đúng:* mỗi lệnh in ra một số phiên bản, không có dòng
`is not recognized`. Nếu thiếu: cài Git từ git-scm.com, Docker Desktop từ
docker.com (mở Docker Desktop và chờ biểu tượng cá voi đứng yên trước khi làm
tiếp), Python từ python.org (nhớ tích “Add python.exe to PATH”), uv bằng lệnh

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

rồi đóng/mở lại PowerShell.

## Bước 1 — Lấy code về máy

```powershell
cd D:\TESO\INTERVIEW
git clone https://github.com/TriSBie/ap-invoice-ai-platform.git
cd finance-ai-lab
```

*Kết quả đúng:* thư mục `finance-ai-lab` xuất hiện, bên trong có các thư mục
`src`, `tests`, `docs`, `migrations`.

Nếu máy đã có thư mục này (đang đọc tài liệu từ đó), bỏ qua bước 1.

## Bước 2 — Tạo môi trường Python và cài thư viện

```powershell
uv venv .venv --python 3.11
uv pip install --python .\.venv\Scripts\python.exe -e ".[dev,eval]"
```

Dòng thứ hai cài: thư viện của ứng dụng, công cụ kiểm tra code
(`pytest`, `ruff`, `mypy`) và bộ sinh/chấm dữ liệu hóa đơn giả lập (`eval`).
Thiếu nhóm `eval` thì 15 test về hóa đơn điện tử sẽ bị bỏ qua âm thầm — lúc
chạy test ở bước 7 anh sẽ thấy rõ khác biệt này.

*Không có uv?* Dùng Python thay thế:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,eval]"
```

*Kết quả đúng:* lệnh cuối không báo lỗi đỏ; gõ `.\.venv\Scripts\python.exe --version`
thấy số phiên bản Python.

## Bước 3 — Tạo file cấu hình `.env`

File `.env` chứa các khóa bí mật và địa chỉ database. File này **không được
commit lên Git** — repo đã chặn sẵn, anh chỉ tạo bản local cho máy của mình.

```powershell
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print('N8N_API_KEY=' + secrets.token_urlsafe(32)); print('PORTAL_API_KEY=' + secrets.token_urlsafe(32)); print('SESSION_SECRET=' + secrets.token_urlsafe(48))"
```

Ba dòng in ra chính là ba khóa cần dán vào `.env` ở các dòng có sẵn
`N8N_API_KEY=`, `PORTAL_API_KEY=`, `SESSION_SECRET=` (dán sau dấu `=`, xóa phần
trống phía sau). Mở file bằng lệnh `notepad .env`.

- `N8N_API_KEY` — khóa của hệ thống tự động hóa n8n.
- `PORTAL_API_KEY` — khóa phía sau dùng để portal gọi API; trình duyệt không
  giữ khóa này, BFF giữ ở phía máy chủ.
- `SESSION_SECRET` — khóa ký phiên đăng nhập của portal BFF.

Hai khóa đầu phải **khác nhau** và mỗi khóa tối thiểu 32 ký tự; nếu trùng hoặc
ngắn hơn, ứng dụng dừng ngay khi khởi động với lỗi `ValidationError`. Các dòng
còn lại trong `.env.example` để nguyên mặc định là chạy được: provider AI mặc
định là `local` (đọc hóa đơn offline, $0), database trỏ tới
`127.0.0.1:5439`.

## Bước 4 — Dựng PostgreSQL và tạo bảng

```powershell
docker compose up -d postgres
docker compose ps
```

*Kết quả đúng:* service `postgres` có trạng thái `healthy`, cổng host `5439`.

```powershell
.\.venv\Scripts\python.exe scripts\migrate.py
```

*Kết quả đúng lần đầu:* các dòng `[migrate] APPLIED migration: 001_…` đến
`011_…`. Chạy lại lần hai sẽ thấy `[migrate] Up to date` — runner ghi lại bản
đã áp dụng nên không chạy trùng, và cầm một khóa toàn cục để hai lần chạy
đồng thời không giẫm nhau.

## Bước 5 — Chạy API trực tiếp (đường dev)

Đường này chạy API ngay trên máy, tiện để đọc log và sửa code:

```powershell
.\.venv\Scripts\uvicorn.exe --factory finance_ai_lab.main:create_app --host 0.0.0.0 --port 8000 --reload
```

Giữ cửa sổ này mở (nó đang chạy server). Mở một cửa sổ PowerShell thứ hai rồi
kiểm tra hai mốc:

```powershell
curl.exe http://127.0.0.1:8000/health
curl.exe http://127.0.0.1:8000/ready
```

- `/health` trả `{"status":"ok","env":"local","db":"configured"}` — tiến
  trình còn sống. Nó trả 200 kể cả khi DB đang tắt.
- `/ready` trả `{"status":"ready","db":"ok"}` — API đã truy vấn được
  PostgreSQL và sẵn sàng nhận lưu lượng thật.

Mở `http://127.0.0.1:8000/docs` để xem Swagger (danh sách mọi endpoint kèm nút
thử gọi). Muốn dừng server dev: quay lại cửa sổ đầu và bấm `Ctrl+C`.

## Bước 6 — Tự tay đi một hóa đơn qua API (không cần giao diện)

Đây là cách nhanh nhất để hiểu nghiệp vụ mà không cần portal. Tạo một file
JSON tạm bằng Notepad với nội dung hóa đơn mẫu (đúng định dạng API chấp nhận):

```json
{
  "invoice_no": "INV-MANUAL-001",
  "vendor_tax_code": "0301234567",
  "po_number": "PO-PEB-2026-001",
  "currency": "USD",
  "exchange_rate": "25450",
  "discount_amount": "0",
  "vat_rate": "0.08",
  "declared_subtotal": "1000.00",
  "declared_vat": "80.00",
  "declared_total": "1080.00",
  "line_items": [
    {"description": "Steel Plate", "quantity": "2", "unit_price": "250"},
    {"description": "Bolt Set", "quantity": "10", "unit_price": "50"}
  ]
}
```

Lấy khóa portal từ file `.env` của anh rồi gọi thử hai lệnh dưới đây (thay
`<PORTAL_API_KEY>` bằng giá trị thật trong `.env` — không chia sẻ giá trị này
ra ngoài):

```powershell
# 1) Kiểm tra toán + đối chiếu trước khi ghi sổ (không tạo dòng nào trong DB)
curl.exe -sS -X POST http://127.0.0.1:8000/api/v1/finance-ap/invoices/validate `
  -H "Content-Type: application/json" `
  -H "X-API-Key: <PORTAL_API_KEY>" -H "X-Actor-Id: maker.an" -H "X-Actor-Role: MAKER" `
  --data-binary "@manual-invoice.json"

# 2) Ghi hóa đơn vào sổ (Idempotency-Key chống gửi trùng: gọi lại cùng khóa
#    và cùng nội dung thì nhận lại hóa đơn cũ, không tạo bản sao thứ hai)
curl.exe -sS -X POST http://127.0.0.1:8000/api/v1/finance-ap/invoices `
  -H "Content-Type: application/json" -H "Idempotency-Key: manual-001" `
  -H "X-API-Key: <PORTAL_API_KEY>" -H "X-Actor-Id: maker.an" -H "X-Actor-Role: MAKER" `
  --data-binary "@manual-invoice.json"
```

*Kết quả cần đọc:* lệnh 1 trả về các dòng sai lệch (nếu có). Lệnh 2 trả hóa đơn
kèm `status`: trên DB mới tinh thường là `AUTO_VALIDATED` nếu PO mẫu khớp nhà
cung cấp và chưa quá ngân sách; nếu DB đã có các lần thử trước, nó có thể là
`NEEDS_FINANCE_REVIEW` kèm lý do — đọc trường `discrepancies` để học, đó chính
là nghiệp vụ đối chiếu 3 chiều.

Duyệt hóa đơn phải dùng người khác: đổi `X-Actor-Id` thành `checker.binh` và
role thành `CHECKER`, gọi
`POST /api/v1/finance-ap/invoices/{id}/approve` với body
`{"expected_version": 1, "note": "duyet thu"}`. Tự duyệt bằng chính
`maker.an` sẽ bị chặn `403 SOD_VIOLATION` — thử để thấy luật tách quyền hoạt
động thật, không chỉ là chữ trên tài liệu.

## Bước 7 — Chạy kiểm tra chất lượng

```powershell
.\scripts\check.ps1
```

Bốn cổng chạy lần lượt và dừng ở cổng đầu tiên có lỗi: ruff lint → ruff format
→ mypy strict → pytest. Integration test tự tạo lại database riêng tên
`finance_ai_lab_test` mỗi phiên nên không đụng DB dev ở bước 4, nhưng vẫn cần
PostgreSQL đang chạy (bước 4). *Kết quả đúng:* dòng cuối là số test pass
(hơn 240 test tại thời điểm viết tài liệu này) và `[ALL CHECKS PASSED]`.

Muốn chạy nhanh một phần: `.\.venv\Scripts\python.exe -m pytest tests\unit -q`
không cần DB.

## Bước 8 — Chạy trọn bộ web bằng Docker (đường chính)

Đây là cách chạy “sản phẩm hoàn chỉnh” trên máy của anh:

```powershell
docker compose --profile full up -d --build
docker compose --profile full ps
```

Stack gồm PostgreSQL, Redis, một Job chạy migration, API, ERP worker và portal.
Sau khi mọi service báo `healthy`, mở **http://127.0.0.1:3000** và đăng nhập
bằng tài khoản lab (chỉ dùng cho môi trường này, xem `apps/portal-bff/README.md`
để biết đủ bốn tài khoản):

| Tài khoản | Vai trò | Dùng để thử |
|---|---|---|
| `maker.an` | Maker | Tạo hóa đơn |
| `checker.binh` | Checker | Duyệt hóa đơn của người khác |
| `checker.chi` | Checker | Người duyệt thứ hai |
| `admin.dung` | Admin | Xem đối soát, thử lại việc gửi ERP lỗi |

Luồng tay gợi ý trên giao diện: đăng nhập `maker.an` → upload file
`evals/golden_invoices/01_peb_usd_po_matched.txt` ở trang trích xuất → xem
kết quả đọc và trạng thái → đăng xuất, đăng nhập `checker.binh` → mở hóa đơn
vừa tạo và bấm Duyệt → đăng nhập `admin.dung` → xem trang ERP/đối soát thấy
việc gửi đang chờ worker xử lý. Thử thêm: dùng chính `checker.binh` tạo một
hóa đơn rồi tự duyệt — hệ thống phải từ chối.

Tắt stack (giữ nguyên dữ liệu trong volume):

```powershell
docker compose --profile full down
```

Chỉ khi muốn xóa hẳn dữ liệu lab mới thêm `-v`:
`docker compose --profile full down -v` — deliberate, không undo được.

## Bước 9 — Phần nâng cao tùy chọn: n8n và email

Web ở bước 8 đã tự chạy được mà không cần n8n. Muốn nhận hóa đơn qua email:

```powershell
docker compose --profile mail up -d greenmail
.\.venv\Scripts\python.exe scripts\send_test_emails.py
```

Lệnh thứ hai gửi 5 thư giả lập vào hộp thư lab (`127.0.0.1:3025` SMTP,
`3143` IMAP). Phần còn lại — dựng instance n8n, tạo credential IMAP và kích
hoạt workflow — nằm ở `workflows/n8n/README.md` vì n8n chạy ở thư mục
`n8n-lab` riêng ngoài repo này. Đừng nối hộp thư thật vào khi đang dùng khóa
AI miễn phí: chứng từ thật không được gửi lên các dịch vụ đó.

## Bước 10 — Phần nâng cao tùy chọn: Kubernetes local (kind)

Khi đã quen Compose, dựng cùng stack trên cụm kind một node:

```powershell
.\scripts\kind-up.ps1
kubectl port-forward svc/finance-ai-lab-portal 3000:3000 -n finance-ai-lab
```

Mở http://127.0.0.1:3000 để dùng portal trên kind (cổng 3000 của máy phải
trống; nếu stack Compose ở bước 8 đang chạy, dừng nó trước bằng
`docker compose --profile full down`). Phá cụm khi xong:
`kind delete cluster --name finance-ai-lab` — lưu ý thao tác này xóa cả dữ
liệu PostgreSQL trong cluster.

## Bảng lỗi thường gặp

| Triệu chứng | Nguyên nhân hay gặp | Cách xử lý |
|---|---|---|
| `docker compose ps` trống / lệnh docker báo không kết nối được | Docker Desktop chưa mở hoặc đang khởi động | Mở Docker Desktop, chờ biểu tượng cá voi đứng yên, chạy lại |
| API khởi động rồi dừng ngay, báo `ValidationError` | Thiếu key trong `.env`, key dưới 32 ký tự, hoặc hai key đầu trùng nhau | Sinh lại cả ba key ở bước 3 và dán vào `.env` |
| `/ready` trả 404 dù code có route này | Container đang chạy image cũ (quên `--build`) | `docker compose --profile full up -d --build api` rồi kiểm tra lại |
| `/ready` trả 503 còn `/health` 200 | API còn sống nhưng không tới được PostgreSQL | Kiểm tra `docker compose ps` thấy postgres `healthy` chưa; chạy bước 4 |
| Portal trắng trang hoặc BFF báo lỗi cấu hình | Thiếu `SESSION_SECRET` trong `.env` khi chạy full profile | Bổ sung khóa ở bước 3 rồi `docker compose --profile full up -d --force-recreate portal` |
| Tạo hóa đơn trả 422 “Idempotency-Key required” | Thiếu header chống gửi trùng | Thêm `-H "Idempotency-Key: <khóa-duy-nhất>"` như bước 6 |
| Duyệt hóa đơn bị 403 `SOD_VIOLATION` | Người duyệt trùng người tạo — hệ thống làm đúng | Đăng nhập bằng checker khác để duyệt |
| Test einvoice bị skip hàng loạt | Chưa cài nhóm `eval` | Cài lại `.[dev,eval]` như bước 2 |
| Cổng 3000/8000 đã có người chiếm | Stack dev/kind cũ còn đang chạy | `docker compose --profile full ps` hoặc `kubectl get pods -n finance-ai-lab` để xem cái nào đang giữ cổng, tắt bớt một bên |

## Đọc tiếp sau khi chạy được

- `docs/project-flow.md` — bản đồ toàn bộ luồng và lộ trình ôn tập theo module.
- `docs/study/01-core.md` → `07-tests-quality.md` — học sâu từng module kèm bài
  phá thử và câu hỏi tự kiểm.
- `docs/backlog-report.md` — nhật ký những gì đã kiểm chứng thật và giới hạn
  còn lại (ERP thật chưa nghiệm thu, ảnh chụp điện thoại T-208 chưa làm).
