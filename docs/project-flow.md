# Toàn bộ luồng nghiệp vụ & bản đồ project `finance-ai-lab`

Tài liệu này là **bản đồ tổng** của project: một hóa đơn đi qua những hệ thống nào,
dữ liệu được kiểm ở đâu, tiền được bảo vệ bằng những chốt chặn nào, hạ tầng chạy
ra sao và những phần đã được kiểm chứng bằng bằng chứng nào. Đọc tài liệu này
trước, rồi học sâu theo từng module trong `docs/study/` (thứ tự ở mục 10).
`docs/lab-notes.html` giữ vai trò sổ flashcard; `docs/backlog-report.md` là nhật
ký backlog và các quyết định đã chốt.

Quy ước đọc bằng chứng trong tài liệu này: **đã kiểm chứng bằng test** là có test
tự động chạy qua; **đã chạy thật** là đã thực thi trên môi trường local và nhìn
thấy kết quả; **đã đọc từ mã nguồn** là kết luận suy ra khi đọc code, chưa chạy thử
riêng trường hợp đó.

---

## 1. Bức tranh toàn cảnh

```text
Nhà cung cấp gửi mail ──► GreenMail (SMTP/IMAP, chỉ lab) ──► n8n: Email Intake
                                                              │  (poll UNSEEN, tách đính kèm,
                                                              │   ZIP giải nén, ưu tiên XML)
Web/API khác ──► n8n: Webhook Intake ────────────────────────┤
                                                              ▼
Người dùng ──► React Portal :3000 ──► NestJS BFF ──► FastAPI :8000 ──► PostgreSQL
                     (cookie phiên)     (gắn key + actor)    │            ▲
                                                              │            │
                              ┌───────────────────────────────┴────────────┤
                              ▼              ▼                ▼            │
                        ai_extraction   finance_ap      erp_integration ───┘
                        XML/OCR/LLM     sổ AP + duyệt   outbox + worker
                                                              │
                                                              ▼
                                                     ERP (mô phỏng / HTTP)
```

| Thành phần | Việc của nó | Công nghệ | Chạy ở đâu |
|---|---|---|---|
| n8n (2 workflow intake + 1 error handler) | Nhận mail/webhook, tách đính kèm, gọi API, phân nhánh cảnh báo | n8n self-host | Instance `n8n-lab` riêng (ngoài compose của repo) |
| GreenMail | Hộp thư giả lập cho lab email | Docker, profile `mail` | Compose `docker-compose.yml:129` |
| FastAPI | Toàn bộ luật nghiệp vụ: trích xuất, đối chiếu, duyệt, outbox | Python 3.11, Pydantic v2 | Compose `:8000`, kind qua Service |
| PostgreSQL | Sổ nghiệp vụ duy nhất có tính bền vững | PostgreSQL 16 | Compose volume `pg_data` / kind PVC |
| Redis | Phiên đăng nhập portal | Redis 8, không persist | Compose / kind |
| Portal React + BFF | Giao diện cho Maker/Checker/Admin; trình duyệt không giữ API key | React 19, NestJS | `apps/hitl-react`, `apps/portal-bff` |
| ERP worker | Lấy outbox đã ghi trong DB rồi gửi sang ERP, retry có backoff | Cùng image Python | Compose / kind |

Nguyên tắc xuyên suốt: **n8n chỉ điều phối, luật nghiệp vụ nằm ở FastAPI**; dữ
liệu chỉ đi tiếp khi chặng trước đã kiểm xong; nghi ngờ thì hóa đơn rơi về hàng
chờ người xử lý (`MANUAL_ENTRY` hoặc `NEEDS_FINANCE_REVIEW`), không tự ghi sổ.

## 2. Luồng nghiệp vụ đầu-cuối (8 chặng)

### Chặng 1 — Tiếp nhận

Có hai cửa vào, hội tụ về cùng một API `POST /api/v1/ai-extraction/invoices`:

- **Webhook:** file multipart vào thẳng intake của n8n.
- **Email:** IMAP trigger chỉ lấy thư `UNSEEN` và đánh dấu đã đọc; workflow tách
  từng đính kèm, bỏ ảnh nhỏ giống logo chữ ký, giải nén ZIP, rồi mỗi thư chọn
  **một** tệp chuyển tiếp: có XML thì XML, không có thì từng PDF/ảnh. Vì sao chỉ
  một tệp mỗi thư? Để một chứng từ không bị gửi thành hai khoản phải trả. Đổi
  lại, thư chứa hai hóa đơn PDF khác nhau phải đảm bảo cả hai đều được chuyển
  (đã có test hành vi cho việc này).

### Chặng 2 — Trích xuất chứng từ

API kiểm tra tệp trước khi đọc nội dung: kích thước tối đa, đuôi/MIME trong danh
sách cho phép, và **magic bytes** thật của file (không tin header client gửi).
File XML ký số luôn đi qua bộ đọc XML riêng, bất kể cấu hình provider — đường
này không tốn phí LLM. Các file còn lại đi theo provider đã cấu hình:

| Provider | Cách đọc | Chi phí |
|---|---|---|
| `local` | Đọc text có cấu trúc (`KEY: value`, `ITEM: …`) hoàn toàn offline | $0 |
| `gemini` | Gửi file (kèm trang/PDF/ảnh) cho Gemini vision, yêu cầu JSON đúng schema | Quota Gemini |
| `openai_compatible` | Gọi gateway chuẩn OpenAI (địa chỉ/model trong `.env`) | Tùy gateway |
| `ocr_gemini` | Tesseract `vie+eng` chạy local biến ảnh/PDF thành text, rồi gửi text cho Gemini | OCR $0, phần LLM tính quota |

Chống trùng ở tầng file: SHA-256 của file kèm phiên bản prompt. File giống hệt
lần trước (đã trích được hoặc đã nộp) trả lại bản ghi cũ, không gọi lại LLM.

### Chặng 3 — Kiểm tra toán và “điểm tin cậy thực”

Output từ LLM/OCR được coi là **dữ liệu không tin cậy**. Nó phải qua Pydantic
`extra="forbid"` (field lạ bị từ chối), rồi các phép kiểm xác định bằng `Decimal`:
tổng dòng phải khớp subtotal, và subtotal − chiết khấu + VAT phải bằng tổng khai báo.

Điểm học quan trọng nhất của project nằm ở đây: **không dùng điểm confidence
LLM tự chấm**. Hệ thống tính *effective confidence*: nếu một kiểm tra toán thất
bại, điểm hiệu dụng bị ép về 0 dù model tự báo 0,97. Dưới ngưỡng
`AI_MIN_CONFIDENCE` (mặc định 0,75) thì hóa đơn rơi về `MANUAL_ENTRY`.

Ví dụ thật đã gặp khi chấm OCR: model trả `vat_rate = 10` vì chứng từ ghi
“Thuế suất GTGT: 10%”, trong khi hợp đồng dữ liệu quy định phân số `0.10`.
Schema chặn giá trị trên 0,30, nên mọi ca có thuế đều bị từ chối — hệ thống
thà không ghi sổ còn hơn ghi sai. Prompt sau đó được sửa để ghi rõ “vat_rate là
phân số”, và bộ chấm điểm tự động phát hiện ra vấn đề này trước khi người dùng
nhìn thấy nó trên dữ liệu thật.

### Chặng 4 — Ghi nhận vào sổ AP và đối chiếu 3 chiều

Chứng từ đạt kiểm tra được chuyển thành hóa đơn AP (`auto_submit`), kèm khóa
idempotency suy ra từ SHA-256. FastAPI đối chiếu với PO và GRN đã seed: cộng lũy
kế số tiền/số lượng đã xuất hóa đơn cho PO đó, so với giá trị PO và lượng đã
nhận. Trong transaction nộp hóa đơn có PO, dòng PO bị khóa (`FOR NO KEY UPDATE`)
để hai request đồng thời không cùng đọc số đã xuất hóa đơn cũ rồi cùng lọt qua.

Kết quả là một trong ba trạng thái khớp: `MATCHED`, `MISMATCH` (có danh sách
sai lệch cụ thể, ví dụ sai nhà cung cấp hoặc vượt ngân sách PO), hoặc `NO_PO`.
Hóa đơn vừa ghi có thể ở `AUTO_VALIDATED` (máy không thấy vấn đề — vẫn cần
người duyệt), `NEEDS_FINANCE_REVIEW`, `MANUAL_ENTRY`, `APPROVED`, `REJECTED`
hoặc `POSTED_TO_ERP`. Chống trùng nghiệp vụ theo bộ định danh hóa đơn Việt Nam:
MST + mẫu số + ký hiệu + số hóa đơn; thiếu một phía thì gắn cờ nghi trùng và
bắt soát bằng tay.

### Chặng 5 — Người dùng soát và duyệt trên portal

Portal React gọi NestJS BFF bằng cookie phiên `httpOnly` trong Redis. Trình
duyệt không giữ API key; BFF tự gắn key và danh tính lấy từ phiên. Maker tạo
hóa đơn, Checker/Admin duyệt hoặc từ chối. Ba lớp cùng chặn tự duyệt:

1. BFF gắn actor từ phiên — trình duyệt gửi header giả mạo cũng bị bỏ.
2. Service/repository kiểm `created_by != approved_by` khi duyệt.
3. Ràng buộc PostgreSQL giữ nguyên quy tắc này ở tầng dưới cùng.

Duyệt/từ chối mang `expected_version` (khóa lạc quan): hai checker cùng duyệt
một hóa đơn thì người thứ hai nhận `409`. Mỗi lần đổi trạng thái đều ghi một
dòng `approval_logs` bất biến — trigger ở migration `008` chặn sửa/xóa kể cả
người dùng DB mạnh tay sửa nhầm, chỉ mở cửa cho cơ chế dọn dữ liệu của test.

### Chặng 6 — Ghi outbox cùng giao dịch với quyết định duyệt

Trong **cùng một transaction** với lệnh duyệt, hệ thống cập nhật hóa đơn thành
`APPROVED`, ghi audit và chèn một dòng `erp_outbox` ở trạng thái `PENDING`.
Nhờ vậy không có tình huống “đã duyệt mà quên gửi ERP” hay “đã gửi ERP mà DB
chưa biết”: hoặc cả ba cùng thành công, hoặc không gì xảy ra.

### Chặng 7 — Worker gửi sang ERP

Worker riêng (tiến trình khác API) lấy các dòng outbox đủ hạn dùng
`FOR UPDATE SKIP LOCKED`, đánh dấu `PROCESSING` kèm lease 300 giây và bộ đếm
lần thử. Việc gọi ERP nằm **ngoài** transaction DB. Thành công thì cùng một
transaction: outbox `SENT` + hóa đơn `POSTED_TO_ERP` + audit. Thất bại thì
`FAILED` với backoff lũy thừa (30s → tối đa 3600s), tối đa
`ERP_OUTBOX_MAX_ATTEMPTS` lần (mặc định 5). Worker chết giữa lúc gửi: lease hết
hạn được claim lại; nếu đã là lần cuối, dòng chuyển `FAILED` với ghi chú *kết
quả chưa rõ* để người kiểm ERP trước khi bấm gửi lại — không gửi mù.

Mặc định worker dùng **ERP mô phỏng** trong tiến trình; chỉ khi truyền
`--erp-endpoint` mới gọi ERP HTTP thật kèm `Idempotency-Key`. Nghĩa là
`POSTED_TO_ERP` trong lab chưa phải bằng chứng đã hạch toán trên SAP/Odoo thật.

### Chặng 8 — Đối soát

`GET /api/v1/erp-integration/reconciliation` trả `in_sync` chỉ khi: không có
outbox `FAILED` **và** không có hóa đơn `APPROVED` bị coi là mồ côi (thiếu
outbox, outbox đã `SENT` mà hóa đơn chưa `POSTED_TO_ERP`, hoặc outbox
`PROCESSING` đã hết lease). Outbox còn `PENDING` đang chờ xử lý không làm mất
tính đồng bộ. Đây là endpoint kế toán mở ra mỗi sáng để biết sổ và ERP còn đang
khớp nhau hay không.

## 3. Đi xuyên một ví dụ bằng số thật

Hóa đơn mẫu VND (golden case 02) có subtotal 1.000.000, chiết khấu 100.000, VAT
8% trên phần còn lại = 72.000, tổng **972.000**. Trên representation OCR, toàn
bộ các trường này đã được đọc đúng trong lần chấm điểm. Nhưng khi nộp vào PO
đã seed, MST của hóa đơn (`0301234567-001` sau chuẩn hóa từ MST 13 số) không
khớp MST chủ PO (`0309876543-001`), nên hóa đơn vào `NEEDS_FINANCE_REVIEW` với
match status `MISMATCH`. Bài học: **tính đúng tiền và đủ điều kiện chi tiền là
hai kiểm tra khác nhau**, và hệ thống tách chúng ra thay vì gộp thành một điểm.

Một ví dụ khác về phục hồi: API bị dừng trong khi hai mail (trùng cả tiêu đề
lẫn tên file, khác số hóa đơn 101/102) được gửi đến. Cả hai tạo execution lỗi
trên n8n. Sau khi API trở lại, retry từ chính execution lỗi — dùng lại binary
đã giữ — tạo đúng hai invoice riêng; gửi lại cùng một mail lần nữa không tạo
thêm bản ghi nào vì SHA-256 đã tồn tại. Điểm cần nhớ: đánh dấu lại thư là
chưa đọc **không** kích hoạt xử lý lại (trigger theo dõi UID cuối đã xử lý);
đường phục hồi đúng là retry execution.

## 4. Bản đồ code

| Thư mục/file | Trách nhiệm | Khi ôn thì đọc gì trước |
|---|---|---|
| `src/finance_ai_lab/main.py` | Factory `create_app`, mount router, `/health`, `/ready` | `/ready` kiểm DB thật; `/health` chỉ nói tiến trình còn sống |
| `src/finance_ai_lab/core/` | `config` (secret fail-closed), `db` (pool + timeout), `money` (Decimal), `security` (key-bound identity), `exceptions`, `middleware` (request id) | `config.py`, `money.py`, `security.py` |
| `modules/finance_ap/` | Sổ AP: `schemas` (DTO + chuẩn hóa MST/số hóa đơn), `service` (3-way match), `repository` (khóa PO, giao dịch duyệt nguyên tử) | `service.py` kiểm đối chiếu, `repository.py` kiểm các transaction |
| `modules/ai_extraction/` | `providers` (local/gemini/openai/ocr), `einvoice_xml` (verify chữ ký), `service` (firewall + effective confidence), `eval_runner` | effective confidence và thang đo false-accept |
| `modules/erp_integration/` | Outbox: `repository` (claim/lease/fencing), `service` (dispatch), `worker` (daemon), `client` (mô phỏng/HTTP) | claim có khóa dòng và fencing theo `attempts` |
| `apps/portal-bff/` | NestJS: login, phiên Redis, CSRF, proxy gắn danh tính | `src/proxy/upstream-headers.ts`, `src/session/` |
| `apps/hitl-react/` | Giao diện React cho Maker/Checker/Admin | Routes và tầng gọi API qua BFF |
| `workflows/n8n/` | 3 workflow xuất dạng JSON + runbook tiếng Việt | Intake trước, email sau, error handler cuối |
| `tests/e2e/mail_recovery/` | Harness E2E cô lập + drill restore | `run_mail_recovery.py`, `restore_drill.py` |
| `deploy/k8s/` + `scripts/kind-up.ps1` | Manifest kind và thứ tự rollout | Migration Job được chờ trước khi áp dụng workload |

Quy tắc 4 lớp `router -> schemas -> service -> repository`: HTTP mỏng ở router,
DTO nghiêm ở schemas, luật nghiệp vụ thuần ở service (không import FastAPI),
truy cập DB ở repository. Ranh giới này được khóa tự động bằng test AST
`tests/unit/test_architecture_boundaries.py`.

## 5. Dữ liệu và migrations

Sáu bảng nghiệp vụ nằm quanh một trục: `purchase_orders` → `goods_receipts` →
`invoices` (kèm `line_items` trong JSONB) → `approval_logs` (chỉ thêm, không sửa)
→ `erp_outbox`. Bảng `ai_extractions` riêng cho tầng trích xuất, nối sang
invoice khi đã nộp thành công.

| Migration | Nội dung chính |
|---|---|
| `001` | Năm bảng lõi, ràng buộc SoD (`created_by != approved_by`), unique idempotency |
| `002` | Seed PO/GRN mẫu |
| `003–004` | Bảng AI extractions; chống trùng theo SHA-256 bằng partial index (chỉ trạng thái đã trích/nộp) |
| `005` | Cột đối soát ERP hai phía (`external_erp_ref`, `erp_document_no`) |
| `006` | Index cho claim outbox gồm cả `PROCESSING` hết lease + index theo ngày/trạng thái |
| `007` | Định danh hóa đơn VN: mẫu số + ký hiệu + số, unique theo MST |
| `008` | Trigger bất biến cho `approval_logs` |
| `009` | Chuẩn hóa số hóa đơn bỏ số 0 đầu (`00000123` → `123`) để XML và bản in không thành hai hóa đơn |
| `010` | Thêm action audit cho lần gửi lại ERP thủ công |
| `011` | Cost chưa biết được lưu `NULL` thay vì $0 giả |

Runner (`scripts/migrate.py`) chạy mỗi file một transaction, ghi vào
`schema_migrations`, và nay cầm advisory lock toàn bộ lần chạy để hai runner
không tranh nhau sửa schema.

## 6. Bảo mật và phân quyền

Hai biên tin cậy được tách bạch:

- **Client → API:** hai key `N8N_API_KEY` và `PORTAL_API_KEY` (≥32 ký tự, khác
  nhau, so sánh hằng số thời gian). Key nào luôn gắn danh tính nấy: key n8n
  không bao giờ tự thành Checker/Admin; portal qua BFF lấy danh tính từ phiên.
  Gọi API trực tiếp bằng portal key vẫn là đường dev/test nhưng là đường tin
  cậy thấp hơn — quyền lực thật nằm sau BFF.
- **AI/OCR → Domain:** mọi JSON lạ đều qua schema `extra="forbid"`, kiểm toán
  học và effective confidence. File upload bị kiểm magic bytes và kích thước;
  header `X-Request-ID`/`X-Actor-Id` được làm sạch bằng regex, sai định dạng bị
  thay mới hoặc trả 400/401 nhất quán qua envelope lỗi chung.

## 7. AI/OCR và câu chuyện chi phí

Ba phát hiện đã trả tiền bằng thời gian chạy thật, đáng nhớ khi phỏng vấn:

1. **Prompt phải ghi rõ đơn vị.** “10%” trên chứng từ khiến model trả
   `vat_rate = 10` thay vì `0.10`; schema chặn ở 0,30 và toàn bộ ca có thuế bị
   từ chối an toàn. Sửa prompt + đưa fingerprint của nội dung prompt vào khóa
   cache của eval runner để sửa prompt tự vô hiệu cache cũ.
2. **Chi phí không biết không được báo là $0.** Model ngoài bảng giá cho cost
   `NULL`, metrics đếm riêng `unknown_cost_count`. Trong lần chạy eval 35 lượt
   gọi gateway, 24 lượt vào diện này — tiền mặt $0 (gateway nội bộ) nhưng vẫn
   đốt quota upstream.
3. **Eval mặc định không được đụng provider trả phí.** CLI eval mặc định
   `local`; muốn gọi remote phải chọn đích danh và đặt trần `--max-calls`
   dương hữu hạn, kiểm tra này chạy trước khi tạo provider.

Kết quả eval trên dữ liệu **giả lập** (6 hóa đơn gốc × các mức nhiễu): XML đạt
5/6 (ca chiết khấu cố ý vào hàng chờ nhập tay theo chính sách unresolved),
biến thể XML lỗi 5/5 bị chặn, text-layer và OCR sạch 6/6, OCR nhiễu/xấu 5/6 —
và **không có false-accept nào ở mọi nhánh**. Đây là bằng chứng hệ thống không
cho lọt hóa đơn sai, không phải tuyên bố độ chính xác trên chứng từ thật.

## 8. Hạ tầng và vận hành

- **Compose** là đường phát triển hằng ngày: postgres + redis mặc định,
  `--profile full` thêm migrate/api/worker/portal, `--profile mail` thêm
  GreenMail. Lưu ý Compose dùng image tag riêng cho service `api` — chạy
  `up` không `--build` sẽ giữ image cũ (đây là nguyên nhân readiness lệch pha
  đã gặp).
- **kind/Kustomize** là môi trường kiểm chứng triển khai: thứ tự đúng là
  DB sẵn sàng → migration Job thành công → mới rollout ứng dụng. Script
  `kind-up.ps1` tự build/load image, cài secret từ `.env` local không in giá
  trị, và xóa Job migrate cũ trước mỗi lần chạy (template Job là bất biến).
- **Probe:** liveness = tiến trình còn sống (`/health`, portal `/health`,
  worker kiểm PID), readiness = DB trả lời được (`/ready` của API, `pg_isready`,
  `redis-cli ping`).
- **Khôi phục:** drill đã chứng minh dump/restore trên cùng máy khớp từng
  trường đối soát. Giới hạn còn nguyên: chưa khôi phục khi mất máy, và trạng
  thái bên ERP không nằm trong bản dump — sau restore phải đối chiếu ERP theo
  idempotency key trước khi cho worker gửi lại.

## 9. Lộ trình ôn tập theo project

Học theo thứ tự các bài trong `docs/study/` (mỗi bài có bản đồ code, bài phá
thử và câu hỏi tự kiểm). Gắn mỗi buổi với một lệnh kiểm chứng an toàn:

| Buổi | Học gì | Tự kiểm chứng được bằng |
|---|---|---|
| 1 | `core` + database: vì sao tiền không dùng float, key quyết định danh tính, các ràng buộc DB là lớp chặn thứ hai | `pytest tests/unit -q` không cần DB |
| 2 | Migrations 001–011 + advisory lock | Đọc `scripts/migrate.py`, chạy `tests/integration/test_migrate_runner.py` |
| 3 | `finance_ap`: đối chiếu lũy kế, khóa PO, SoD, optimistic lock | Chạy test concurrency; thử tự duyệt bằng tài khoản test phải bị chặn |
| 4 | `ai_extraction`: effective confidence, vì sao không tin điểm LLM tự chấm, bài học vat_rate | Chạy eval nhánh XML (`scripts/run_ocr_eval.py --branches xml`) — $0, offline |
| 5 | `erp_integration`: outbox, lease/fencing, trường hợp “không biết ERP đã ghi chưa” | Đọc reconciliation và làm đúng kịch bản FAILED → đối chiếu → retry |
| 6 | Portal BFF + n8n + email | Đăng nhập portal, gửi một mail thử vào GreenMail local, xem execution đi qua 4 nhánh của intake |
| 7 | Hạ tầng: Compose vs kind, restore drill | `kubectl get pods -n finance-ai-lab`; đọc lại báo cáo hai drill trong `tests/e2e/mail_recovery/runs/` |

Học xong một buổi khi tự làm được ba việc: vẽ lại luồng không cần nhìn tài
liệu, chỉ ra chốt chặn và test bảo vệ nó, giải thích một đánh đổi thiết kế.

### Câu hỏi tự kiểm (trả lời trước khi xem đáp án ở `docs/study/`)

1. Vì sao hóa đơn `AUTO_VALIDATED` vẫn không được tự duyệt?
2. Effective confidence khác điểm LLM tự chấm ở điểm nào? Kể một lần đo được sự khác biệt.
3. Outbox giải quyết vấn đề gì mà “gọi ERP trực tiếp trong transaction duyệt” không giải quyết được?
4. Worker bị kill sau khi ERP đã ghi chứng từ nhưng trước khi DB kịp ghi `SENT` — điều gì ngăn hạch toán hai lần?
5. `/health` 200 còn `/ready` 503 nghĩa là gì trong vận hành?
6. Hai runner migration chạy đồng thời có thể hỏng ở đâu, và khóa nào ngăn điều đó?
7. Mail đã bị đánh dấu đã đọc khi API đang dừng — phục hồi bằng cách nào, và cách nào *không* hoạt động?
8. `false_accept_count = 0` trên dữ liệu giả lập chứng minh được điều gì, và không chứng minh được điều gì?
9. Redis mất thì mất dữ liệu gì? PostgreSQL mất thì mất dữ liệu gì?
10. Khi nào nên chạy Compose, khi nào nên chạy kind trong project này?

## 10. Giới hạn và việc còn mở

- T-208: ảnh chụp điện thoại từ bản in giả lập chưa thực hiện (việc tay).
- ERP thật chưa được nghiệm thu: mặc định là client mô phỏng; đối chiếu ERP
  theo idempotency key là việc bắt buộc trước khi dispatch lại sau restore.
- Nhận dạng portal cho production (OIDC, giới hạn đăng nhập, chỉ mở cổng BFF)
  mới ở mức thiết kế ADR; file user lab vẫn là danh tính cho môi trường này.
- Lookup nghi trùng chưa serialize giữa các invoice khác PO — đã ghi nhận
  trong code, chấp nhận có chủ ý ở quy mô lab.
- Hóa đơn nhiều mức thuế suất và cấu trúc XML chuẩn mới nhất cần dữ liệu thật
  để chốt (mục R1–R3 trong PRD-002); tạm thời rơi về nhập tay.
- Compose có thể chạy image cũ hơn kind nếu quên `--build` — luôn đối chiếu
  route `/ready` khi nghi ngờ lệch phiên bản.
