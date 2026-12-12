# Runbook tích hợp n8n — PEB AP Invoice Pipeline

Thư mục này lưu 2 workflow n8n chuẩn GitOps (không hardcode API key hay webhook secret):

1. `ap-invoice-intake.workflow.json` (`PEB AP Invoice Intake -> FastAPI AI -> Alert`):
   - `Webhook Intake` (`POST /webhook/ap-invoice-intake`) nhận file multipart field `file`.
   - `FastAPI AI Extract & Auto-Submit` gọi `POST http://host.docker.internal:8000/api/v1/ai-extraction/invoices?auto_submit=true` kèm header `X-API-Key: {{$env.FINANCE_N8N_API_KEY}}`, retry 3 lần (`waitBetweenTries: 2000ms`, `timeout: 30000ms`).
   - `Route by Extraction & Math Status` phân 4 nhánh:
     - **Nhánh 1 (`SUBMITTED` + `AUTO_VALIDATED`)**: báo `info` cho Ops/Finance, sẵn sàng Checker duyệt trên portal (`portal_url` trỏ thẳng tới `/invoices/{id}`).
     - **Nhánh 2 (`SUBMITTED` + `NEEDS_FINANCE_REVIEW`)**: báo `warning` kèm sai lệch toán học/VAT để Kế toán AP kiểm tra trên portal (`portal_url`).
     - **Nhánh 3 (`SUBMITTED` + hóa đơn đã `APPROVED`/`REJECTED`/`POSTED_TO_ERP`)**: gửi lại file của hóa đơn đã chốt; không báo động, đi thẳng tới `Respond to Webhook` (`ok: true`, `deduplicated: true`). Trước đây trường hợp này rơi vào nhánh fallback và bắn cảnh báo `high` sai nội dung.
     - **Nhánh 4 (`MANUAL_ENTRY` fallback)**: báo `high` khi AI confidence thấp (effective confidence: điểm model tự báo bị hạ về 0 nếu số đọc ra không cộng khớp), lỗi schema hoặc file hỏng để nhập tay.
   - Các node Alert đều bật `continueOnFail: true` để việc thiếu `OPS_ALERT_WEBHOOK_URL` không làm gãy luồng tiếp nhận.
   - `Respond to Webhook` trả JSON gọn: `{ok, extraction_id, status, linked_invoice_id, linked_invoice_status, deduplicated}`.
2. `ap-invoice-error-handler.workflow.json` (`PEB AP Invoice Error Handler`):
   - `Error Trigger` -> `Format Incident` -> `Send Incident Alert` gửi tên workflow, node lỗi, thông điệp lỗi và `execution_id` / `execution_url` tới `$env.OPS_ALERT_WEBHOOK_URL`.

---

## 1. Cấu hình biến môi trường trong `n8n-lab`

Mở file `.env` của thư mục `n8n` (ví dụ `n8n-lab/.env`) và bổ sung 2 biến sau (khớp `N8N_API_KEY` trong `finance-ai-lab/.env`):

```dotenv
# Phải trùng khớp giá trị N8N_API_KEY trong finance-ai-lab/.env (>= 32 ký tự)
FINANCE_N8N_API_KEY=<paste-same-value-as-N8N_API_KEY>

# Webhook nhận cảnh báo Ops/Finance (Discord / Slack / Telegram proxy / webhook.site)
# Có thể để trống khi test local vì các node Alert bật continueOnFail=true
OPS_ALERT_WEBHOOK_URL=https://webhook.site/<your-test-id>
# Portal React + BFF (link trong cảnh báo). Bắt buộc: thiếu biến này link hiện "undefined/..."
PORTAL_BASE_URL=http://127.0.0.1:3000

# Cho phép biểu thức $env.* trong n8n nếu instance đang bật chặn đọc env mặc định
N8N_BLOCK_ENV_ACCESS_IN_NODE=false
```

Khởi động lại container n8n để nạp `.env` mới:

```powershell
cd <path-to-n8n-dir>
docker compose up -d --force-recreate
```

> Lưu ý: Để container n8n gọi được FastAPI đang chạy trên Windows host qua `host.docker.internal:8000`, hãy bật FastAPI lắng nghe trên `0.0.0.0:8000`:
> ```powershell
> cd finance-ai-lab
> .\.venv\Scripts\uvicorn.exe --factory finance_ai_lab.main:create_app --host 0.0.0.0 --port 8000
> ```

---

## 2. Import 2 workflow vào n8n (`http://localhost:5678`)

1. Truy cập `http://localhost:5678`.
2. Chọn **Workflows -> Add Workflow -> Menu (`...`) -> Import from File**:
   - Import trước `ap-invoice-error-handler.workflow.json` và bấm **Save**.
   - Import tiếp `ap-invoice-intake.workflow.json`.
3. Trong `PEB AP Invoice Intake -> FastAPI AI -> Alert`, mở **Settings -> Error Workflow**, chọn **PEB AP Invoice Error Handler**, bấm **Save** rồi bật **Active** (Production webhook `/webhook/ap-invoice-intake`). Bước chọn qua UI này quan trọng: UI lưu **ID** của workflow lỗi vào settings. File JSON GitOps chỉ tham chiếu theo **tên** (`"PEB AP Invoice Error Handler"`) để tái tạo được trên instance khác; nếu import bằng CLI mà không chọn lại trong UI, n8n 3.x có thể báo Error Handler “not active” khi workflow intake lỗi.

---

### Workflow email intake (`ap-invoice-email-intake.workflow.json`, PRD-002 T-210)

Luồng: `Email Trigger (IMAP)` (chỉ thư UNSEEN, đánh dấu đã đọc) -> `Split Attachments` (tách từng đính kèm thành một item) -> `Is ZIP Archive?` -> `Unzip Archive` (Compression decompress) -> `Preserve Candidates And Flag Review` (bung mọi file đã giải nén, giữ mọi ứng viên, gắn cờ review khi mơ hồ) -> `Send To Intake Webhook` (`POST http://localhost:5678/webhook/ap-invoice-intake`,multipart, mỗi item một file ở binary field `data`). File JSON GitOps mang credential placeholder `REPLACE_WITH_GREENMAIL_CREDENTIAL_ID` — thông tin IMAP chỉ nằm trong n8n Credentials (E2), không nằm trong file.

Thiết lập lab với GreenMail:

```powershell
docker compose --profile mail up -d greenmail   # SMTP 3025 / IMAP 3143 (chỉ dữ liệu giả lập)
python scripts/send_test_emails.py              # 5 kịch bản: XML+PDF, PDF, ZIP, PDF+logo, resend
```

Trong n8n UI: tạo credential IMAP tên `GreenMail IMAP (lab)` (host `host.docker.internal` khi n8n chạy Docker cùng máy, port `3143`, user `ap-lab@example.com`, TLS tắt), chọn credential đó cho node Email Trigger sau khi import file, gắn Error Workflow `PEB AP Invoice Error Handler`, Save rồi Active. Lưu ý: không dùng địa chỉ người gửi để xác thực — xác thực nguồn gốc là chữ ký XML (PRD-002 E4); chỉ nối GreenMail này, tuyệt đối không nối hộp thư thật khi đang dùng Gemini/free-tier key.

### Chính sách chống mất hồ sơ của email intake (quan trọng khi vận hành)

Nguyên tắc: thà thừa một file phải rà soát còn hơn thiếu một hóa đơn không ai biết. Cấu hình này cố ý **không** tự đoán trùng lặp từ tên file, kích thước hay tiêu đề mail:

- **Chỉ có một trường hợp bị loại**, ở cả `Split Attachments` lẫn file nằm trong ZIP: ảnh raster (`.png/.jpg/.jpeg`) nhỏ hơn 10 KB **và** tên file chỉ gồm các token trang trí có chữ tường minh `logo`/`signature` (ví dụ `logo.png`, `company-logo.jpg`). Kích thước một mình không bao giờ đủ để loại file — một PDF hóa đơn thật 5 KB, ảnh scan 3 KB hay file tên `signature-scan.png` đều được giữ và gắn cờ `small-visual-file`/`possible-decoration-name`. Giới hạn trung thực: heuristic này nhìn vào *tên file*, nên một ảnh hóa đơn < 10 KB mà nhà cung cấp đặt tên thuần `logo.png` vẫn có thể bị loại; khi điều tra hồ sơ thiếu, hãy kiểm tra lại hộp thư gốc trước khi kết luận.
- **Không bao giờ loại file chỉ vì cùng stem**: `invoice-001.xml` cạnh `invoice-001.pdf`, hay hai PDF khác nhau cùng tên `inv.pdf` trong một mail, đều được chuyển tiếp cả hai và gắn `same-stem-ambiguous` + `needsReview: true`. Hệ quả phải thừa nhận: một rendition thật (PDF render của XML) sẽ vào intake hai lần và thành hai extraction; downstream chỉ tự chặn được file *giống hệt từng byte* bằng SHA-256, còn trùng khác nội dung thì Kế toán phải đối chiếu số hóa đơn ở bước review. Workflow này không có bằng chứng nội dung để tự quyết thay.
- **Định danh theo từng mail, không theo tiêu đề**: dùng `messageId`/`message_id`/`uid` nếu có; thiếu thì dùng vị trí mail trong lần chạy (`mail-0`, `mail-1`, ...) và gắn `ambiguous-message-identity`. Hai mail khác nhau trùng tiêu đề "April invoices" không bao giờ bị gộp.
- **MIME suy từ đuôi file, không tin mail gửi**: `.xml` → `application/xml`, `.pdf` → `application/pdf`, `.png` → `image/png`, `.jpg/.jpeg` → `image/jpeg`, `.zip` → `application/zip`, ghi vào cả `json.mime` và `binary.mimeType` gửi đi (mail thường gửi `application/octet-stream` cho mọi thứ).
- **File lạ/mơ hồ đi đường hiển thị, không im lặng**: đuôi không thuộc danh sách hỗ trợ, file 0 byte, ZIP lồng ZIP, thiếu định danh mail đều được chuyển tiếp kèm `needsReview: true` và `reviewReasons` (ví dụ `unsupported-extension`, `nested-archive`) để intake từ chối/đẩy `MANUAL_ENTRY` một cách nhìn thấy được, thay vì workflow chạy "thành công" trong khi đã nuốt mất file.
- **ZIP member chịu cùng chính sách theo đường dẫn đầy đủ trong ZIP**: đuôi/stem lấy từ basename sau dấu `/` cuối nên thư mục chấm như `2026.v1/` không tạo đuôi giả; cùng stem ở hai thư mục khác nhau trong ZIP không bị gộp/xóa. Chỉ mở một cấp ZIP: ZIP lồng được chuyển tiếp (gắn `nested-archive`) chứ không tự mở tiếp.
- **Giới hạn nhìn thấy khi vận hành**: node HTTP chỉ gửi binary `file` nên `needsReview`/`reviewReasons` là cờ để đọc trong dữ liệu execution của n8n khi điều tra, không được truyền sang intake webhook; muốn intake tự xếp hàng review theo các cờ này thì phải nối thêm ở bước tích hợp sau. Trigger đọc thư UNSEEN rồi đánh dấu đã đọc, nên mail gửi intake lỗi không được tự lấy lại — chạy lại execution sẽ gửi lại các file đó và dựa vào SHA-256 downstream để chống trùng khi replay.

## 3. Kiểm thử End-to-End (Windows PowerShell)

Chạy từ thư mục gốc `finance-ai-lab`:

### 3.1. Happy path (`SUBMITTED` + `AUTO_VALIDATED`)

```powershell
curl.exe -sS -X POST `
  -F "file=@evals/golden_invoices/01_peb_usd_po_matched.txt;type=text/plain" `
  http://localhost:5678/webhook/ap-invoice-intake
```

Kết quả mong đợi: `ok: true`, `status: "SUBMITTED"`, `linked_invoice_id` khác `null`, `deduplicated: false`.

### 3.2. Kiểm thử chống trùng SHA-256 (`deduplicated: true`)

Gửi lại **đúng file trên** lần thứ 2:

```powershell
curl.exe -sS -X POST `
  -F "file=@evals/golden_invoices/01_peb_usd_po_matched.txt;type=text/plain" `
  http://localhost:5678/webhook/ap-invoice-intake
```

Kết quả mong đợi: trả cùng `extraction_id` và `linked_invoice_id`, `deduplicated: true`, không tốn thêm LLM token và không tạo trùng hóa đơn.

### 3.3. Nhánh lệch toán học (`NEEDS_FINANCE_REVIEW`)

```powershell
curl.exe -sS -X POST `
  -F "file=@evals/golden_invoices/04_math_mismatch_vat_error.txt;type=text/plain" `
  http://localhost:5678/webhook/ap-invoice-intake
```

Kết quả mong đợi: đi vào nhánh **Notify Ops / Finance (Needs Review)** với `severity: "warning"` và `portal_url` dạng `$PORTAL_BASE_URL/invoices/{id}`.

### 3.4. Nhánh fallback `MANUAL_ENTRY` (ảnh mờ / confidence thấp)

```powershell
curl.exe -sS -X POST `
  -F "file=@evals/golden_invoices/05_blurry_scan_low_confidence.txt;type=text/plain" `
  http://localhost:5678/webhook/ap-invoice-intake
```

Kết quả mong đợi: `ok: false`, `status: "MANUAL_ENTRY"`, `linked_invoice_id: null`, đi vào nhánh **Notify Ops / Finance (Manual Entry)** (`severity: "high"`), hệ thống không lỗi 500.

---

## 4. Xử lý sự cố thường gặp

- **`401 Unauthorized` từ FastAPI**: kiểm tra `FINANCE_N8N_API_KEY` trong `n8n-lab\.env` đã khớp 100% `N8N_API_KEY` trong `finance-ai-lab\.env` và đã `--force-recreate` container n8n.
- **`ECONNREFUSED host.docker.internal:8000`**: FastAPI đang bind `127.0.0.1` thay vì `0.0.0.0`, hoặc chưa chạy.
- **Test nhanh không bật Active**: đổi URL sang `/webhook-test/ap-invoice-intake` sau khi bấm **Listen for test event** trong editor n8n.
- **`Calling Error Workflow ... is not active`**: settings `errorWorkflow` đang giữ dạng tên trong bản import CLI. Mở Settings của intake workflow, chọn lại Error Handler bằng UI (n8n lưu ID), Save và publish lại; trên instance đó cũng có thể sửa settings thành ID thật của workflow handler. Đừng sửa ID của một instance vào file GitOps dùng chung.
- **`The item has no binary field 'file'`**: node Webhook đang đặt `binaryPropertyName` — trên n8n 3.x nhánh form multipart sẽ đổi tên binary thành `file0`. Field `file` trong multipart phải giữ nguyên tên (không đặt `binaryPropertyName`, cũng không bật `binaryData`), khớp với `inputDataFieldName` của node HTTP.
