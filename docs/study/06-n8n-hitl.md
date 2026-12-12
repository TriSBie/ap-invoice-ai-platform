# Module 6: n8n điều phối và màn hình duyệt `/hitl`

> Phạm vi: `workflows/n8n/` (2 workflow JSON + `README.md` runbook) và trang `src/finance_ai_lab/static/hitl.html` phục vụ ở `GET /hitl`. Code đọc tại nhánh `main`, commit `17b190b`.

## 1. Module này giải quyết bài toán gì

Phòng mua hàng nhận hóa đơn nhà cung cấp qua email hoặc một form nội bộ. Trước đây kế toán AP phải mở từng file, gõ lại số liệu, rồi nhắn nhau trên chat "hóa đơn này lệch VAT, ai xem giúp". Module này nối hai đầu của quy trình đó:

- **Đầu vào tự động (n8n):** file hóa đơn đến webhook, n8n gửi sang FastAPI để AI đọc và nộp vào sổ AP, rồi bắn cảnh báo theo mức độ: hóa đơn sạch thì báo `info`, lệch số thì `warning`, AI không đọc được thì `high`.
- **Đầu ra cho con người (`/hitl`):** HITL là viết tắt của *human-in-the-loop*, tức là có người thật chen vào giữa luồng tự động để ra quyết định. Kế toán CHECKER mở `/hitl`, xem sai lệch, bấm duyệt hoặc từ chối; ADMIN theo dõi hàng đợi gửi ERP và bấm retry khi có bản ghi lỗi.

Ví von ngắn: n8n giống anh shipper trong tòa nhà. Anh nhận bưu kiện, mang lên đúng phòng, gọi điện báo "có hàng gấp". Anh không được mở thùng và cũng không được ký nhận thay kế toán trưởng. Quyền ký nằm ở FastAPI và ở người dùng `/hitl`.

Câu hỏi phỏng vấn hay gặp nhất của module này: *"Sao không viết luôn logic duyệt trong n8n cho nhanh?"* Toàn bộ thiết kế bên dưới là câu trả lời.

## 2. Luồng chạy

```mermaid
flowchart LR
  C["curl / email parser<br/>POST multipart field file"] --> W["Webhook Intake<br/>/webhook/ap-invoice-intake"]
  W --> H["HTTP Request<br/>POST /api/v1/ai-extraction/invoices<br/>?auto_submit=true<br/>X-API-Key = FINANCE_N8N_API_KEY<br/>retry 3 lần, timeout 30s"]
  H --> S{"Switch<br/>status + linked_invoice_status"}
  S -->|"SUBMITTED + AUTO_VALIDATED"| A1["Alert info"]
  S -->|"SUBMITTED + NEEDS_FINANCE_REVIEW"| A2["Alert warning"]
  S -->|"SUBMITTED + APPROVED, REJECTED hoặc POSTED_TO_ERP"| R["Respond to Webhook<br/>ok, extraction_id, status, ..."]
  S -->|"còn lại (fallback)"| A3["Alert high<br/>MANUAL_ENTRY"]
  A1 --> R
  A2 --> R
  A3 --> R
  H -. "lỗi sau 3 lần thử" .-> E["Error workflow<br/>Error Trigger → Format Incident → Send Incident Alert"]
  K["Kế toán CHECKER/ADMIN"] --> P["/hitl<br/>duyệt, từ chối, upload, ERP"]
  P --> API["FastAPI<br/>finance_ap, ai_extraction, erp_integration"]
  H --> API
```

Cách đọc: đường liền là luồng thành công, đường đứt là luồng sự cố. Switch có 4 output; output thứ ba (gửi lại file của hóa đơn đã chốt) đi thẳng tới `Respond to Webhook`, không qua node Alert nào. Hai lối vào (n8n và `/hitl`) cùng gọi một FastAPI; luật nghiệp vụ chỉ nằm ở khối `API`.

Đi theo một request thật, ví dụ `curl.exe -F "file=@evals/golden_invoices/01_peb_usd_po_matched.txt;type=text/plain" http://localhost:5678/webhook/ap-invoice-intake`:

1. **`Webhook Intake`** (`ap-invoice-intake.workflow.json:4-20`) nhận `POST` ở path `ap-invoice-intake`. `responseMode: "responseNode"` (dòng 8) nghĩa là n8n giữ kết nối HTTP mở, chưa trả lời ngay, chờ đến node `Respond to Webhook` cuối luồng. File multipart đi vào item n8n dưới dạng binary tên `file`.
2. **`FastAPI AI Extract & Auto-Submit`** (dòng 21-64) gửi lại file đó sang `http://host.docker.internal:8000/api/v1/ai-extraction/invoices?auto_submit=true`. Header `X-API-Key` lấy từ `$env.FINANCE_N8N_API_KEY` (dòng 30), header `X-Request-ID` là `n8n-<execution id>` (dòng 34) để tra log hai phía bằng cùng một mã. Body multipart có field `file` lấy từ binary `file` (dòng 43-45).
3. **FastAPI xử lý** ở `ai_extraction/router.py:101-143`. Key n8n được `core/security.py:73-74` gán cứng thành `svc-n8n` / `N8N_BOT`. Service tính SHA-256, nếu file đã gặp thì trả lại bản cũ (`service.py:341-352`), nếu chưa thì gọi AI, kiểm schema và kiểm toán học. Khi `auto_submit=true` và trạng thái là `EXTRACTED`, `_maybe_auto_submit` (`service.py:439-465`) nộp hóa đơn sang `finance_ap` với idempotency key `ai-ext-<sha256[:24]>-<prompt_version>` (dòng 458). Cuối cùng router gắn thêm `linked_invoice_status` (trạng thái thật của hóa đơn trong sổ AP) bằng `get_linked_invoice_outcome` (`service.py:467-481`).
4. **`Route by Extraction & Math Status`** (dòng 65-184) là node Switch với 3 rule và 1 output dự phòng, tổng cộng 4 output. Rule 0 khớp khi `status == SUBMITTED` **và** `linked_invoice_status ?? math_preview.suggested_status == AUTO_VALIDATED`; rule 1 tương tự với `NEEDS_FINANCE_REVIEW`; rule 2 (`outputKey: SUBMITTED_ALREADY_PROCESSED`, dòng 135-167) khớp khi `status == SUBMITTED` **và** `linked_invoice_status ?? ''` thỏa regex `^(APPROVED|REJECTED|POSTED_TO_ERP)$` (dòng 153-161). Dấu `^...$` buộc khớp cả chuỗi, nên một giá trị như `NOT_APPROVED` không lọt; `?? ''` đổi `null`/`undefined` (chưa có hóa đơn liên kết) thành chuỗi rỗng, và chuỗi rỗng không khớp regex nên rơi xuống output dự phòng như trước. Mọi trường hợp khác rơi vào output dự phòng tên `MANUAL_ENTRY` (`fallbackOutput: "extra"`, dòng 170-174).
5. **Ba node Alert** (dòng 185-247) nhận output 0, 1 và 3; output 2 nối thẳng `Respond to Webhook` (`connections`, dòng 305-311). Các node Alert `POST` JSON tới `$env.OPS_ALERT_WEBHOOK_URL` với `severity` lần lượt `info`, `warning`, `high`, kèm `extraction_id`, `invoice_id`, `file_sha256`, `validation_errors` và link `/hitl`. Cả ba bật `continueOnFail: true`.
6. **`Respond to Webhook`** (dòng 248-264) trả JSON cho người gọi: `ok` (bằng `status !== 'MANUAL_ENTRY'`), `extraction_id`, `status`, `linked_invoice_id`, `linked_invoice_status`, `deduplicated`. Các giá trị đều đọc bằng `$('FastAPI AI Extract & Auto-Submit').item.json`, tức là đọc output của node gọi FastAPI chứ không đọc output của node Alert ngay trước nó.
7. **Nếu có node ném lỗi** (ví dụ FastAPI trả 401 ba lần liền), n8n chạy workflow ghi trong `settings.errorWorkflow` (dòng 359): `PEB AP Invoice Error Handler`.

## 3. Bản đồ code

| File / hàm | Vai trò | Đọc khi nào |
|---|---|---|
| `workflows/n8n/README.md` | Runbook: biến môi trường, import, 4 kịch bản curl, xử lý sự cố | Đọc đầu tiên để có bức tranh |
| `workflows/n8n/ap-invoice-intake.workflow.json` | Workflow chính, 7 node | Thứ hai; đọc mảng `nodes` rồi `connections` (dòng 266-354) |
| `workflows/n8n/ap-invoice-error-handler.workflow.json` | Workflow sự cố, 3 node | Thứ ba, ngắn |
| `core/security.py · authenticate_client, get_actor` (45-103) | Key nào là client nào; n8n luôn là `N8N_BOT` | Thứ tư: lý do n8n không duyệt được |
| `modules/ai_extraction/router.py · extract_invoice_document` (101-143) | Endpoint n8n gọi, gắn `linked_invoice_status` | Thứ năm |
| `modules/finance_ap/router.py · SubmitActorDep, ApproveActorDep` (48-55) | N8N_BOT được nộp, không được duyệt | Cùng lúc với security.py |
| `main.py · finance_hitl_console` (70-79) | Đọc `static/hitl.html`, trả kèm `Cache-Control: no-store`, `X-Content-Type-Options: nosniff` | Thứ sáu |
| `static/hitl.html` (3157 dòng, script bắt đầu ở 1807) | Portal vanilla JS: duyệt, upload AI, ERP | Đọc theo hàm, không đọc tuần tự (xem mục 4.5) |
| `tests/unit/test_n8n_workflows.py` | 5 test kiểm cấu trúc JSON workflow, gồm option của Webhook (N1) và nhánh gửi lại hóa đơn đã chốt (H14) | Đọc cùng workflow |
| `tests/integration/test_hitl_ui.py` | 4 test kiểm `/hitl`: header, endpoint, không CDN, không `innerHTML`, không lộ key | Đọc cùng hitl.html |

Thứ tự gợi ý: README runbook → intake JSON → security.py → ai_extraction router → error handler → main.py → hitl.html → hai file test.

## 4. Các khái niệm cốt lõi

### 4.1 n8n chỉ điều phối, luật nghiệp vụ ở FastAPI

Trong workflow không có một phép tính tiền nào, không có so sánh PO/GRN, không có kiểm SoD. Node Switch chỉ **đọc** kết quả mà FastAPI đã quyết định (`status`, `linked_invoice_status`). Phần quyết định nằm ở:

```python
# core/security.py:73-74
if client is ApiClient.N8N:
    return ActorContext(actor_id=N8N_ACTOR_ID, role=ActorRole.N8N_BOT)
```

Đọc đoạn này thế nào: danh tính được suy ra từ **key**, không từ header. Dù n8n gửi kèm `X-Actor-Role: CHECKER`, hàm vẫn trả `svc-n8n` / `N8N_BOT` và bỏ qua header. Sau đó `ApproveActorDep` (`finance_ap/router.py:52-55`) chỉ cho `CHECKER` và `ADMIN`, nên mọi lệnh `POST /invoices/{id}/approve` từ n8n nhận `403 FORBIDDEN_ROLE`. Ngược lại `SubmitActorDep` (dòng 48-51) và `UploadActorDep` (`ai_extraction/router.py:75-78`) có `N8N_BOT`, nên n8n nộp và tải file được.

Hệ quả thiết kế: kể cả khi ai đó sửa workflow trên giao diện n8n (thêm một node gọi `/approve`), API vẫn chặn. Luật nằm ở chỗ có test, có review code, có migration; workflow JSON thì ai có quyền vào n8n editor cũng sửa được.

`config.py:57` còn bắt hai key phải khác nhau. Nếu `N8N_API_KEY == PORTAL_API_KEY`, app dừng lúc khởi động, vì khi đó n8n cầm key của Portal và tự khai được vai CHECKER.

### 4.2 Retry, timeout và vì sao retry ở đây an toàn

```json
"options": { "timeout": 30000 },
"retryOnFail": true, "maxTries": 3, "waitBetweenTries": 2000
```

(`ap-invoice-intake.workflow.json:49-63`.) Node HTTP chờ tối đa 30 giây cho mỗi lần gọi, thử tối đa 3 lần, nghỉ 2 giây giữa các lần. AI trong FastAPI có `ai_timeout_seconds` mặc định 20 giây (`core/config.py:47`), nên 30 giây chừa chỗ cho phần kiểm và ghi DB.

Retry một request có ghi dữ liệu thường nguy hiểm: lần 1 có thể đã ghi xong nhưng mạng đứt trước khi n8n nhận phản hồi, lần 2 ghi thêm một bản. Ở đây có hai lớp chống trùng:

- Cùng file thì cùng SHA-256, `service.py:341-352` trả lại bản ghi cũ mà không gọi AI lần nữa, response có header `X-Extraction-Deduplicated: true` và `deduplicated: true`.
- Nộp sang `finance_ap` dùng idempotency key suy ra từ SHA-256 + `prompt_version` (`service.py:458`), nên dù `_maybe_auto_submit` chạy lại cũng không sinh hóa đơn thứ hai.

Idempotency nghĩa là gọi một lần hay gọi nhiều lần với cùng đầu vào thì kết quả trong hệ thống như nhau. Đây là điều kiện để bật retry ở phía caller mà không sợ ghi trùng.

### 4.3 Switch đọc `linked_invoice_status` trước `math_preview`

```text
leftValue: {{$json.linked_invoice_status ?? $json.math_preview?.suggested_status}}
```

`math_preview` chỉ là kiểm toán học không trạng thái: subtotal + VAT có khớp total không. Nó **không** biết hóa đơn có PO hay không, PO còn ngân sách không. `linked_invoice_status` là trạng thái thật sau đối chiếu 3 chiều trong `finance_ap`. Một hóa đơn cộng số đúng nhưng không có PO sẽ có `math_preview.suggested_status = AUTO_VALIDATED` mà `linked_invoice_status = NEEDS_FINANCE_REVIEW`. Test `test_auto_submit_exposes_needs_review_when_math_valid_but_no_po` (`tests/integration/test_ai_extraction_api.py:218`) giữ đúng trường hợp này. Nếu Switch đọc `math_preview` trước, hóa đơn Non-PO sẽ bị báo `info` "sẵn sàng duyệt" thay vì `warning`.

Toán tử `??` lấy vế phải khi vế trái là `null`/`undefined`, nên khi chưa có hóa đơn liên kết (không auto-submit), Switch vẫn có `math_preview` để dùng.

Rule 2 chỉ đọc `linked_invoice_status`, không dùng `math_preview`. Lý do: các trạng thái `APPROVED`, `REJECTED`, `POSTED_TO_ERP` chỉ có thể đến từ sổ AP, tức là đã có người duyệt hoặc từ chối. Tình huống thật: kế toán đã duyệt hóa đơn hôm qua, hôm nay nhà cung cấp gửi lại cùng file. FastAPI trả bản extraction cũ (`deduplicated: true`, `status: SUBMITTED`) kèm trạng thái hóa đơn hiện tại. Không có gì mới để báo, nên n8n chỉ trả lời người gửi. Rule 0 và 1 không bao giờ khớp cùng lúc với rule 2, vì `linked_invoice_status` không thể vừa là `AUTO_VALIDATED` vừa là `APPROVED`.

### 4.4 Alert không được làm hỏng luồng tiếp nhận

Ba node Alert đều có `continueOnFail: true` (dòng 204, 225, 246). Khi `OPS_ALERT_WEBHOOK_URL` trống hoặc Slack/Discord đang lỗi, node Alert không ném lỗi mà chuyển tiếp một item chứa thông tin lỗi. Vì vậy `Respond to Webhook` lấy dữ liệu bằng `$('FastAPI AI Extract & Auto-Submit').item.json` chứ không dùng `$json`: nếu dùng `$json`, response sẽ chứa output lỗi của node Alert thay vì kết quả trích xuất.

Lý do nghiệp vụ: hóa đơn đã nằm trong sổ AP rồi. Kênh chat hỏng không được biến thành "tiếp nhận thất bại", vì người gửi sẽ gửi lại và tạo nhiễu. Ngược lại, node gọi FastAPI **không** bật `continueOnFail`: FastAPI lỗi là sự cố thật, phải đi sang error workflow.

### 4.5 Error workflow

`ap-invoice-error-handler.workflow.json` có 3 node:

- `Error Trigger` (dòng 4-14) được n8n gọi khi một workflow trỏ tới nó bị lỗi.
- `Format Incident` (Set node, dòng 15-79) gom `workflow_name`, `failed_node` (`execution.lastNodeExecuted`), `error_message`, `execution_id`, `execution_url`, `occurred_at`, gán `severity: critical`. Mọi biểu thức đều có `?? 'unknown'` để payload lỗi thiếu trường vẫn tạo được cảnh báo.
- `Send Incident Alert` (dòng 80-103) gửi tới cùng `OPS_ALERT_WEBHOOK_URL`, retry 2 lần, `continueOnFail: true` để workflow xử lý lỗi không tự sinh lỗi mới.

Một chi tiết vận hành ở runbook (`README.md:57`, `:114`): file JSON tham chiếu error workflow theo **tên** (`"errorWorkflow": "PEB AP Invoice Error Handler"`) để import được sang instance khác, còn n8n lưu theo **ID**. Sau khi import phải chọn lại Error Workflow trong Settings của workflow intake; nếu không, n8n có thể báo error handler "not active".

### 4.6 n8n trong Docker gọi FastAPI trên máy host

n8n chạy trong container (thư mục `n8n-lab` riêng, không nằm trong `docker-compose.yml` của repo). Trong container, `127.0.0.1` là chính container, không phải máy Windows. `host.docker.internal` là tên Docker Desktop cấp để container gọi ra máy host. Vì vậy:

- URL trong node HTTP là `http://host.docker.internal:8000/...` (dòng 24).
- FastAPI trên host phải nghe `0.0.0.0:8000` thay vì `127.0.0.1` (`README.md:43-47`). Nếu không, n8n báo `ECONNREFUSED`.
- Ngược lại, link `hitl_url: 'http://127.0.0.1:8000/hitl'` trong alert là link cho **người** bấm trên trình duyệt máy host, nên dùng `127.0.0.1` là đúng.

Biến môi trường n8n cần có: `FINANCE_N8N_API_KEY` (bằng `N8N_API_KEY` của FastAPI), `OPS_ALERT_WEBHOOK_URL`, và `N8N_BLOCK_ENV_ACCESS_IN_NODE=false` để biểu thức `$env.*` đọc được env (`README.md:22-34`). Không có giá trị secret nào nằm trong JSON; test `test_workflows_contain_no_hardcoded_secrets` quét các mẫu `sk-`, `AIza`, `ghp_`, webhook Slack/Discord.

### 4.7 Portal `/hitl`: một file HTML, không CDN, không `innerHTML`

`main.py:70-79` đọc file mỗi lần gọi và trả với `Cache-Control: no-store` (trình duyệt không cache trang có dữ liệu tài chính) và `X-Content-Type-Options: nosniff`.

Giao diện có 3 khung (`viewInvoices` dòng 1603, `viewAi` dòng 1653, `viewErp` dòng 1710), mở bằng 4 mục điều hướng vì khung hóa đơn có hai chế độ "Hàng đợi duyệt" và "Tất cả hóa đơn" (`switchView`, dòng 2273):

| Khung | Gọi API | Điểm cần nhớ |
|---|---|---|
| Hóa đơn: danh sách, chi tiết, duyệt/từ chối | `GET /finance-ap/invoices`, `GET /invoices/{id}`, `POST .../approve`, `POST .../reject` | Gửi `expected_version` (optimistic lock); 409 hiện nút "Tải lại bản mới"; cảnh báo SoD trước khi bấm |
| AI & FinOps | `POST /ai-extraction/invoices?auto_submit=...`, `GET /extractions`, `GET /metrics` | Ô `auto_submit` mặc định bật (dòng 1680); hiển thị kết quả dedup SHA-256; `/metrics` chỉ CHECKER/ADMIN |
| ERP Outbox & đối soát | `GET /erp-integration/outbox`, `/reconciliation`, `POST /outbox/dispatch`, `POST /outbox/{id}/retry` | Nút Retry chỉ hiện với bản ghi `FAILED` (dòng ~2847); trạng thái `in_sync` hiện "ĐỒNG BỘ"/"LỆCH SỔ" |

**Optimistic lock trên giao diện.** Khi mở chi tiết, trang lưu `inv.version`. Bấm duyệt gửi `{ expected_version: inv.version }` (`submitApprove`, dòng 2582-2599). Nếu một kế toán khác đã duyệt trước, server trả 409; trang hiện banner lỗi kèm nút tải lại (dòng 2451-2463) thay vì ghi đè. Trang chỉ hiện nút duyệt khi trạng thái là `NEEDS_FINANCE_REVIEW` hoặc `AUTO_VALIDATED` (dòng 2514), và cảnh báo SoD nếu `actorId` trùng `created_by` (dòng 2516). Cảnh báo này chỉ để tiện người dùng; chốt chặn thật vẫn là 403 `SOD_VIOLATION` ở server.

**Chống XSS.** XSS (cross-site scripting) xảy ra khi dữ liệu do người ngoài kiểm soát được chèn vào trang như HTML và chạy thành script. Ở đây dữ liệu nguy hiểm là chính nội dung hóa đơn: tên dòng hàng, `invoice_no`, `validation_errors` đều do AI đọc từ file nhà cung cấp gửi. Một hóa đơn có dòng hàng `<img src=x onerror=...>` sẽ chạy script nếu trang dùng `innerHTML`. Trang dựng DOM bằng một helper duy nhất:

```js
// static/hitl.html:1882-1888
function el(tag, props, ...children) {
  const node = document.createElement(tag);
  ...
  else if (k === "text") node.textContent = String(v);
```

`textContent` luôn coi chuỗi là chữ thuần, trình duyệt không phân tích thành thẻ. Con của `el` nếu là chuỗi thì bọc bằng `document.createTextNode`. Test `test_hitl_script_avoids_innerhtml_and_external_cdn` cấm `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write` trong script, và cấm `<script src=...>` / `<link href="https://...">`. Không tải CDN nghĩa là không có bên thứ ba nào chèn được script vào trang đang cầm API key.

**Key và danh tính.** Người dùng nhập `PORTAL_API_KEY`, `X-Actor-Id`, `X-Actor-Role` vào hộp thoại phiên; trang lưu vào `sessionStorage` (dòng 2106-2108) và gửi kèm mọi request (`authHeaders`, dòng 1999-2005). `sessionStorage` mất khi đóng tab và không chia sẻ giữa các tab, tốt hơn `localStorage`, nhưng script nào chạy trên trang vẫn đọc được. Theme và phím tắt thì lưu `localStorage` vì không nhạy cảm.

Giới hạn quan trọng phải nói thật khi phỏng vấn: **danh tính Portal là tự khai.** Ai có portal key có thể tạo hóa đơn với `X-Actor-Id: a` rồi duyệt với `X-Actor-Id: b`, vai `CHECKER`. Ràng buộc `created_by != approved_by` ở service và DB vẫn đúng, nhưng dữ liệu đưa vào nó không được xác thực. `docs/adr/002-portal-session-auth.md` đề xuất đăng nhập `POST /api/v1/auth/login`, cookie phiên `HttpOnly`, server lấy actor từ session; trạng thái ADR là **Proposed, chưa triển khai**. Đường n8n giữ nguyên trong ADR đó.

**Trường mới: Mẫu số / Ký hiệu.** Commit `d2bdf18` thêm dòng hiển thị `invoice_template_code / invoice_series` trong chi tiết hóa đơn (dòng 2480), chỉ hiện khi có `invoice_series`. Đây là hai trường định danh hóa đơn điện tử Việt Nam (ví dụ `1 / C26TAA`) mà `finance_ap` dùng để chống trùng theo bộ mẫu số + ký hiệu + số (xem `02-finance-ap.md`). Kế toán cần thấy chúng để phân biệt hai hóa đơn cùng số nhưng khác ký hiệu.

**Self-test trong trình duyệt.** Mở `/hitl?selftest` thì `runSelfTest` (dòng 3131) kiểm 5 việc: khung chính có, mở/đóng command palette và hộp thoại phiên, chuyển view, định dạng tiền. Kết quả hiện ở tiêu đề tab: `SELFTEST OK 5` hoặc `SELFTEST FAIL x/5`.

### 4.8 Portal React đang làm (nhánh khác)

Trên nhánh `feat/portal-bff` (worktree `D:/TESO/INTERVIEW/finance-ai-lab-portal`, commit `82605ca`) có app `apps/hitl-react/`: React 19, Redux Toolkit, React Router, Vite, kiểu TypeScript sinh từ `openapi.json`, test bằng Testing Library + MSW. Cấu trúc chia theo `features/` (invoices, extraction, erp, session) tương ứng ba khung của `/hitl`. Nhánh này chưa merge vào `main`; ADR-002 dự kiến làm phần đăng nhập cùng đợt. Khi phỏng vấn, nói rõ đây là phần đang luyện.

## 5. Quyết định thiết kế và đánh đổi

| Quyết định | Lý do | Phương án khác | Khi nào nên đổi |
|---|---|---|---|
| n8n chỉ gọi API, không chứa luật | Luật có test, review, phân quyền; workflow sửa được qua UI không qua review | Viết Function node tính 3-way match trong n8n | Không nên đổi cho luật tiền; chỉ đưa vào n8n các việc định tuyến, thông báo, lịch chạy |
| Key quyết định danh tính, mỗi client một key | Header do client tự khai thì không tin được (xem lỗi F1) | Một key chung + header role | Production: n8n dùng OAuth client credentials hoặc mTLS; người dùng dùng OIDC |
| Switch phân nhánh, fallback = MANUAL_ENTRY | Trạng thái lạ nào cũng rơi về nhánh cần người xem, không lọt im lặng | Thêm rule riêng cho mỗi trạng thái | Khi có trạng thái cần xử lý riêng. Ví dụ đã làm: rule cho hóa đơn đã chốt (H14), vì fallback "AI không đạt" gán nhầm thông điệp cho trường hợp đó |
| Alert `continueOnFail`, FastAPI node thì không | Kênh chat lỗi không được chặn tiếp nhận; FastAPI lỗi là sự cố thật | Cho alert lỗi làm workflow lỗi | Nếu cảnh báo là bắt buộc theo quy định, thêm hàng đợi alert riêng thay vì chặn intake |
| `/hitl` là một file HTML vanilla JS | Không build, không phụ thuộc npm, dễ kiểm bằng test regex | React SPA | Khi giao diện lớn dần, cần component dùng lại và test UI thật: đang làm ở `feat/portal-bff` |
| Key Portal trong `sessionStorage` | Lab chưa có đăng nhập | Cookie `HttpOnly` + BFF | ADR-002 (Proposed) |

## 6. Lỗi đã sửa trong module này

### N1 (Med): n8n Webhook không đọc được file multipart

- **Trước khi sửa:** `curl -F "file=@..."` vào webhook `ap-invoice-intake`: node HTTP chạy đủ 3 lần retry rồi báo `The item has no binary field 'file'`. FastAPI không nhận request nào.
- **Nguyên nhân:** node Webhook đặt `options.binaryPropertyName: "file"`. Ở n8n 3.4.5, nhánh xử lý form multipart cộng số thứ tự vào tên này, nên binary được lưu thành `file0`, trong khi node HTTP tìm `inputDataFieldName: "file"`. Thử thêm `binaryData: true` cũng sai, vì chế độ đó nuốt cả body multipart thành một file thô thay vì tách field.
- **Cách sửa:** commit `d79355b` đổi `"options": { "binaryPropertyName": "file" }` thành `"options": {}` (`ap-invoice-intake.workflow.json:9`). Không đặt tùy chọn nào thì field multipart giữ nguyên tên `file`. Runbook ghi lại triệu chứng ở `README.md:115`.
- **Kiểm chứng:** chạy thật qua n8n với file 03 (SUBMITTED, lần hai deduplicated) và file 06 (MANUAL_ENTRY), theo `docs/lab-notes.html`. Lúc đầu `test_intake_workflow_structure_and_required_nodes` chưa kiểm option của Webhook, nên thêm lại `binaryPropertyName` thì unit test vẫn xanh. Commit `a1b397b` bổ sung vào test này hai assert: `"binaryPropertyName" not in webhook_options` và `"binaryData" not in webhook_options` (`tests/unit/test_n8n_workflows.py:89-91`). Từ đó N1 có cả bằng chứng runtime lẫn unit test chặn tái phát. Unit test chỉ kiểm JSON, không chạy n8n, nên nó chặn đúng cấu hình đã gây lỗi chứ không chứng minh n8n bản mới xử lý multipart y như 3.4.5.

Kể khi phỏng vấn:

> "Every webhook upload failed with 'no binary field file' after three retries, and FastAPI never saw a request. I read the installed n8n 3.4.5 Webhook node source and found that `binaryPropertyName` makes the multipart path rename the field to `file0`. I removed the option so the field keeps its name, then verified the submitted, deduplicated and manual-entry branches end to end."

Bài học rút ra: lỗi tích hợp giữa hai hệ thống thường nằm ở chỗ đặt tên và định dạng (field name, content type), và retry không sửa được lỗi cấu hình, chỉ làm chậm việc phát hiện.

### H14 (Med): gửi lại file của hóa đơn đã chốt bị báo động `high` sai nội dung

- **Trước khi sửa:** hóa đơn đã `APPROVED` (hoặc `REJECTED`, `POSTED_TO_ERP`). Nhà cung cấp gửi lại đúng file đó vào webhook. FastAPI trả `status: SUBMITTED`, `deduplicated: true`, `linked_invoice_status: APPROVED`. Switch khi đó chỉ có rule cho `AUTO_VALIDATED` và `NEEDS_FINANCE_REVIEW`, nên item rơi vào output dự phòng `MANUAL_ENTRY`, và node `Notify Ops / Finance (Manual Entry)` gửi `severity: high` với thông điệp "AI không đạt ngưỡng tin cậy hoặc lỗi schema". Cùng lúc đó Respond lại trả `ok: true`. Không sai tiền hay dữ liệu, nhưng Ops nhận một cảnh báo khẩn sai sự thật, và cảnh báo giả lặp lại làm người ta quen bỏ qua cảnh báo thật.
- **Nguyên nhân:** fallback được thiết kế cho "AI không đọc được", nhưng thực tế nó hứng mọi trường hợp không có rule, kể cả trường hợp hợp lệ chưa ai nghĩ tới.
- **Cách sửa (commit `a1b397b`):** thêm rule thứ 3 (`SUBMITTED_ALREADY_PROCESSED`, mục 2 bước 4) nối thẳng `Respond to Webhook`, không báo động. Runbook `workflows/n8n/README.md:8-14` liệt kê 4 nhánh và thêm `linked_invoice_status` vào JSON trả về.
- **Test:** `test_reupload_of_already_processed_invoice_skips_alerts` (`tests/unit/test_n8n_workflows.py:189`). Test tìm đúng một rule chứa đủ ba trạng thái `APPROVED`, `REJECTED`, `POSTED_TO_ERP`, kiểm rule đó có điều kiện `SUBMITTED`, kiểm output tương ứng chỉ nối tới node Respond, và kiểm output dự phòng (vị trí `len(rules)`) vẫn nối tới `Notify Ops / Finance (Manual Entry)`. Assert cuối quan trọng: nó đảm bảo bản sửa không vô tình tắt luôn cảnh báo cho ca `MANUAL_ENTRY` thật. `test_intake_workflow_structure_and_required_nodes` cũng đổi `len(switch_outputs)` từ 3 thành 4.
- **Việc vận hành:** sửa file JSON trong repo không tự đổi workflow đang chạy. Instance n8n đang dùng phải import lại `ap-invoice-intake.workflow.json` (rồi chọn lại Error Workflow trong Settings như mục 4.5), nếu không nó vẫn chạy Switch 3 output cũ.

> "Re-uploading the file of an already approved invoice fired a high-severity 'AI below threshold' alert, because the n8n switch only had rules for the two review states and everything else fell into the manual-entry fallback. I added an explicit rule for finalized invoices that responds without alerting, and the test also pins that the fallback still alerts for genuine manual-entry results."

### F1 (High, liên quan): n8n tự khai CHECKER để duyệt

Lỗi này nằm ở `core/security.py` (chi tiết ở `01-core.md`) nhưng là nền móng của câu "n8n không được duyệt". Trước khi sửa, một key dùng chung kèm `X-Actor-Role: checker` nhận 200 APPROVED. Sau khi sửa, key n8n luôn là `N8N_BOT`. Test: `test_n8n_key_cannot_self_declare_checker_to_approve` và `test_n8n_key_always_acts_as_bot_identity` (`tests/integration/test_regressions_day1_review.py:38`, `:47`).

> "Our automation bot could approve invoices just by sending a role header. I split the keys per client and made the n8n key always resolve to a bot identity, so approval now needs a human checker no matter what the workflow sends."

### Thay đổi nhỏ ở `/hitl` (không có id lab-notes)

Commit `ee708a7` sửa số đếm trên badge: trước đó badge đếm từ `state.invoices`, là danh sách đã lọc theo `?status=...`, nên khi lọc một trạng thái thì số "Tất cả hóa đơn" bị sai. Commit này cũng thêm favicon rỗng `data:,` để trình duyệt không gọi `/favicon.ico` bị 404. Hàm `loadInvoiceTotals` (dòng 2156-2165) gọi riêng `?limit=200` để đếm trên toàn sổ.

## 7. Thực hành tự làm

Làm trên nhánh nháp: `git switch -c study/n8n-hitl`. Khôi phục file sau mỗi bài: `git checkout -- <file>`. Lệnh unit test chạy từ thư mục repo:

```powershell
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests\unit\test_n8n_workflows.py -q
```

Bản gốc cho 5 dấu chấm, tức 5 test đều đạt (đã chạy xác nhận trên `17b190b`).

### Bài 1: Lần theo một curl qua các node (đọc, không cần chạy n8n)

- **Bắt đầu:** mở `ap-invoice-intake.workflow.json` và `workflows/n8n/README.md` mục 3.
- **Việc làm:** với từng file trong bảng dưới, ghi ra: giá trị `status` và `linked_invoice_status` FastAPI trả về, Switch đi output số mấy, node Alert nào chạy, JSON Respond có `ok` bằng gì.

| File | Gợi ý |
|---|---|
| `01_peb_usd_po_matched.txt` lần 1 | Khớp PO |
| `01_peb_usd_po_matched.txt` lần 2 | Đọc `service.py:341-352` |
| `04_math_mismatch_vat_error.txt` | Lệch VAT |
| `05_blurry_scan_low_confidence.txt` | Confidence thấp |
| `01_peb_usd_po_matched.txt` lần 3, sau khi CHECKER đã duyệt hóa đơn trên `/hitl` | Hóa đơn đã chốt |

- **Cần quan sát:** lần 2 của file 01 vẫn đi nhánh info nhưng `deduplicated: true` và không tốn token; file 05 có `ok: false`, `linked_invoice_id: null`, đi output 3 (fallback); lần 3 của file 01 có `linked_invoice_status: APPROVED`, đi output 2 và không node Alert nào chạy (H14).
- **Nếu có n8n chạy sẵn:** gửi đúng lệnh curl trong runbook và so với dự đoán; mở Executions trong n8n để xem dữ liệu đi qua từng node.

### Bài 2: Phá Switch, xem test bắt được

- **Việc làm:** trong `connections` của `Route by Extraction & Math Status` (dòng 289-320), xóa mảng thứ tư (nối tới `Notify Ops / Finance (Manual Entry)`).
- **Chạy:** lệnh unit test ở trên.
- **Cần quan sát:** `test_intake_workflow_structure_and_required_nodes` thất bại ở `assert len(switch_outputs) == 4`, và `test_reupload_of_already_processed_invoice_skips_alerts` cũng thất bại vì không còn output dự phòng ở vị trí `len(rules)`. Ý nghĩa thực tế: hóa đơn MANUAL_ENTRY sẽ không có cảnh báo, và vì `Respond to Webhook` nằm sau node Alert nên nhánh này không còn đi tới node trả lời; người gửi không nhận được JSON gọn như thiết kế (hành vi cụ thể của n8n khi đó chưa được chạy thử).
- **Biến thể H14:** khôi phục, rồi xóa nguyên rule thứ 3 (khối có `outputKey: SUBMITTED_ALREADY_PROCESSED`, dòng 135-167, nhớ xóa cả dấu phẩy trước nó) nhưng giữ nguyên `connections`. Dự đoán trước: test cấu trúc vẫn xanh vì vẫn đủ 4 mảng output; chỉ `test_reupload_of_already_processed_invoice_skips_alerts` đỏ ở `assert len(final_rules) == 1` (cả bài 2 lẫn biến thể này đã được kiểm theo cách ghi ở biến thể 2). Bài học: đếm output không đủ để chứng minh định tuyến đúng, cần test kiểm rule nào nối tới node nào.
- **Biến thể 2:** khôi phục, rồi đổi biểu thức `linked_invoice_status ?? math_preview?.suggested_status` của rule 0 (hoặc rule 1) thành chỉ `$json.math_preview?.suggested_status`. Dự đoán: `test_intake_workflow_structure_and_required_nodes` đỏ ở `assert "linked_invoice_status" in status_conditions[0]["leftValue"]`, vì test giờ kiểm điều kiện trạng thái của **từng** rule chứ không chỉ tìm chuỗi trong cả Switch. (Sau khi thêm rule 3 ở `a1b397b`, phép tìm chuỗi cũ không còn bắt được lỗi này, nên test đã được siết lại; mutation đã kiểm: 1 failed.)
- **Khôi phục:** `git checkout -- workflows/n8n/ap-invoice-intake.workflow.json`.

### Bài 3: Phá `continueOnFail` và lộ secret

- **Việc làm A:** đổi `"continueOnFail": true` ở node `Notify Ops / Finance (Needs Review)` (dòng 225) thành `false`. Chạy unit test: `test_intake_fastapi_node_contract_and_env_auth` thất bại. Trả lời: nếu Slack lỗi đúng lúc này, người gửi hóa đơn nhận gì, và hóa đơn đã vào sổ hay chưa?
- **Việc làm B:** khôi phục, rồi thay giá trị header `X-API-Key` (dòng 30) bằng chuỗi giả `sk-AAAAAAAAAAAAAAAAAAAAAAAA`. Chạy lại: `test_workflows_contain_no_hardcoded_secrets` thất bại; đồng thời `test_intake_fastapi_node_contract_and_env_auth` cũng thất bại vì giá trị không còn chứa `$env.FINANCE_N8N_API_KEY`.
- **Khôi phục:** `git checkout -- workflows/n8n/ap-invoice-intake.workflow.json`.

### Bài 4: Phá chốt XSS của `/hitl` (integration test)

- **Điều kiện:** cần Postgres local cổng 5439 (`docker compose up -d postgres`). Mọi lần chạy có file trong `tests/integration` đều làm `tests/conftest.py` xóa và tạo lại DB `finance_ai_lab_test` (không đụng DB dev), dù riêng `test_hitl_ui.py` không truy vấn DB.
- **Việc làm:** trong `clearNode` (`hitl.html:1878-1880`), thay vòng `while` bằng `node.innerHTML = "";`.
- **Chạy:** `.\.venv\Scripts\python.exe -m pytest tests\integration\test_hitl_ui.py -q`
- **Cần quan sát:** `test_hitl_script_avoids_innerhtml_and_external_cdn` thất bại với thông báo `Forbidden DOM sink 'innerHTML'`. Gán chuỗi rỗng thực ra vô hại; tự nghĩ vì sao repo vẫn chọn cấm tuyệt đối thay vì xét từng chỗ (gợi ý: test regex đơn giản, review dễ, không ai phải nhớ ngoại lệ).
- **Khôi phục:** `git checkout -- src/finance_ai_lab/static/hitl.html`.

## 8. Câu hỏi tự kiểm

**Câu 1.** Một người có quyền sửa workflow trên n8n editor thêm node `POST /api/v1/finance-ap/invoices/{id}/approve` kèm header `X-Actor-Role: CHECKER`. Điều gì xảy ra?

A. Duyệt thành công vì header đã khai CHECKER.
B. 403, vì key n8n luôn thành `N8N_BOT`, mà endpoint duyệt chỉ nhận CHECKER/ADMIN.
C. 401, vì n8n không được gửi `X-Actor-Role`.
D. Thành công nếu `X-Actor-Id` khác người tạo hóa đơn.

<details><summary>Đáp án</summary>

B. `get_actor` (`core/security.py:73-74`) bỏ qua header với client n8n và trả `N8N_BOT`; `ApproveActorDep` chỉ cho CHECKER/ADMIN nên `require_roles` trả `403 FORBIDDEN_ROLE`. A và D là nhầm lẫn phổ biến: nghĩ rằng role do header quyết định (đúng như lỗi F1 trước khi sửa). C sai vì header thừa không bị từ chối, chỉ bị bỏ qua.
</details>

**Câu 2.** Vì sao Switch đọc `linked_invoice_status` trước `math_preview.suggested_status`? Cho một ví dụ hai giá trị này khác nhau.

<details><summary>Đáp án</summary>

`math_preview` chỉ kiểm subtotal + VAT = total, không biết PO/GRN. `linked_invoice_status` là trạng thái thật sau đối chiếu 3 chiều trong sổ AP. Ví dụ: hóa đơn cộng số đúng nhưng không có PO cho `math_preview = AUTO_VALIDATED`, còn `linked_invoice_status = NEEDS_FINANCE_REVIEW` (test `test_auto_submit_exposes_needs_review_when_math_valid_but_no_po`). Đọc `math_preview` trước sẽ báo `info` cho một hóa đơn cần kế toán xem.
</details>

**Câu 3.** Node HTTP gọi FastAPI có retry 3 lần. Lần 1 FastAPI đã ghi xong nhưng n8n timeout ở giây 30, lần 2 gửi lại cùng file. Sổ AP có mấy hóa đơn?

A. Hai, vì retry gửi request mới.
B. Một, nhờ dedup SHA-256 ở bảng extraction và idempotency key khi nộp sang `finance_ap`.
C. Không có, vì timeout làm FastAPI rollback.

<details><summary>Đáp án</summary>

B. Lần 2 tìm thấy bản ghi theo SHA-256 (`service.py:341-352`) và trả lại với `deduplicated: true`; nếu cần nộp, idempotency key `ai-ext-<sha>-<prompt_version>` cũng trả lại hóa đơn cũ. C sai: timeout ở phía n8n không hủy transaction đang chạy ở FastAPI; đây chính là tình huống "không biết bên kia đã ghi chưa" mà idempotency giải quyết.
</details>

**Câu 4.** `OPS_ALERT_WEBHOOK_URL` để trống. Gửi file hợp lệ vào webhook. Người gửi nhận gì, và error workflow có chạy không?

<details><summary>Đáp án</summary>

Node Alert lỗi nhưng có `continueOnFail: true`, nên luồng đi tiếp tới `Respond to Webhook`, người gửi nhận JSON bình thường (`ok: true`, `status: SUBMITTED`). Response vẫn đúng vì nó đọc `$('FastAPI AI Extract & Auto-Submit').item.json`, không đọc output lỗi của node Alert. Error workflow không chạy vì không có node nào ném lỗi.
</details>

**Câu 5.** Trang `/hitl` có hiện cảnh báo SoD khi `actorId` trùng người tạo. Vì sao vẫn chưa thể nói hệ thống đã thực thi SoD thật?

<details><summary>Đáp án</summary>

Vì `X-Actor-Id` do người dùng tự gõ và lưu trong `sessionStorage`. Server kiểm `created_by != approved_by` đúng, nhưng cùng một người cầm portal key có thể tạo với id `a` rồi duyệt với id `b`. Cảnh báo trên giao diện chỉ là tiện ích. Muốn SoD có hiệu lực cần server tự biết danh tính (session cookie theo ADR-002, hiện là Proposed, hoặc OIDC ở production).
</details>

**Câu 6.** Vì sao trong node HTTP gọi FastAPI dùng `host.docker.internal`, còn `hitl_url` trong alert dùng `127.0.0.1`?

<details><summary>Đáp án</summary>

Node HTTP chạy **trong** container n8n; ở đó `127.0.0.1` là chính container, nên phải dùng `host.docker.internal` để ra máy host (và FastAPI phải nghe `0.0.0.0`). `hitl_url` là link cho người bấm trên trình duyệt chạy ở máy host, nên `127.0.0.1` đúng. Nhầm lẫn hay gặp là nghĩ một URL dùng được cho cả hai phía.
</details>

**Câu 7.** Hóa đơn đã `POSTED_TO_ERP`. Nhà cung cấp gửi lại đúng file đó vào webhook. Với workflow hiện tại, Switch đi output nào và Ops nhận cảnh báo gì?

A. Output 3 (fallback), cảnh báo `high` vì không rule nào khớp.
B. Output 2, không có cảnh báo; người gửi nhận `ok: true`, `deduplicated: true`, `linked_invoice_status: POSTED_TO_ERP`.
C. Output 0, cảnh báo `info` vì extraction cũ là `EXTRACTED`.

<details><summary>Đáp án</summary>

B. Rule 2 khớp `status == SUBMITTED` và `linked_invoice_status` thuộc `APPROVED|REJECTED|POSTED_TO_ERP`, rồi nối thẳng `Respond to Webhook`. A là hành vi trước commit `a1b397b` (lỗi H14), và vẫn là hành vi nếu instance n8n chưa import lại JSON mới. C sai vì sau auto-submit, extraction ở trạng thái `SUBMITTED`, và Switch đọc `linked_invoice_status` chứ không đọc trạng thái extraction.
</details>

## 9. Còn mở / giới hạn

- **Đã đóng ở commit `a1b397b`:** cảnh báo `high` sai khi gửi lại file của hóa đơn đã chốt (H14, mục 6); unit test chặn tái phát N1 (mục 6); runbook liệt kê đủ `linked_invoice_status` trong response (`README.md:14`, khớp JSON dòng 251).
- **Workflow đang chạy chưa chắc đã có bản sửa H14.** Sửa JSON trong repo không cập nhật instance n8n; cần import lại `ap-invoice-intake.workflow.json`. Chưa có lần chạy thật nào qua n8n cho nhánh mới; bằng chứng hiện là unit test cấu trúc JSON.
- ~~Test ưu tiên `linked_invoice_status` đã yếu đi~~: đã đóng. Test cấu trúc giờ kiểm `leftValue` của điều kiện `AUTO_VALIDATED` và `NEEDS_FINANCE_REVIEW` trong từng rule phải đọc `linked_invoice_status` (xem bài 2 biến thể 2).
- **Gửi lại file của hóa đơn còn chờ duyệt vẫn báo lại** (static-source): `linked_invoice_status` là `AUTO_VALIDATED` hoặc `NEEDS_FINANCE_REVIEW` nên khớp rule 0 hoặc 1 và gửi lại cảnh báo `info`/`warning` lần nữa. Thông điệp không sai, chỉ trùng. Rule 2 cố ý chỉ bỏ báo cho hóa đơn đã chốt.
- **Retry cả lỗi 4xx:** `retryOnFail` thử lại cả 401/413/415/422, là lỗi cấu hình hoặc dữ liệu, thử lại không khỏi. Hệ quả chỉ là thêm khoảng 4 giây chờ (2 lần nghỉ 2 giây) trước khi vào error workflow (rủi ro, không phải lỗi).
- **Badge đếm tối đa 200:** `loadInvoiceTotals` gọi `?limit=200` (dòng 2158), nên khi sổ có hơn 200 hóa đơn, badge "Tất cả hóa đơn" dừng ở 200 và số "cần review" có thể thiếu.
- **Danh tính Portal tự khai**, key nằm trong `sessionStorage`; ADR-002 Proposed, chưa triển khai.
- n8n không nằm trong `docker-compose.yml` của repo; workflow chỉ được kiểm bằng test cấu trúc JSON và lần chạy thật ghi trong lab-notes. Không có test tự động chạy n8n thật.

## 10. Nhật ký thay đổi module

Lấy từ `git log -- workflows/n8n src/finance_ai_lab/static/hitl.html tests/unit/test_n8n_workflows.py tests/integration/test_hitl_ui.py`.

| Ngày | Commit | Thay đổi |
|---|---|---|
| 2026-12-10 | `8fbefc7` | Bản đầu: 2 workflow n8n, runbook, `/hitl` 3 khung, test cấu trúc workflow và test `/hitl` |
| 2026-12-11 | `d79355b` | Sửa N1: bỏ `binaryPropertyName` ở node Webhook |
| 2026-12-11 | `ee708a7` | `/hitl` đếm badge trên toàn sổ (`loadInvoiceTotals`); runbook thêm bước chọn Error Workflow bằng UI |
| 2026-12-11 | `d2bdf18` | `/hitl` hiển thị dòng "Mẫu số / Ký hiệu" |
| 2026-12-11 | `f9cca8c` | Runbook giải thích effective confidence ở nhánh MANUAL_ENTRY |
| 2026-12-11 | `a1b397b` | H14: Switch thêm rule thứ 3 cho hóa đơn đã chốt, nối thẳng Respond (4 output); test N1 kiểm option Webhook; runbook 4 nhánh và `linked_invoice_status` |
| (nhánh riêng) | `82605ca` trên `feat/portal-bff` | App React `apps/hitl-react`, chưa merge vào `main` |
| 2026-12-12 | `18afd27` merge + `8393280` | Merge `feat/portal-bff` vào `main`: React portal + NestJS BFF (phiên Redis) thay `/hitl` vanilla, redis thành service compose; sửa BFF forward `Idempotency-Key` (thiếu là 422 khi tạo invoice qua portal) |
| 2026-12-12 | `d508c3e` | Workflow email intake: IMAP (UNSEEN) → tách đính kèm/lọc logo → ZIP qua Compression → gom theo messageId ưu tiên XML → webhook intake; GreenMail lab profile `mail` |
