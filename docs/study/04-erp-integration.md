# 04 · `erp_integration`: Outbox, worker và đối soát với ERP

Module nằm ở `src/finance_ai_lab/modules/erp_integration/`, cùng hai migration `005_erp_outbox_reconciliation.sql` và `006_performance_indexes.sql`. Bảng `erp_outbox` được tạo từ `001_init_finance.sql:124`. Nội dung bám code ở commit `17b190b`.

## 1. Module này giải quyết bài toán gì

Một hóa đơn nhà cung cấp 120.000.000 VND vừa được kế toán trưởng bấm duyệt. Từ lúc này nó phải được hạch toán sang ERP (SAP) đúng **một lần**. Hạch toán thiếu thì nhà cung cấp không được trả tiền. Hạch toán hai lần thì công ty trả tiền hai lần.

Cách viết ngây thơ là gọi SAP ngay trong lúc duyệt:

```text
BEGIN
  UPDATE invoices SET status = 'APPROVED' ...
  POST https://sap/.../invoices      -- 2 giây, có khi 15 giây
COMMIT
```

Đây là bài toán **dual-write** (ghi đôi): một hành động nghiệp vụ phải ghi vào hai hệ thống (Postgres và SAP), mà không có transaction chung nào bao được cả hai. Hai kịch bản hỏng cụ thể:

- **SAP ghi xong, DB rollback.** SAP đã tạo chứng từ công nợ, sau đó `COMMIT` lỗi (hết `lock_timeout`, mất kết nối). Trong DB, hóa đơn vẫn chưa duyệt. Kế toán duyệt lại, SAP nhận thêm một chứng từ nữa, và nhà cung cấp được trả tiền hai lần. `ROLLBACK` của Postgres không thu hồi được một HTTP request đã gửi đi.
- **DB commit xong, SAP chưa nhận.** Nếu đổi thứ tự thành commit trước rồi mới gọi SAP, process có thể chết đúng ở khoảng giữa. DB ghi `APPROVED` nhưng SAP không biết gì, và không có ai phát hiện ra.

Ngoài ra, giữ khóa dòng trong suốt một lời gọi HTTP 15 giây sẽ chặn mọi thao tác khác trên hóa đơn đó và chiếm một connection của pool trong 15 giây.

**Transactional outbox** giải quyết việc này bằng cách tách thành hai bước. Bước một, ngay trong transaction duyệt, ghi thêm một dòng "việc cần gửi" vào bảng `erp_outbox` (`finance_ap/repository.py:707`). Hai lệnh ghi này cùng commit hoặc cùng rollback, nên không bao giờ xảy ra chuyện "duyệt rồi mà quên gửi". Bước hai, một worker riêng đọc bảng này và gửi sang ERP, có retry, có khóa và có đối soát.

Ví von: outbox giống khay "thư đi" ở văn phòng. Kế toán ký duyệt xong thì bỏ phong bì vào khay ngay trong cùng một động tác. Người đưa thư đi lấy thư theo giờ, gửi đi và ghi sổ ký nhận. Nếu người đưa thư ốm thì thư vẫn nằm trong khay, không mất.

## 2. Luồng chạy

### 2.1. Một vòng dispatch

```mermaid
sequenceDiagram
  autonumber
  participant AP as finance_ap (duyệt)
  participant DB as PostgreSQL
  participant W as Worker hoặc POST /outbox/dispatch
  participant ERP as ERP / SAP
  AP->>DB: Tx duyệt: invoices = APPROVED + approval_logs + INSERT erp_outbox (PENDING)
  W->>DB: Tx 1: đổi PROCESSING hết lease ở lần cuối thành FAILED, rồi claim bằng FOR UPDATE SKIP LOCKED (PROCESSING, attempts+1, lease 300s)
  DB-->>W: các dòng đã claim (COMMIT, nhả khóa)
  W->>ERP: POST invoice + header Idempotency-Key (ngoài mọi transaction)
  alt ERP trả external_erp_ref
    W->>DB: Tx 2: erp_outbox = SENT (fencing attempts) + invoices = POSTED_TO_ERP + approval_logs
  else ERP lỗi, timeout hoặc exception
    W->>DB: Tx 2: erp_outbox = FAILED + next_retry_at = NOW() + backoff (fencing attempts)
  end
  Note over W,DB: Tx 2 báo OUTBOX_LEASE_LOST thì bỏ qua dòng đó, chỉ ghi log warning
```

Đọc sơ đồ theo thứ tự code thực sự chạy:

1. Khi hóa đơn được duyệt, `approve_invoice_atomic` (`finance_ap/repository.py:642`) chèn dòng outbox với `idempotency_key = erp-post-invoice-{invoice_id}` và `ON CONFLICT (idempotency_key) DO NOTHING` (`finance_ap/repository.py:705-718`). Mỗi hóa đơn chỉ có một khóa cố định, nên ERP nhận cùng một khóa cho mọi lần gửi lại.
2. Worker hoặc ADMIN gọi `ErpIntegrationService.dispatch_pending_batch` (`service.py:56`). Bước đầu tiên là `claim_pending_batch` (`repository.py:114`). Hàm này chạy hai câu SQL trong **một** transaction ngắn (`repository.py:156-160`): câu thứ nhất dọn các dòng kẹt ở lần thử cuối, câu thứ hai claim. Khi hàm trả về thì transaction đã commit và khóa dòng đã được nhả.
3. Với từng dòng đã claim, service gọi `self._erp_client.post_invoice(...)` (`service.py:79`) khi **không** có transaction nào đang mở. Mọi exception lạ đều được đổi thành `ErpPostResult(success=False)` (`service.py:83-87`), nên một dòng lỗi không làm hỏng cả batch.
4. Nếu ERP thành công và có `external_ref`, service gọi `mark_sent_and_post_invoice` (`repository.py:165`). Trong một transaction, hàm này đổi outbox sang `SENT`, hóa đơn sang `POSTED_TO_ERP` (chỉ khi hóa đơn còn ở `APPROVED`, `repository.py:224-236`) và ghi `approval_logs` (`repository.py:252`).
5. Nếu ERP thất bại, service gọi `mark_failed_with_backoff` (`repository.py:274`). Hàm này đổi status sang `FAILED`, cắt `last_error` còn tối đa 500 ký tự và hẹn `next_retry_at`.
6. Cả hai hàm ở bước 4 và 5 đều có fencing. Khi worker đã mất quyền sở hữu dòng, hàm ném `ConflictError("OUTBOX_LEASE_LOST")`, service ghi warning rồi `continue` (`service.py:100-109`, `131-140`).

### 2.2. Vòng đời trạng thái của `erp_outbox`

```mermaid
stateDiagram-v2
  [*] --> PENDING: duyệt hóa đơn, cùng transaction với APPROVED
  PENDING --> PROCESSING: claim, attempts + 1, lease 300s
  FAILED --> PROCESSING: claim khi hết backoff và còn lượt
  PROCESSING --> PROCESSING: lease hết hạn, còn lượt, worker khác claim lại
  PROCESSING --> SENT: ERP trả external_erp_ref, đúng attempts
  PROCESSING --> FAILED: ERP lỗi hoặc timeout, hẹn backoff
  PROCESSING --> FAILED: lease hết hạn ở lần thử cuối, ERP outcome unknown
  FAILED --> PENDING: ADMIN retry, attempts về 0
  SENT --> [*]
  note right of FAILED
    attempts nhỏ hơn max: chờ backoff rồi tự claim lại
    attempts bằng max: đứng yên, chờ ADMIN
  end note
```

Cách đọc: chỉ có `SENT` là trạng thái kết thúc. `FAILED` mang hai nghĩa khác nhau tùy `attempts`. Nếu `attempts < ERP_OUTBOX_MAX_ATTEMPTS`, dòng đang chờ tự thử lại. Nếu đã hết lượt, dòng nằm yên cho tới khi ADMIN bấm retry. Cột `status` không phân biệt hai nghĩa này, phải nhìn thêm `attempts`. Cạnh `PROCESSING --> PROCESSING` là trường hợp worker chết giữa chừng (lỗi H6). Cạnh `PROCESSING --> FAILED` có chữ "outcome unknown" là trường hợp worker chết ở lần thử cuối (lỗi H8).

## 3. Bản đồ code

| Thứ tự đọc | File · hàm | Vai trò |
|---|---|---|
| 1 | `finance_ap/repository.py:705-718` | Nơi sinh dòng outbox, cùng transaction với việc duyệt |
| 2 | `erp_integration/service.py · dispatch_pending_batch` (`:56`) | Điều phối 3 bước: claim, gọi ERP, chốt kết quả. Đọc docstring `:35-44` trước |
| 3 | `erp_integration/repository.py · claim_pending_batch` (`:114-163`) | `SKIP LOCKED`, lease, dọn dòng kẹt ở lần thử cuối |
| 4 | `repository.py · mark_sent_and_post_invoice` (`:165`), `mark_failed_with_backoff` (`:274`) | Chốt kết quả có fencing `attempts` |
| 5 | `service.py · compute_backoff_seconds` (`:25-32`) | Exponential backoff có trần |
| 6 | `client.py · HttpErpClient` (`:64`), `SimulatedErpClient` (`:26`) | Gửi `Idempotency-Key`, đổi timeout/HTTP lỗi thành kết quả thất bại |
| 7 | `repository.py · reset_for_manual_retry` (`:330`), `get_reconciliation_summary` (`:401`) | Retry tay và đối soát |
| 8 | `router.py` | 4 endpoint, phân quyền, đọc `erp_outbox_max_attempts` (`:27-36`) |
| 9 | `worker.py` | CLI `--once` / `--interval`, `resolve_max_attempts`, dừng êm khi nhận SIGTERM |
| 10 | `migrations/005`, `006`; `docker-compose.yml:58-81` | Cột `external_erp_ref`, `erp_document_no`; partial index; service `erp-worker` |

Bốn endpoint trong `router.py`:

| Endpoint | Quyền | Hàm |
|---|---|---|
| `GET /api/v1/erp-integration/outbox?status=&limit=&offset=` | CHECKER, ADMIN | `list_outbox` (`:55`) |
| `POST /api/v1/erp-integration/outbox/dispatch` body `{"limit": 1..100}` | ADMIN | `dispatch_outbox_batch` (`:72`) |
| `POST /api/v1/erp-integration/outbox/{id}/retry` | ADMIN | `retry_failed_outbox_item` (`:89`) |
| `GET /api/v1/erp-integration/reconciliation` | CHECKER, ADMIN | `get_reconciliation_report` (`:99`) |

## 4. Các khái niệm cốt lõi

### 4.1. Claim bằng `FOR UPDATE SKIP LOCKED` và lease 300 giây

```sql
WITH claimed AS (
    SELECT id FROM erp_outbox
    WHERE status IN ('PENDING', 'FAILED', 'PROCESSING')
      AND attempts < %s
      AND next_retry_at <= NOW()
    ORDER BY next_retry_at ASC, id ASC
    FOR UPDATE SKIP LOCKED
    LIMIT %s
)
UPDATE erp_outbox AS eo
SET status = 'PROCESSING',
    attempts = eo.attempts + 1,
    next_retry_at = NOW() + (%s * INTERVAL '1 second')
FROM claimed WHERE eo.id = claimed.id
RETURNING eo.*
```
(`repository.py:137-155`)

- `FOR UPDATE` khóa các dòng được chọn. `SKIP LOCKED` nghĩa là dòng nào đang bị transaction khác khóa thì bỏ qua và lấy dòng kế tiếp, thay vì đứng chờ. Khi hai worker cùng claim, mỗi worker lấy một tập dòng khác nhau, không ai phải chờ ai và không dòng nào bị gửi đôi do claim trùng. Vì vậy chạy song song nhiều worker, hoặc worker cùng lúc với endpoint dispatch, vẫn an toàn.
- `next_retry_at` được dùng cho hai việc. Với `PENDING` và `FAILED`, cột này là "thời điểm sớm nhất được thử lại" (backoff). Với `PROCESSING`, cột này là **hạn lease** (`lease_seconds=300`, `repository.py:118`). Lease là quyền sở hữu có thời hạn, giống phiếu mượn sách có hạn trả: worker giữ dòng trong 300 giây, quá hạn thì người khác được lấy. Đây là cơ chế visibility timeout, giống SQS.
- Vì `PROCESSING` cũng nằm trong điều kiện `WHERE`, một dòng `PROCESSING` đã quá hạn lease sẽ được claim lại. Đó là cách sửa H6.
- `attempts` tăng ngay lúc claim, chứ không phải lúc gửi xong. Khi worker chết, lần thử đó vẫn bị tính.
- Migration `006` dựng lại partial index `idx_erp_outbox_pending ON (next_retry_at, id) WHERE status IN ('PENDING','FAILED','PROCESSING')` (`006_performance_indexes.sql:19-23`). Index này khớp với `WHERE` và `ORDER BY` của câu claim. Bản ở `001` (`001_init_finance.sql:142-144`) thiếu `PROCESSING`. Các dòng `SENT` không nằm trong index, nên index vẫn nhỏ dù bảng lớn dần.

### 4.2. Fencing bằng `expected_attempts`

Lease có một lỗ hổng tự nhiên. Worker A claim dòng (attempts = 1) rồi bị treo, ví dụ GC dừng lâu hoặc mạng chậm. Sau 300 giây, worker B claim lại dòng đó (attempts = 2) và gửi ERP. Lát sau A "tỉnh dậy" và muốn ghi kết quả của mình. Nếu không có chốt chặn, A sẽ ghi đè lên kết quả của B.

Fencing token là con số tăng dần, đi kèm mỗi lần cấp quyền sở hữu. Chỉ người cầm số mới nhất mới được ghi. Ở đây con số đó chính là `attempts`:

```sql
UPDATE erp_outbox SET status = 'SENT', ...
WHERE id = %s AND status = 'PROCESSING' AND attempts = %s
```
(`repository.py:180-188`, cùng mẫu ở `mark_failed_with_backoff` `:285-297`)

Hai điều kiện trong `WHERE` chặn hai tình huống khác nhau:

| Tình huống khi A quay lại | Điều kiện chặn A |
|---|---|
| B đã chốt `SENT` (hoặc `FAILED`) | `status = 'PROCESSING'` |
| B vẫn đang gửi, dòng vẫn `PROCESSING` nhưng `attempts = 2` | `attempts = %s` (A cầm số 1) |

Ở dòng thứ hai của bảng, cả A lẫn B đều nhìn thấy cùng một `status = 'PROCESSING'`, nên cột status không cho biết ai là chủ hiện tại. Chỉ con số `attempts` (A cầm 1, DB đã là 2) phân biệt được hai worker. Mỗi tình huống có một test integration riêng: `test_postgres_outbox_fencing_blocks_stale_worker_overwrite` (B đã chốt `SENT`) và `test_fencing_blocks_stale_worker_while_new_owner_is_still_processing` (B chưa xong), cùng ở `tests/integration/test_erp_integration_api.py`.

Khi `UPDATE` không trúng dòng nào, repository đọc lại để phân biệt "không tồn tại" (`NotFoundError`) với "mất lease" (`ConflictError OUTBOX_LEASE_LOST`, `repository.py:206-222`). Service coi `LEASE_LOST` là chuyện bình thường: ghi warning rồi bỏ qua dòng đó, không tính vào `sent` hay `failed`.

### 4.3. Exponential backoff

```python
delay = base_seconds * (2 ** max(0, attempts - 1))   # base 30s, trần 3600s
```
(`service.py:25-32`)

Hàm nhận `row.attempts`, là giá trị **đã tăng** lúc claim. Vì vậy lần thất bại đầu tiên (attempts = 1) chờ 30 giây, rồi 60, 120, 240 giây. Với `max_attempts = 5`, lần thất bại thứ 5 vẫn được hẹn 480 giây, nhưng dòng sẽ không bao giờ được claim nữa vì `attempts < 5` đã sai. Nếu ERP sập liên tục, tổng thời gian chờ giữa 5 lần gửi là 30 + 60 + 120 + 240 = 450 giây. Backoff tăng dần để không dội request vào một ERP đang quá tải.

### 4.4. At-least-once và `Idempotency-Key`

Hệ thống này đảm bảo **at-least-once**, nghĩa là mỗi dòng được gửi ít nhất một lần, và có thể nhiều hơn một lần. Hai cách một dòng bị gửi lặp:

- ERP đã ghi xong nhưng worker chết trước Tx 2, rồi lease hết hạn và worker khác gửi lại.
- Worker A chậm quá 300 giây, B claim lại và gửi, trong khi request của A cũng đã đến ERP.

Exactly-once qua hai hệ thống khác nhau là bất khả thi nếu không có hợp tác từ phía nhận. Lời giải là gửi kèm khóa ổn định để bên nhận tự khử trùng lặp:

```python
headers = {"Content-Type": "application/json", "Idempotency-Key": idempotency_key}
```
(`client.py:112-115`)

Khóa là `erp-post-invoice-{invoice_id}`, cố định qua mọi lần thử. Phía ERP (hoặc lớp middleware trước SAP) phải trả lại **cùng một** số chứng từ khi gặp lại khóa cũ. `SimulatedErpClient` mô phỏng điều này bằng số chứng từ tất định `SAP-AP-{invoice_id:06d}` (`client.py:58-61`). Đây là **giả định về ERP thật**: trước khi lên production phải xác nhận ERP thật hỗ trợ cơ chế này.

### 4.5. Timeout nghĩa là "không biết", không phải "thất bại"

`HttpErpClient` đổi `httpx.TimeoutException` thành `ErpPostResult(success=False, error="ERP request timed out...")` (`client.py:123-127`). Về mặt code, timeout được xử lý như lỗi. Về mặt nghiệp vụ, timeout chỉ có nghĩa là **không nhận được câu trả lời**. ERP có thể đã ghi chứng từ, chỉ có response bị mất. Vì vậy gửi lại chỉ an toàn khi ERP tôn trọng `Idempotency-Key`. Đó cũng là lý do một dòng kẹt ở lần thử cuối không được tự gửi lại mà phải chuyển cho người kiểm (mục 4.6).

Cấu hình timeout (`client.py:81-90`): connect 5s, read 15s, write 10s, pool 5s. Client dùng một `httpx.Client` keep-alive dùng chung cho mọi lần gửi, nên không phải bắt tay TLS lại mỗi request.

### 4.6. Quy tắc lần thử cuối (lỗi H8)

```sql
UPDATE erp_outbox
SET status = 'FAILED', last_error = %s   -- "... ERP outcome unknown: check the ERP ..."
WHERE status = 'PROCESSING' AND attempts >= %s AND next_retry_at <= NOW()
```
(`repository.py:129-136`, thông điệp ở `:10-13`)

Câu này chạy trước câu claim, trong cùng transaction. Nó xử lý dòng `PROCESSING` đã hết lượt **và** đã hết lease, tức là worker của lần thử cuối đã chết. Có hai cách làm khác mà code chọn không dùng:

- Để nguyên `PROCESSING`. Dòng sẽ kẹt mãi: không ai claim (hết lượt), retry tay cũng không được (retry chỉ nhận `FAILED`).
- Tự gửi thêm một lần. Như vậy là vượt giới hạn số lần thử và gửi mù trong khi ERP có thể đã ghi.

Code chọn chuyển dòng sang `FAILED` kèm lời nhắn "outcome unknown", không tăng `attempts`, không hẹn backoff. Dòng `FAILED` làm `in_sync = false`, nên người vận hành nhìn thấy và kiểm ERP theo `idempotency_key` trước khi bấm retry.

### 4.7. Retry tay của ADMIN

`reset_for_manual_retry` (`repository.py:330-368`) khóa dòng bằng `FOR UPDATE`, chỉ chấp nhận `FAILED` (còn lại trả 409 `OUTBOX_NOT_RETRYABLE`), rồi đặt `status = PENDING, attempts = 0, last_error = NULL, next_retry_at = NOW()`. Dòng được trả đủ lượt thử mới và sẽ được claim ở vòng dispatch kế tiếp. Endpoint dùng `AdminActorDep` (`router.py:45-48`), nên CHECKER chỉ xem được, không retry được.

### 4.8. Một nguồn cho `ERP_OUTBOX_MAX_ATTEMPTS`

Quy tắc lần thử cuối phụ thuộc vào `max_attempts`. Giả sử API dùng 5 còn worker dùng 2. Khi đó worker sẽ đánh `FAILED` "outcome unknown" một dòng mà API vẫn coi là còn lượt, hoặc ngược lại API sẽ gửi lại một dòng mà worker đã coi là lần cuối. Vì vậy cả hai bên phải đọc cùng một giá trị:

- Kiểu chung `ErpOutboxMaxAttempts = Annotated[int, Field(ge=1, le=50)]` (`core/config.py:9`), giá trị mặc định 5 (`config.py:41`), có tài liệu ở `.env.example:10-12`.
- API: `get_erp_service` truyền `settings.erp_outbox_max_attempts` vào service (`router.py:27-36`).
- Worker: `resolve_max_attempts` (`worker.py:78-94`) lấy theo thứ tự **cờ `--max-attempts` > biến môi trường > file `.env` > giá trị mặc định của `Settings`**. Giá trị sai (0, 51, `abc`) làm worker thoát với lỗi, không âm thầm quay về mặc định. Worker không dựng cả `Settings` vì `Settings` bắt buộc có API key mà worker không cần (`config.py:8`).

Lớp `.env` của worker là file `.env` ở **gốc repo**, cùng file mà API đọc khi chạy từ gốc repo. Đường dẫn do `_project_env_path()` (`worker.py:59-61`) tính: từ `worker.py` đi lên 5 cấp (`parents[4]`) là thư mục gốc. Trước commit `13fe8bf` hàm này dùng `parents[3]` và trỏ nhầm vào `src/.env` (lỗi H13, mục 6).

### 4.9. Đối soát: `in_sync` và ba loại orphan

`get_reconciliation_summary` (`repository.py:401-471`) đếm hóa đơn `APPROVED` và `POSTED_TO_ERP`, đếm outbox theo 4 trạng thái, rồi liệt kê `orphaned_approved_invoice_ids`. Orphan là hóa đơn còn `APPROVED` mà rơi vào một trong ba trường hợp:

| Loại orphan | Điều kiện SQL | Ý nghĩa |
|---|---|---|
| Không có dòng outbox | `NOT EXISTS (... eo.aggregate_id = i.id)` | Đã duyệt mà không có việc gửi. Bình thường không xảy ra vì cùng transaction; xuất hiện khi dữ liệu bị sửa tay hoặc nhập từ nguồn khác |
| Outbox `SENT` mà hóa đơn chưa `POSTED_TO_ERP` | `EXISTS (... eo.status = 'SENT')` | ERP đã nhận nhưng sổ AP chưa cập nhật, hai bên lệch nhau |
| `PROCESSING` hết lease | `EXISTS (... status = 'PROCESSING' AND next_retry_at <= NOW())` | Không còn worker nào sở hữu dòng (H8). Hay gặp nhất khi worker đã chết và chưa ai chạy dispatch |

`in_sync = outbox_failed == 0 and không có orphan` (`service.py:183`, tính lại từ summary). Hai điểm cần nhớ:

- `PENDING` và `PROCESSING` còn hạn lease **không** làm mất `in_sync`: đó là việc đang chạy bình thường.
- Mọi dòng `FAILED` đều làm `in_sync = false`, kể cả dòng mới lỗi lần đầu và 30 giây nữa sẽ tự thử lại. `in_sync = false` vì vậy là tín hiệu "cần nhìn", chưa chắc là "đang hỏng".

### 4.10. Worker CLI và Docker

```powershell
.\.venv\Scripts\python.exe -m finance_ai_lab.modules.erp_integration.worker --once
.\.venv\Scripts\python.exe -m finance_ai_lab.modules.erp_integration.worker --interval 10 --batch-size 20
```

- `--once` chạy một vòng rồi thoát. Nếu vòng đó ném exception thì exit code là 1 (`worker.py:183-191`), hợp với cron hoặc CI. `--interval` (mặc định 5s) chạy lặp và ngủ bằng `stop_event.wait`, nên SIGINT/SIGTERM đánh thức worker ngay (`worker.py:149-157`, `193`). Batch đang dở vẫn chạy cho xong mới thoát.
- `--erp-endpoint URL` dùng `HttpErpClient`. Không truyền thì dùng `SimulatedErpClient` (`worker.py:214-216`). Bản ghi `approval_logs` do worker tạo mang actor `svc-erp-worker` / `ADMIN` (`worker.py:35`).
- `docker-compose.yml:58-81`: service `erp-worker` thuộc profile `full`, chạy `--interval 10`, `restart: unless-stopped`. Healthcheck kiểm tra PID 1 còn sống (`os.kill(1, 0)`) vì worker không mở cổng HTTP. Service chỉ khởi động sau khi `postgres` healthy và `migrate` chạy xong. `DATABASE_URL` được ghi đè sang host `postgres` trong mạng compose.

## 5. Quyết định thiết kế và đánh đổi

| Quyết định | Vì sao | Phương án khác / khi nào đổi |
|---|---|---|
| Outbox trong Postgres thay vì gọi ERP trực tiếp | Không có dual-write, không giữ khóa trong lúc gọi mạng | Message broker (Kafka, RabbitMQ) cần thêm hạ tầng và vẫn cần outbox để ghi nguyên tử. CDC (Debezium đọc WAL) hợp khi lưu lượng lớn |
| Polling worker | Đơn giản, dễ vận hành, `SKIP LOCKED` cho phép chạy song song | `LISTEN/NOTIFY` giảm độ trễ. Đổi khi cần gửi trong vài trăm ms thay vì vài giây |
| Lease lưu trong `next_retry_at` | Một cột cho hai việc, khớp sẵn với partial index | Tách cột `locked_until` / `locked_by` cho dễ đọc, dễ debug |
| Fencing bằng `attempts` | `attempts` đã tăng đơn điệu mỗi lần claim, không cần cột mới | Dùng UUID `claim_token`. Đổi nếu sau này có thao tác làm `attempts` giảm ngoài retry tay |
| Lần cuối hết lease thì `FAILED` "outcome unknown" | Không gửi mù khi không biết ERP đã ghi chưa | Tự tra trạng thái ERP theo khóa (nếu ERP có API tra cứu) rồi tự chốt `SENT` |
| ERP call tuần tự trong một batch | Code dễ hiểu, dễ kiểm | Gọi song song có giới hạn. Nhưng tổng thời gian batch phải luôn nhỏ hơn lease 300s (xem mục 9) |
| `max_attempts` chung cho API và worker | Quy tắc lần cuối chỉ đúng khi hai bên cùng một ngưỡng | Đặt theo loại lỗi, ví dụ lỗi 4xx dừng ngay, 5xx mới retry |

## 6. Lỗi đã sửa trong module này

Trong `docs/lab-notes.html`, các lỗi có `where` trỏ vào `erp_integration` là **H6**, **H8** và **H13**. Commit `32261c7` (thống nhất `max_attempts`) không có id riêng trong lab-notes, nhưng được ghi ở đây vì nó vá tiếp H8.

### H6 (High) · Worker chết khi đang `PROCESSING` làm dòng kẹt vĩnh viễn

- **Trước khi sửa:** worker claim dòng sang `PROCESSING` rồi bị OOM hoặc kill giữa lúc gọi ERP. Câu claim chỉ lấy `PENDING`/`FAILED`, nên không worker nào lấy lại được dòng đó. Hóa đơn nằm ở `APPROVED` mãi và không bao giờ được hạch toán.
- **Nguyên nhân:** không có lease cho trạng thái `PROCESSING`.
- **Cách sửa:** đặt lease 300s vào `next_retry_at` ngay lúc claim, và cho câu claim nhận cả `PROCESSING` có `next_retry_at <= NOW()` (`repository.py:141-151`). Migration `006` thêm `PROCESSING` vào partial index.
- **Test:** `test_stale_processing_outbox_reclaimed_after_worker_crash` (`tests/integration/test_erp_integration_api.py:246`). Test ép dòng về `PROCESSING`, `attempts = 1`, lease hết hạn 10 giây trước; dispatch xong thì dòng thành `SENT` với `attempts = 2`.
- **Kể khi phỏng vấn:** *"A worker could be killed mid-call and leave an outbox row in PROCESSING forever, because the claim only picked PENDING and FAILED. I added a 5-minute lease stored in next_retry_at and let the claim reclaim expired PROCESSING rows, with the attempts column as a fencing token so the stale worker can't overwrite the new owner's result. An integration test forces an expired lease and checks the row ends up SENT on attempt 2."*

### H8 (High) · Kẹt `PROCESSING` ở lần thử cuối mà đối soát vẫn báo `in_sync`

- **Trước khi sửa:** worker chết ở lần thử thứ 5. Bản sửa H6 chỉ claim lại dòng còn lượt (`attempts < max`), nên dòng này kẹt ở `PROCESSING`. Retry tay không được vì retry chỉ nhận `FAILED`. Truy vấn orphan cũng bỏ qua dòng này, nên `/reconciliation` vẫn trả `in_sync = true`: hệ thống báo mọi thứ ổn trong khi hóa đơn không bao giờ sang ERP.
- **Nguyên nhân:** thu hồi lease chỉ áp dụng cho dòng còn lượt, và định nghĩa orphan không tính `PROCESSING` hết lease.
- **Cách sửa (commit `ba0601a`):** (1) trong cùng transaction claim, `PROCESSING` + `attempts >= max` + lease hết hạn được chuyển sang `FAILED` với lời nhắn "ERP outcome unknown" (`repository.py:129-136`, `157-159`); (2) truy vấn orphan có thêm nhánh `PROCESSING` hết lease (`repository.py:440-448`).
- **Test:** `test_stale_processing_on_final_attempt_becomes_failed_and_retryable` (`:286`) kiểm dòng thành `FAILED`, `attempts` giữ 5, `last_error` chứa "ERP outcome unknown", dòng không bị gửi lại tự động, rồi retry tay thì thành `SENT`. `test_reconciliation_flags_processing_row_with_expired_lease` (`:416`) kiểm hóa đơn có mặt trong danh sách orphan khi chưa có worker chạy, và biến mất sau khi dispatch claim lại.
- **Kể khi phỏng vấn:** *"After the lease fix, a worker dying on its last attempt still left the row stuck in PROCESSING, and reconciliation said in_sync. Resending automatically was wrong because a timeout means the ERP might already have booked it, so the claim now moves such rows to FAILED with an 'outcome unknown' note, and reconciliation flags expired PROCESSING rows. An admin checks the ERP by idempotency key before retrying."*

### Commit `32261c7` · API và worker dùng chung `ERP_OUTBOX_MAX_ATTEMPTS`

- **Trước khi sửa:** API dựng `ErpIntegrationService` không truyền `max_attempts`, nên luôn dùng 5 cứng. Worker chỉ có cờ `--max-attempts`. Hai bên có thể dùng hai ngưỡng khác nhau, và quy tắc "lần cuối" của H8 không còn đúng.
- **Cách sửa:** thêm `Settings.erp_outbox_max_attempts` (1..50, mặc định 5). Router truyền vào service; worker đọc theo thứ tự cờ > env > `.env` > mặc định, giá trị sai thì báo lỗi.
- **Test:** `test_dispatch_endpoint_honours_erp_outbox_max_attempts_setting` (integration, `:358`). Với `erp_outbox_max_attempts = 2`, một dòng `PROCESSING` hết lease ở `attempts = 2` phải thành `FAILED`; nếu API còn dùng 5 cứng thì dòng này sẽ bị gửi đi. Ngoài ra có 5 test unit trong `tests/unit/test_erp_worker.py`: mặc định, env, `.env`, cờ thắng env, và giá trị sai bị từ chối.

### H13 (Med) · Worker chạy local đọc nhầm `src/.env`

- **Trước khi sửa:** chỉ khai `DATABASE_URL` và `ERP_OUTBOX_MAX_ATTEMPTS=3` trong file `.env` ở gốc repo, rồi chạy `python -m finance_ai_lab.modules.erp_integration.worker --once` mà không đặt biến môi trường. API đọc được `.env` đó, còn worker thì không: worker báo "DATABASE_URL is not configured", hoặc nếu `DATABASE_URL` có trong env shell thì worker dùng `max_attempts = 5` trong khi API dùng 3. Đây chính là sự lệch mà commit `32261c7` muốn chặn. Docker không bị ảnh hưởng vì `env_file` của compose đưa giá trị vào biến môi trường.
- **Nguyên nhân:** `_project_env_path()` dùng `Path(__file__).resolve().parents[3]`. Với `worker.py` ở `src/finance_ai_lab/modules/erp_integration/`, `parents[0]` là `erp_integration`, `parents[1]` là `modules`, `parents[2]` là `finance_ai_lab`, `parents[3]` là `src`. Kết quả là `src/.env`, file không tồn tại. Unit test không thấy lỗi vì fixture thay `_read_env_file_value` bằng hàm giả (`tests/unit/test_erp_worker.py:13`), nên đường dẫn thật chưa từng được kiểm.
- **Cách sửa (commit `13fe8bf`):** đổi sang `parents[4]` (gốc repo), kèm comment liệt kê từng cấp thư mục (`worker.py:59-61`).
- **Test:** `test_project_env_path_points_to_repository_root_dotenv` (`tests/unit/test_erp_worker.py:51`) gọi **hàm thật** `worker._project_env_path()` và so với `Path(__file__).resolve().parents[2] / ".env"` của file test, tức gốc repo tính từ phía test. Test không mock đường dẫn, nên đổi lại `parents[3]` là test đỏ.
- **Kể khi phỏng vấn:** *"The outbox worker silently read src/.env instead of the repository-root .env, so locally it could run with a different max-attempts value than the API. The unit tests mocked the dotenv reader, so the wrong path was never exercised. I fixed the parent index and added a test that calls the real path helper instead of mocking it."*

## 7. Thực hành tự làm

Làm trên nhánh nháp: `git switch -c study/erp`. Sau mỗi bài, khôi phục bằng `git checkout -- <file>`. Lệnh chạy từ thư mục repo:

```powershell
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests\unit\test_erp_integration_service.py tests\unit\test_erp_worker.py -q
```

Trên code gốc, lệnh này cho 15 test pass (đã chạy ở commit `17b190b`).

**Bài 1 · Phá backoff.** Trong `service.py:31`, đổi `2 ** max(0, attempts - 1)` thành `2 ** attempts`, rồi chạy lệnh trên. Kết quả cần quan sát: `test_compute_backoff_seconds_exponential_and_capped` fail vì `compute_backoff_seconds(1)` ra 60 thay vì 30, và `test_dispatch_invokes_erp_client_outside_db_transaction` fail ở `recorded_backoffs`. Bài học: claim đã tăng `attempts` rồi, nên công thức phải trừ 1. Khôi phục: `git checkout -- src/finance_ai_lab/modules/erp_integration/service.py`.

**Bài 2 · Bỏ xử lý `OUTBOX_LEASE_LOST`.** Trong `service.py:124-140`, bỏ khối `try/except ConflictError` quanh `mark_failed_with_backoff` (chỉ giữ lời gọi). Chạy lại. Kết quả cần quan sát: `test_stale_worker_cannot_overwrite_sent_row_back_to_failed` fail với `ConflictError`. Một worker cũ mất lease sẽ làm hỏng cả batch thay vì lặng lẽ bỏ qua. Khôi phục như bài 1.

**Bài 3 · Đảo thứ tự ưu tiên của worker.** Trong `worker.py:83-84`, chuyển khối `if cli_max_attempts is not None: return ...` xuống sau phần đọc env. Kết quả cần quan sát: `test_worker_cli_flag_overrides_env_setting` fail (ra 7 thay vì 3). Khôi phục: `git checkout -- src/finance_ai_lab/modules/erp_integration/worker.py`. Biến thể: đổi `parents[4]` ở `worker.py:61` về `parents[3]`; `test_project_env_path_points_to_repository_root_dotenv` fail vì hàm trả `...\src\.env` (H13).

**Bài 4 · (integration, cần Postgres) Tắt quy tắc lần thử cuối.** Cần Postgres local ở cổng 5439 (`docker compose up -d postgres`). Test tự xóa và tạo lại DB `finance_ai_lab_test`. Trong `repository.py:157-159`, comment lời gọi `conn.execute(expire_final_attempt_sql, ...)`, rồi chạy:

```powershell
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests\integration\test_erp_integration_api.py -q -k "final_attempt or max_attempts"
```

Kết quả dự kiến (suy từ code, chưa chạy): cả hai test fail vì dòng vẫn ở `PROCESSING`. Sau đó khôi phục, rồi thử xóa nhánh `OR EXISTS (... 'PROCESSING' ...)` ở `repository.py:440-448` và chạy `-k expired_lease`: `test_reconciliation_flags_processing_row_with_expired_lease` sẽ fail. Khôi phục: `git checkout -- src/finance_ai_lab/modules/erp_integration/repository.py`.

Bài mở rộng (integration, cần Postgres): xóa riêng `AND attempts = %s` trong `mark_failed_with_backoff` hoặc `mark_sent_and_post_invoice`, rồi chạy `-k "fencing"`. Dự đoán trước: `test_postgres_outbox_fencing_blocks_stale_worker_overwrite` vẫn pass, vì ở test đó B đã chốt `SENT` và điều kiện `status = 'PROCESSING'` chặn A. Chỉ `test_fencing_blocks_stale_worker_while_new_owner_is_still_processing` fail: dòng vẫn `PROCESSING` ở `attempts = 2`, nên A với `expected_attempts=1` ghi được và `pytest.raises(ConflictError)` không bắt được gì. Kết quả này suy từ code, chưa chạy.

## 8. Câu hỏi tự kiểm

**Câu 1.** Có người đề xuất: "Đưa lời gọi SAP vào trong transaction duyệt; nếu SAP lỗi thì rollback, vậy là hết dual-write." Đúng hay sai?

<details><summary>Đáp án</summary>

Sai. Transaction chỉ rollback được những gì nằm trong Postgres. Nếu SAP đã ghi chứng từ rồi `COMMIT` mới lỗi, SAP vẫn giữ chứng từ còn DB thì không. Ngoài ra transaction còn giữ khóa dòng và connection suốt thời gian chờ HTTP. Nhầm lẫn chính là nghĩ "rollback" có hiệu lực với hệ thống bên ngoài.
</details>

**Câu 2.** Worker A claim dòng với `attempts = 2`. Lease hết hạn, worker B claim lại (`attempts = 3`) và vẫn đang chờ ERP. Lúc này A nhận timeout và gọi `mark_failed_with_backoff(expected_attempts=2)`. Chuyện gì xảy ra?

- A. Dòng thành `FAILED`, B sau đó ghi `SENT` đè lên.
- B. `OUTBOX_LEASE_LOST` vì `attempts` trong DB là 3, khác 2.
- C. `OUTBOX_LEASE_LOST` vì status không còn là `PROCESSING`.
- D. A bị chặn chờ khóa dòng cho tới khi B xong.

<details><summary>Đáp án</summary>

B. Dòng vẫn đang `PROCESSING` (B chưa xong), nên điều kiện status không chặn được A. Chính `attempts = %s` chặn A. Test `test_fencing_blocks_stale_worker_while_new_owner_is_still_processing` dựng đúng tình huống này (với `attempts` 1 và 2). C là nhầm lẫn phổ biến: điều kiện status chỉ đủ khi B đã chốt xong. D sai vì B không giữ khóa dòng trong lúc gọi ERP: khóa đã nhả khi Tx 1 commit.
</details>

**Câu 3.** Vì sao dòng `PROCESSING` hết lease ở lần thử cuối được chuyển sang `FAILED`, thay vì cho thêm một lần gửi?

<details><summary>Đáp án</summary>

Worker của lần cuối đã chết mà không để lại kết quả, nên không ai biết ERP đã ghi hay chưa ("outcome unknown"). Tự gửi thêm thì vượt ngưỡng `max_attempts` và gửi mù. Chuyển sang `FAILED` làm `in_sync` thành false, người vận hành nhìn thấy, kiểm ERP theo `idempotency_key` rồi mới retry. Ngay cả khi họ retry, `Idempotency-Key` cố định vẫn là lớp bảo vệ cuối.
</details>

**Câu 4.** `ERP_OUTBOX_MAX_ATTEMPTS = 5`, ERP trả 503 liên tục. ERP nhận bao nhiêu request, và dòng outbox cuối cùng ở trạng thái nào?

<details><summary>Đáp án</summary>

5 request, với khoảng chờ 30, 60, 120, 240 giây giữa các lần (tổng 450 giây cộng thời gian gọi). Sau lần 5, dòng ở `FAILED` với `attempts = 5`. Dòng vẫn có `next_retry_at` (+480 giây), nhưng câu claim không bao giờ lấy lại vì đòi `attempts < 5`. Dòng chỉ chạy tiếp khi ADMIN retry. Nhầm lẫn hay gặp là nghĩ `next_retry_at` còn giá trị thì dòng sẽ tự chạy lại.
</details>

**Câu 5.** Trường hợp nào sau đây làm `/reconciliation` trả `in_sync = false`? (chọn tất cả)
(a) một dòng `PENDING` mới tạo; (b) một dòng `FAILED` lần đầu, 30 giây nữa tự thử lại; (c) một dòng `PROCESSING` còn hạn lease; (d) một dòng `PROCESSING` hết lease, `attempts = 1`, chưa có worker nào chạy.

<details><summary>Đáp án</summary>

(b) và (d). (b) vì `in_sync` đòi `outbox_failed == 0`, không phân biệt `FAILED` còn lượt hay hết lượt. (d) vì đây là orphan loại 3. (a) và (c) là việc đang diễn ra bình thường.
</details>

**Câu 6.** Shell có `ERP_OUTBOX_MAX_ATTEMPTS=7`, file `.env` ghi `3`, worker chạy không có cờ. Worker dùng giá trị nào? API dùng giá trị nào?

<details><summary>Đáp án</summary>

Cả hai dùng 7. Worker kiểm env trước `.env` (`worker.py:85-87`). `pydantic-settings` của API cũng ưu tiên biến môi trường hơn `.env`. Nếu chỉ có `.env = 3` mà shell không đặt biến, cả hai dùng 3 (API chạy từ gốc repo). Trước commit `13fe8bf`, worker ở trường hợp này lại dùng 5 vì đọc nhầm `src/.env` (H13).
</details>

## 9. Còn mở / giới hạn

- **Đã đóng ở commit `13fe8bf` · `.env` của worker đọc sai đường dẫn** (H13, mục 6). Một khác biệt nhỏ còn lại: worker luôn tìm `.env` ở gốc repo, còn API tìm theo thư mục đang chạy (`config.py:19-23`). Chạy API từ thư mục khác gốc repo thì hai bên vẫn có thể đọc hai file khác nhau.
- **Đã đóng ở commit `ef6bbe9` · test cho điều kiện `attempts` của fencing.** Trước đó cả test unit (`test_stale_worker_cannot_overwrite_sent_row_back_to_failed`) lẫn integration (`test_postgres_outbox_fencing_blocks_stale_worker_overwrite`, `:524`) đều cho B chốt `SENT` trước, nên xóa `AND attempts = %s` thì vẫn pass. Nay `test_fencing_blocks_stale_worker_while_new_owner_is_still_processing` (`:569`) dựng tình huống B còn `PROCESSING` ở `attempts = 2`. Test kiểm A (`expected_attempts=1`) nhận `OUTBOX_LEASE_LOST` ở cả `mark_sent_and_post_invoice` lẫn `mark_failed_with_backoff`, dòng vẫn `PROCESSING`/`2`/không có `external_erp_ref`, rồi B chốt `SENT` được. Test unit tương ứng thì vẫn chưa có; phần này chỉ được kiểm trên Postgres.
- **Rủi ro: batch dài hơn lease.** Mọi dòng trong batch nhận lease cùng lúc lúc claim, nhưng được gửi tuần tự. Với `--batch-size 20` và read timeout 15 giây, batch có thể chạy tới khoảng 300 giây, nên các dòng cuối hết lease khi chưa được gửi. Worker khác sẽ claim lại và gửi; fencing giữ dữ liệu đúng, nhưng ERP nhận request lặp. Hệ quả này chỉ vô hại nếu ERP tôn trọng `Idempotency-Key`.
- **Rủi ro: mất số chứng từ khi worker chậm bị fencing chặn.** Khi `mark_sent_and_post_invoice` báo `LEASE_LOST`, service chỉ log `outbox_id`/`attempts` (`service.py:102-107`), không log `external_ref` mà ERP vừa trả. Ở lần thử cuối, dòng thành `FAILED` "outcome unknown" trong khi worker thực ra đã biết ERP ghi thành công. Người vận hành phải tra lại ERP.
- **Lỗi DB khác trong Tx 2** (không phải `LEASE_LOST`) làm `dispatch_pending_batch` ném exception và bỏ dở các dòng còn lại của batch. Các dòng đó ở `PROCESSING` tới khi hết lease 300 giây, rồi được claim lại.
- `HttpErpClient` không nhận được API key từ CLI (`worker.py:214-216` chỉ truyền `endpoint_url`). Compose không truyền `--erp-endpoint`, nên container luôn chạy `SimulatedErpClient`.
- `docker-compose.yml` từng đặt `container_name` cố định cho `erp-worker`, nên `docker compose up --scale erp-worker=2` báo trùng tên container dù code hỗ trợ nhiều worker. Đã gỡ ở đợt worker P0–P3 (2026-12-14): scale được cả trên Compose lẫn kind (overlay local patch `replicas: 2`, base vẫn 1); đã smoke 2 tiến trình worker song song trên DB test nhưng chưa chạy thử `--scale`/rollout thật trên stack đang dùng.
- Chưa có cơ chế tra trạng thái ERP theo khóa để tự xử lý "outcome unknown". Chưa có metric hay cảnh báo cho `in_sync = false`.
- Tài liệu lệch code (nhỏ): trong lab-notes, tên hàm endpoint ghi `dispatch_outbox`, `retry_outbox_item`, `get_reconciliation`; tên thật là `dispatch_outbox_batch`, `retry_failed_outbox_item`, `get_reconciliation_report`. Lời nhắn H8 trong lab-notes là bản rút gọn của hằng `FINAL_ATTEMPT_LEASE_EXPIRED_ERROR` (`repository.py:10-13`). Bảng tình huống trong lab-notes ghi fencing `attempts` chặn A ghi đè `SENT`; thực tế điều kiện `status` chặn trường hợp đó, còn `attempts` chặn trường hợp B chưa xong.

## 10. Nhật ký thay đổi module

| Ngày | Commit | Thay đổi |
|---|---|---|
| 2026-12-10 | `8fbefc7` | Bản đầu: outbox, `SKIP LOCKED`, lease 300s + reclaim `PROCESSING` (H6), fencing `attempts`, backoff, retry tay, đối soát, worker CLI, migration `005`, `006`, service compose `erp-worker` |
| 2026-12-11 | `ba0601a` | H8: `PROCESSING` hết lease ở lần cuối thành `FAILED` "outcome unknown"; orphan gồm `PROCESSING` hết lease |
| 2026-12-11 | `32261c7` | `ERP_OUTBOX_MAX_ATTEMPTS` dùng chung cho API và worker; `resolve_max_attempts` (cờ > env > `.env` > mặc định) |
| 2026-12-11 | `13fe8bf` | H13: `_project_env_path()` dùng `parents[4]` (`.env` ở gốc repo); test gọi hàm đường dẫn thật |
| 2026-12-11 | `ef6bbe9` | Test integration fencing `attempts` khi chủ mới còn `PROCESSING` (chỉ thêm test, không đổi code module) |
| 2026-12-14 | đợt worker P0–P3 | LISTEN/NOTIFY đánh thức worker (migration `012`, kết nối listener riêng, poll fallback, drain khi batch đầy), knob `concurrency` mặc định 1 cho batch dispatch (`--concurrency`/`ERP_DISPATCH_CONCURRENCY`, chỉ worker dùng), gỡ `container_name` của `erp-worker` để scale replica |
