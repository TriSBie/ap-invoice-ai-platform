# 05 — Database & migrations: schema, ràng buộc, trigger và khóa

> Phạm vi: `migrations/001..008`, `scripts/migrate.py`, cùng các chỗ trong `src/` dùng transaction và khóa của PostgreSQL. Commit tham chiếu: `17b190b` (nhánh `main`).

## 1. Module này giải quyết bài toán gì

Hình dung cuối tháng ở phòng kế toán: một nhân viên lỡ tay chạy `UPDATE approval_logs SET note = '...'` để "sửa cho đẹp" ghi chú duyệt của một hóa đơn 500 triệu. Kiểm toán viên mở lịch sử ra thì thấy mọi thứ hợp lệ, vì dòng log đã bị viết lại mà không để lại dấu vết. Hoặc trường hợp khác: code ứng dụng có bug bỏ qua bước kiểm tra Segregation of Duties (SoD, tách biệt nhiệm vụ: người tạo không được tự duyệt), và hóa đơn do `u-maker-01` tạo lại được chính `u-maker-01` duyệt.

Lớp database trong repo này có hai việc:

1. **Lưu sổ sách đúng kiểu**: tiền dùng `NUMERIC(18,2)` chứ không dùng float, khóa định danh hóa đơn khớp luật hóa đơn điện tử Việt Nam, outbox cho ERP nằm cùng transaction với hóa đơn.
2. **Làm tuyến phòng thủ thứ hai**: kể cả khi code Python có bug, database vẫn chặn những trạng thái không được phép xảy ra (tự duyệt, trùng hóa đơn, sửa audit log).

Ví von: code Python là nhân viên quầy kiểm tra giấy tờ, còn constraint và trigger là cái két sắt. Nhân viên có lúc sơ suất, nhưng két vẫn không mở nếu sai mã.

## 2. Luồng chạy migration

```mermaid
flowchart TD
    A["python scripts/migrate.py"] --> B["resolve_dsn: --dsn → DATABASE_URL → .env"]
    B --> C["psycopg.connect(dsn)"]
    C --> D["transaction 1: ensure_schema_migrations + backfill_legacy_migrations"]
    D --> E["SELECT version FROM schema_migrations, rồi conn.commit()"]
    E --> F{"Duyệt *.sql theo tên file 001 → 008"}
    F -->|"version đã có"| F
    F -->|"chưa có"| G["conn.transaction(): BEGIN, chạy nội dung file, INSERT schema_migrations ON CONFLICT DO NOTHING, COMMIT"]
    G --> F
    G -->|"file lỗi"| X["ROLLBACK riêng file đó, exception thoát runner; các file trước vẫn giữ"]
    F -->|"hết file"| H["thoát khối connect"]
    H --> I["In APPLIED / BACKFILLED / Up to date"]
```

Đọc sơ đồ theo thứ tự code thật sự chạy:

1. `scripts/migrate.py:44` (`resolve_dsn`) chọn DSN theo thứ tự ưu tiên `--dsn` → biến môi trường `DATABASE_URL` → dòng `DATABASE_URL` trong `.env`. Hàm `_read_env_file_value` (`scripts/migrate.py:22`) là bộ đọc `.env` tối giản, để migration không phụ thuộc vào `Settings` của app (app sẽ đòi đủ API key mới khởi động được).
2. `scripts/migrate.py:111-114`: mở kết nối, trong transaction đầu tiên tạo bảng `schema_migrations` nếu chưa có rồi gọi `backfill_legacy_migrations`.
3. `scripts/migrate.py:109`: danh sách file được sắp xếp **theo tên file**, nên quy ước đặt số có 3 chữ số (`001`, `002`…) là bắt buộc. Nếu ai đặt `9_x.sql` thì nó sẽ chạy sau `010_y.sql` vì so chuỗi.
4. `scripts/migrate.py:124-140`: file nào có `version` (tên file bỏ đuôi `.sql`) đã nằm trong `schema_migrations` thì bỏ qua; file chưa có thì chạy nội dung file và ghi version trong cùng một khối `conn.transaction()`.
5. `scripts/migrate.py:129` đọc file bằng `encoding="utf-8-sig"` để tự bỏ BOM. PowerShell 5.1 hay ghi BOM khi dùng `-Encoding utf8`, và BOM ở đầu file SQL sẽ làm PostgreSQL báo lỗi cú pháp.

**Backfill là gì và vì sao cần.** Trước khi có runner, DB được dựng bằng cách chạy tay từng file. File `003`–`008` tự ghi version của mình vào cuối file (ví dụ `migrations/003_ai_extractions.sql:46-48`), còn `001` và `002` thì không. Vì vậy `backfill_legacy_migrations` (`scripts/migrate.py:70-98`) đoán trạng thái cũ từ dữ liệu: nếu bảng `purchase_orders` đã tồn tại thì ghi `001_init_finance`; nếu có thêm PO mẫu `PO-PEB-2026-001` thì ghi `002_seed_po_grn`. Cả hai lệnh đều dùng `ON CONFLICT DO NOTHING`, nên chạy backfill nhiều lần vẫn không sinh dòng trùng.

**Mỗi file một transaction thật (H16, commit `4d51a23`).** Kết nối của runner không bật autocommit. Với psycopg 3, chế độ này nghĩa là: câu lệnh đầu tiên chạy ngoài khối `transaction()` sẽ tự mở một transaction ngầm (implicit transaction, giống `BEGIN` mà không ai gõ) và transaction đó mở mãi cho tới khi gọi `commit()`/`rollback()` hoặc đóng kết nối. Khi đang có transaction ngầm, `with conn.transaction()` không mở transaction mới được nữa, nên psycopg tạo một `SAVEPOINT` (điểm lưu tạm bên trong transaction lớn). Lỗi trong khối chỉ lùi về savepoint, còn mọi thứ trước đó vẫn chờ một lần `COMMIT` chung.

Đó là chuyện đã xảy ra trước khi sửa: câu `SELECT version FROM schema_migrations` (`scripts/migrate.py:116`) chạy ngoài khối `transaction()`, mở transaction ngầm, nên các khối từng file phía sau chỉ là savepoint. Nếu một lần chạy áp 2 file và file thứ 2 lỗi, exception thoát khỏi `with psycopg.connect(...)` (dòng 111), psycopg rollback transaction lớn, và file thứ nhất cũng mất (không có trong `schema_migrations`). Dữ liệu không sai, nhưng trái với ý đồ "mỗi file một transaction". Bản sửa gọi `conn.commit()` ngay sau khi đọc danh sách version (`scripts/migrate.py:118-121`, có comment giải thích). Từ đó không còn transaction nào đang mở khi vòng lặp bắt đầu, nên mỗi `conn.transaction()` (dòng 130) là `BEGIN ... COMMIT` thật: file nào chạy xong là được lưu ngay, file lỗi chỉ rollback chính nó.

## 3. Bản đồ code

| File / hàm | Vai trò | Thứ tự đọc |
|---|---|---|
| `migrations/001_init_finance.sql` | 5 bảng nghiệp vụ lõi + `schema_migrations`, toàn bộ CHECK, index ban đầu | 1 |
| `scripts/migrate.py` · `apply_migrations`, `backfill_legacy_migrations` | Runner: thứ tự, bỏ qua file đã chạy, backfill | 2 |
| `migrations/008_approval_logs_immutable.sql` | Trigger append-only cho `approval_logs` (H11) | 3 |
| `migrations/007_vn_invoice_identity.sql` | Định danh hóa đơn VN: mẫu số + ký hiệu + số (H9) | 4 |
| `migrations/003_…`, `004_…` | Bảng `ai_extractions` và partial unique index chống cache độc (H2) | 5 |
| `migrations/005_…`, `006_…` | Cột đối soát ERP, index hiệu năng, index claim outbox (H6) | 6 |
| `migrations/002_seed_po_grn.sql` | Dữ liệu mẫu 3 PO + 2 GRN, idempotent bằng `ON CONFLICT` | 7 |
| `src/finance_ai_lab/core/db.py` · `Database.transaction` | Đặt `lock_timeout`/`statement_timeout` cho từng transaction, đổi lỗi sang 409/503 | 8 |
| `src/finance_ai_lab/modules/finance_ap/repository.py` · `create_invoice_matched_atomic`, `approve_invoice_atomic` | `FOR NO KEY UPDATE` trên PO, optimistic lock theo `version` | 9 |
| `src/finance_ai_lab/modules/erp_integration/repository.py` · `claim_pending_batch`, `mark_sent_and_post_invoice` | `FOR UPDATE SKIP LOCKED`, lease, fencing bằng `attempts` | 10 |
| `tests/db_support.py` · `allow_audit_purge` | Cửa thoát hợp lệ duy nhất để xóa `approval_logs` (chỉ dùng trong test) | 11 |

## 4. Các khái niệm cốt lõi

### 4.1 Sáu bảng nghiệp vụ và quan hệ khóa

```mermaid
erDiagram
    purchase_orders ||--o{ goods_receipts : "po_id → id"
    purchase_orders |o--o{ invoices : "po_number → po_number (nullable)"
    invoices ||--o{ approval_logs : "invoice_id"
    invoices ||--o{ erp_outbox : "aggregate_id"
    invoices |o--o{ ai_extractions : "linked_invoice_id (nullable)"

    purchase_orders {
        BIGSERIAL id PK
        VARCHAR po_number UK
        VARCHAR vendor_tax_code
        NUMERIC ordered_subtotal "18,2"
        NUMERIC ordered_qty "18,3"
        VARCHAR status "OPEN/PARTIALLY_BILLED/CLOSED/CANCELLED"
    }
    goods_receipts {
        BIGSERIAL id PK
        VARCHAR grn_number UK
        BIGINT po_id FK
        NUMERIC received_qty "18,3"
        NUMERIC received_amount "18,2"
    }
    invoices {
        BIGSERIAL id PK
        VARCHAR vendor_tax_code "identity part 1"
        VARCHAR invoice_template_code "mau so, nullable (007)"
        VARCHAR invoice_series "ky hieu, nullable (007)"
        VARCHAR invoice_no "identity part 4"
        VARCHAR po_number FK
        VARCHAR idempotency_key UK
        INTEGER version "optimistic lock"
        VARCHAR created_by
        VARCHAR approved_by "CHECK SoD"
    }
    approval_logs {
        BIGSERIAL id PK
        BIGINT invoice_id FK
        VARCHAR action
        JSONB snapshot_json
    }
    ai_extractions {
        BIGSERIAL id PK
        VARCHAR file_sha256
        VARCHAR prompt_version
        VARCHAR status "EXTRACTED/MANUAL_ENTRY/SUBMITTED"
        BIGINT linked_invoice_id FK
    }
    erp_outbox {
        BIGSERIAL id PK
        BIGINT aggregate_id FK
        VARCHAR idempotency_key UK
        VARCHAR status "PENDING/PROCESSING/SENT/FAILED"
        INTEGER attempts
        TIMESTAMPTZ next_retry_at "lease"
    }
```

Cách đọc sơ đồ:

- **`purchase_orders` → `goods_receipts`** (`001:36`): GRN (phiếu nhập kho) trỏ vào `id` của PO. Đây là hai "chân" đầu của 3-Way Matching (PO – GRN – hóa đơn).
- **`purchase_orders` → `invoices`** (`001:52`): hóa đơn trỏ vào `po_number` (khóa UNIQUE) chứ không phải `id`, và được phép `NULL` vì có hóa đơn không theo PO (`match_status = 'NO_PO'`). Lựa chọn này cho phép payload từ n8n chỉ cần gửi số PO dạng chữ.
- **`invoices` → `approval_logs` / `erp_outbox`**: mọi FK đều `ON DELETE RESTRICT`. Không thể xóa một hóa đơn đã có lịch sử duyệt hoặc đã xếp hàng gửi ERP, vì xóa như vậy làm mất dấu vết tài chính.
- **`ai_extractions.linked_invoice_id`** (`003:23`): bản ghi trích xuất AI được nối với hóa đơn khi người dùng submit (cập nhật ở `ai_extraction/repository.py:282`).
- `schema_migrations` đứng riêng, không có FK.

### 4.2 Tiền dùng `NUMERIC(18,2)`

`NUMERIC(18,2)` nghĩa là tổng 18 chữ số, trong đó 2 chữ số sau dấu phẩy, nên giá trị lớn nhất là `9999999999999999.99`. Kiểu `NUMERIC` lưu số thập phân chính xác, khác với `float`/`double` vốn lưu xấp xỉ nhị phân (ví dụ `0.1 + 0.2` ra `0.30000000000000004`). Với sổ cái, sai một đồng cũng là sai.

Một số cột dùng độ chính xác khác có chủ đích:

- Số lượng `NUMERIC(18,3)` (`001:19`, `001:37`): thép tính theo tấn cần 3 số lẻ.
- Tỷ giá `NUMERIC(18,6)` (`001:54`), thuế suất `NUMERIC(5,4)` (`001:56`, ví dụ `0.0800`).
- Chi phí LLM `NUMERIC(12,6)` (`003:18`) vì một lần gọi chỉ tốn vài phần nghìn USD.

Phía Python giữ cùng giới hạn bằng hằng `MAX_NUMERIC_18_2` và hàm `fits_ledger_numeric_18_2` (`src/finance_ai_lab/core/money.py:6`, `:41-43`). Nếu không kiểm trước, PostgreSQL sẽ ném lỗi `numeric field overflow` lúc INSERT và API trả 500 thay vì 422 (lỗi H4, mục 6).

### 4.3 Constraint là tuyến phòng thủ thứ hai

**SoD ngay trong DB** (`migrations/001_init_finance.sql:91-93`):

```sql
CONSTRAINT chk_invoices_sod CHECK (
    approved_by IS NULL OR LOWER(TRIM(approved_by)) <> LOWER(TRIM(created_by))
)
```

Đọc: hoặc hóa đơn chưa được duyệt, hoặc người duyệt khác người tạo sau khi bỏ khoảng trắng và hạ chữ thường. Vì vậy `U-Maker-01 ` vẫn bị coi là `u-maker-01`. Tầng ứng dụng đã kiểm điều này trước ở `finance_ap/repository.py:271-272` (trả 403 `SOD_VIOLATION`). CHECK trong DB chỉ phát huy khi có code mới quên gọi hàm kiểm tra, hoặc ai đó UPDATE trực tiếp bằng SQL. Lưu ý: Python dùng `.strip()` (bỏ mọi khoảng trắng, kể cả tab) còn SQL `TRIM` chỉ bỏ dấu cách. Tầng app chặt hơn tầng DB, nên hai lớp không mâu thuẫn nhau.

Các CHECK khác trong `001` làm cùng vai trò: tiền không âm (`001:81-84`), `exchange_rate > 0`, `status`/`match_status` chỉ nhận giá trị trong danh sách, `version >= 1`.

**Định danh hóa đơn điện tử VN** (`migrations/007_vn_invoice_identity.sql:14-35`):

```sql
CHECK (invoice_template_code IS NULL OR invoice_template_code ~ '^[1-9]$');
CHECK (invoice_series IS NULL OR invoice_series ~ '^[CK][0-9]{2}[A-Z]{3}$');

CREATE UNIQUE INDEX IF NOT EXISTS uq_invoices_vendor_template_series_no
    ON invoices (vendor_tax_code, COALESCE(invoice_template_code, ''),
                 COALESCE(invoice_series, ''), invoice_no);
```

- Mẫu số là một chữ số 1–9 (ví dụ `1` là hóa đơn GTGT). Ký hiệu gồm 6 ký tự: `C`/`K` (có hoặc không có mã của cơ quan thuế), 2 số năm, 3 chữ cái (ví dụ `C26TAA`).
- **Vì sao cần `COALESCE`?** Trong PostgreSQL, unique index mặc định coi hai giá trị `NULL` là *khác nhau* (tài liệu PG 16, mục Unique Indexes). Nếu index để cột trần, hai hóa đơn nước ngoài cùng MST + số `123`, cùng không có mẫu số/ký hiệu, sẽ đều lọt vì `(MST, NULL, NULL, '123')` không "bằng" chính nó. `COALESCE(..., '')` gom `NULL` về chuỗi rỗng, nên hóa đơn không có định danh VN vẫn chống trùng theo `(MST, số)` như trước migration 007.
- Chuỗi rỗng không thể đụng với giá trị thật, vì CHECK ở trên không cho mẫu số hay ký hiệu là `''`.
- PostgreSQL 15+ có cú pháp `NULLS NOT DISTINCT` cho kết quả tương tự. Repo chọn `COALESCE`; cách này cũng chạy được trên PG cũ, đổi lại index là expression index.

Khi index này bắt được hóa đơn trùng, psycopg ném `UniqueViolation` và repository đổi nó thành 409 `DUPLICATE_INVOICE` (`finance_ap/repository.py:417-425`). Riêng `idempotency_key` thì dùng `ON CONFLICT (idempotency_key) DO NOTHING` (`finance_ap/repository.py:371`) để phát lại request an toàn thay vì báo lỗi.

### 4.4 Partial unique index cho cache `ai_extractions` (004)

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_extractions_success_sha256_prompt
    ON ai_extractions (file_sha256, prompt_version)
    WHERE status IN ('EXTRACTED', 'SUBMITTED');
```

*Partial index* là index chỉ chứa các dòng thỏa điều kiện `WHERE`. Ở đây chỉ các lần trích xuất thành công mới "chiếm chỗ" trong cache dedup. Một lần `MANUAL_ENTRY` (LLM timeout, ảnh mờ) vẫn được ghi làm audit, nhưng không chặn lần upload lại cùng file. Câu INSERT phía ứng dụng phải lặp lại đúng điều kiện đó để PostgreSQL suy ra được index nào dùng cho `ON CONFLICT` (`ai_extraction/repository.py:214-216`):

```sql
ON CONFLICT (file_sha256, prompt_version)
    WHERE status IN ('EXTRACTED', 'SUBMITTED')
    DO NOTHING
```

Nếu bỏ mệnh đề `WHERE` này, PostgreSQL báo không có unique constraint nào khớp với ON CONFLICT, vì unique constraint cũ đã bị `004:7-8` xóa.

### 4.5 Index hiệu năng (001, 006)

- `idx_invoices_needs_review` (`001:100-102`): partial index chỉ chứa hóa đơn `NEEDS_FINANCE_REVIEW`, phục vụ hàng đợi HITL (human-in-the-loop: người duyệt tay). Index nhỏ vì phần lớn hóa đơn đã qua trạng thái này.
- `idx_erp_outbox_pending` được tạo lại ở `006:7-11` với điều kiện `WHERE status IN ('PENDING', 'FAILED', 'PROCESSING')`. Lý do: sau bản sửa H6, query claim cũng thu hồi các dòng `PROCESSING` đã hết lease (`erp_integration/repository.py:141`). Nếu predicate của index thiếu `PROCESSING`, planner không dùng được index cho query đó và phải quét bảng. Thứ tự cột `(next_retry_at, id)` khớp đúng `ORDER BY next_retry_at ASC, id ASC` của query claim.
- `idx_invoices_created`, `idx_ai_extractions_status_created` (`006:13-17`): phục vụ danh sách phân trang theo `created_at DESC, id DESC`. Thêm `id` vào cuối để thứ tự ổn định khi hai dòng trùng `created_at`.

### 4.6 Trigger append-only cho `approval_logs` (008)

```sql
IF TG_OP IN ('DELETE', 'TRUNCATE')
   AND COALESCE(current_setting('finance_ai_lab.allow_audit_purge', true), '') = 'on' THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NULL;
END IF;
RAISE EXCEPTION 'approval_logs is append-only: % is not allowed', TG_OP
    USING ERRCODE = 'restrict_violation', ...
```

(`migrations/008_approval_logs_immutable.sql:23-33`)

Phân tích từng ý:

- Có hai trigger: `BEFORE UPDATE OR DELETE ... FOR EACH ROW` (`008:37-40`) và `BEFORE TRUNCATE ... FOR EACH STATEMENT` (`008:42-45`). Cần trigger riêng cho TRUNCATE vì TRUNCATE không xóa từng dòng nên trigger mức dòng không bắt được.
- **UPDATE luôn bị chặn**, kể cả khi đã bật cờ purge. Audit log có thể bị xóa theo chính sách lưu trữ, nhưng không bao giờ bị viết lại.
- **DELETE/TRUNCATE chỉ qua được khi transaction hiện tại chạy** `SET LOCAL finance_ai_lab.allow_audit_purge = 'on'`. `SET LOCAL` chỉ có hiệu lực tới hết transaction, nên cờ không "rò" sang request sau dùng lại cùng connection trong pool. `current_setting(..., true)` trả `NULL` khi biến chưa từng được đặt thay vì ném lỗi; `COALESCE` gom `NULL` và `''` về một nhánh.
- Với trigger `BEFORE ... FOR EACH ROW`, trả `OLD` nghĩa là "cho phép DELETE dòng này"; trả `NULL` ở trigger mức dòng nghĩa là lặng lẽ bỏ qua dòng đó. Trigger mức statement thì bỏ qua giá trị trả về, nên `RETURN NULL` cho TRUNCATE chỉ có nghĩa là cho đi tiếp.
- SQLSTATE `23001` (`restrict_violation`) nằm trong nhóm `23` (integrity constraint violation). Phía Python nhận nó dưới dạng `psycopg.errors.RestrictViolation`, đúng exception mà test kiểm.

**Vì sao trigger không chặn được superuser.** Chủ bảng hoặc superuser có thể `ALTER TABLE approval_logs DISABLE TRIGGER ...` hay `DROP TRIGGER`; superuser còn có thể đặt `session_replication_role = replica` để trigger thường không chạy. Ngoài ra, biến tùy biến có dấu chấm như `finance_ai_lab.allow_audit_purge` thì *mọi* role đều `SET` được. Vì vậy cờ này chỉ là chốt an toàn chống lỡ tay hoặc bug, không phải cơ chế phân quyền. Role của lab (`finance_app`, tạo bởi `POSTGRES_USER` của image Docker) là superuser. Ở production cần thêm hai việc: role của app chỉ có quyền `SELECT, INSERT` trên `approval_logs` (thu hồi `UPDATE, DELETE, TRUNCATE`), và role chạy migration (chủ bảng) tách khỏi role của app. Comment ở `008:13-16` ghi đúng phạm vi này.

### 4.7 Transaction và khóa dùng trong các module

| Cơ chế | Ở đâu | Dùng để làm gì |
|---|---|---|
| READ COMMITTED (mặc định của PG, code không đổi) | mọi `Database.transaction()` | Mỗi câu lệnh nhìn thấy dữ liệu đã commit tính tới lúc câu lệnh đó bắt đầu |
| `lock_timeout` / `statement_timeout` cục bộ cho transaction | `core/db.py:70-74` | Chờ khóa quá 3 s → 409 `DB_LOCK_TIMEOUT`; câu lệnh chạy quá 10 s → 503 `DB_STATEMENT_TIMEOUT` (`core/db.py:76-85`) |
| `SELECT ... FOR NO KEY UPDATE` trên dòng PO | `finance_ap/repository.py:633` | Xếp hàng các hóa đơn cùng PO để 3-Way Matching cộng dồn đúng (H7) |
| `SELECT ... FOR UPDATE` | `erp_integration/repository.py:333` | Khóa một dòng outbox khi admin reset để retry tay |
| `FOR UPDATE SKIP LOCKED` | `erp_integration/repository.py:145` | Nhiều worker cùng claim outbox mà không giẫm chân nhau |
| Optimistic lock theo `version` | `finance_ap/repository.py:669-673`, `:745-749` | Hai người duyệt/từ chối cùng lúc: người sau nhận 409 `INVOICE_VERSION_CONFLICT` |
| Fencing bằng `attempts` | `erp_integration/repository.py:187`, `:293` | Worker "chết lâm sàng" tỉnh lại không ghi đè được kết quả của worker khác |

**`set_config(..., true)` thay cho `SET`.** `core/db.py:70-74` gọi `SELECT set_config('lock_timeout', %s, true), set_config('statement_timeout', %s, true)`. Tham số thứ ba `true` tương đương `SET LOCAL`: giá trị chỉ sống trong transaction này, nên connection trả về pool không mang theo timeout lạ. Dùng `set_config` có tham số bind (`%s`) thay cho ghép chuỗi `SET lock_timeout = ...` để tránh f-string trong SQL. Ngoài ra pool còn đặt `statement_timeout` mặc định ở mức connection (`core/db.py:38`) cho các câu đọc chạy ngoài `transaction()`.

**`FOR NO KEY UPDATE`, `FOR UPDATE` và `FOR KEY SHARE`.** Bảng xung đột khóa dòng trong tài liệu PostgreSQL 16 (mục 13.3.2):

| Xin khóa \ Đang giữ | FOR KEY SHARE | FOR SHARE | FOR NO KEY UPDATE | FOR UPDATE |
|---|---|---|---|---|
| FOR KEY SHARE | | | | X |
| FOR SHARE | | | X | X |
| FOR NO KEY UPDATE | | X | X | X |
| FOR UPDATE | X | X | X | X |

Khi INSERT một dòng con có FK (ví dụ một `goods_receipts` mới trỏ vào PO), PostgreSQL tự lấy `FOR KEY SHARE` trên dòng PO cha để PO không bị xóa hoặc đổi khóa giữa chừng. Nếu `create_invoice_matched_atomic` khóa PO bằng `FOR UPDATE`, mọi INSERT GRN vào PO đó sẽ phải chờ tới khi transaction hóa đơn xong. `FOR NO KEY UPDATE` vẫn loại trừ chính nó (hai hóa đơn cùng PO phải xếp hàng), nhưng không chặn `FOR KEY SHARE`, nên kho vẫn nhập GRN bình thường. Đây là khóa hẹp nhất đủ để giải quyết vấn đề.

Sau khi được cấp khóa, câu tổng hợp `_po_summary_on` chạy *sau* đó, và vì dưới READ COMMITTED mỗi câu lệnh lấy snapshot mới, nó thấy được hóa đơn mà transaction trước vừa commit trong lúc mình chờ. Đó là lý do không cần nâng lên `SERIALIZABLE`.

**`SKIP LOCKED`** (`erp_integration/repository.py:137-155`): worker A đang khóa dòng 1–10 thì worker B bỏ qua các dòng đó và lấy 11–20, thay vì đứng chờ. Câu claim dùng CTE `SELECT ... FOR UPDATE SKIP LOCKED LIMIT n`, sau đó `UPDATE ... SET status='PROCESSING', attempts = attempts + 1, next_retry_at = NOW() + lease`. Như vậy `next_retry_at` vừa là giờ retry vừa là hạn lease.

**Optimistic lock theo `version`** (`finance_ap/repository.py:664-677`):

```sql
UPDATE invoices SET status = 'APPROVED', ..., version = version + 1
WHERE id = %s AND version = %s AND status IN ('AUTO_VALIDATED', 'NEEDS_FINANCE_REVIEW')
RETURNING *
```

Câu đọc trước đó (`_load_modifiable_invoice`, `finance_ap/repository.py:253`) không khóa gì; nó chỉ để báo lỗi rõ ràng sớm. Chốt chặn thật nằm ở `WHERE ... AND version = %s AND status IN (...)`: nếu người khác đã duyệt trước thì `version` đã tăng và status đã đổi, UPDATE trả 0 dòng và code ném 409. Test `test_concurrent_approvals_of_one_invoice_commit_exactly_once` (`tests/integration/test_postgres_repository.py:229`) ép hai thread cùng qua bước đọc rồi mới UPDATE, và kiểm chỉ một người duyệt thành công (chi tiết ở `02-finance-ap.md` mục 4.7). Cách này hợp với thao tác có người ngồi xem màn hình vài phút rồi mới bấm: giữ khóa bi quan trong suốt thời gian đó là không khả thi.

## 5. Quyết định thiết kế và đánh đổi

- **Runner tự viết thay cho Alembic/Flyway.** Ưu điểm là ít phụ thuộc, SQL thuần dễ review, và có backfill cho DB dựng tay trước đây. Đổi lại, runner không có checksum: sửa một file đã áp thì runner không phát hiện và cũng không chạy lại. Quy ước an toàn là *không sửa migration đã áp, chỉ thêm file mới*. Runner cũng không có down-migration.
- **Mỗi file vẫn phải tự idempotent** (`IF NOT EXISTS`, `DROP ... IF EXISTS` rồi tạo lại, `ON CONFLICT DO NOTHING`) dù runner đã có `schema_migrations`. Lý do: DB cũ được dựng bằng `psql -f`, và người vận hành có thể chạy tay lại một file khi sửa sự cố.
- **Chạy file trong transaction.** Lợi: lỗi giữa chừng thì không để lại schema nửa vời. Hại: không dùng được `CREATE INDEX CONCURRENTLY` (lệnh này không chạy trong transaction). `006` tạo index thường, nên trong lúc build sẽ chặn ghi vào bảng. Với bảng lớn ở production, nên thêm cơ chế cho phép một file chạy ngoài transaction.
- **CHECK thêm vào bảng có sẵn** (`007:16-24`) sẽ quét toàn bảng dưới khóa mạnh. Ở bảng lớn, nên dùng `ADD CONSTRAINT ... NOT VALID` rồi `VALIDATE CONSTRAINT` sau.
- **Trigger hay phân quyền cho audit log.** Trigger chạy được ngay trong lab, nơi role là superuser, và chặn được bug của app. Phân quyền (`GRANT SELECT, INSERT`) mới là kiểm soát thật ở production. Hai lớp này bổ sung cho nhau, không thay thế nhau.
- **Khóa bi quan theo PO hay `SERIALIZABLE`.** Khóa một dòng PO dễ hiểu và chỉ làm tuần tự các hóa đơn cùng PO. `SERIALIZABLE` cũng giải quyết được race H7, nhưng app phải bắt lỗi `40001` và retry toàn bộ transaction. Code hiện tại không có vòng retry đó.

## 6. Lỗi đã sửa liên quan

**H11 — `approval_logs` hứa bất biến nhưng UPDATE/DELETE vẫn chạy (High).**
- Trước khi sửa: `UPDATE approval_logs SET note = 'tampered' WHERE invoice_id = 42` từ role của app chạy thành công, lịch sử audit bị viết lại mà không có dấu vết.
- Nguyên nhân: `001` chỉ ghi chú "Immutable" (`001:104`) mà không có trigger hay phân quyền nào.
- Cách sửa: migration `008` (commit `540434b`) như mục 4.6; `tests/db_support.py:29-35` thêm `allow_audit_purge` cho phần dọn dẹp của test.
- Test chứng minh: `tests/integration/test_postgres_repository.py:186` · `test_approval_logs_are_append_only_except_explicit_purge`. Test kiểm 4 lệnh bị chặn (UPDATE, UPDATE kèm cờ purge, DELETE, TRUNCATE), dữ liệu giữ nguyên, rồi DELETE kèm cờ purge thì xóa đúng 1 dòng.
- Kể khi phỏng vấn: *"Our audit table was documented as immutable but an UPDATE from the app role succeeded. I added a trigger that always rejects UPDATE and only allows DELETE/TRUNCATE when the transaction sets an explicit local purge flag, raising SQLSTATE 23001, and I was explicit that this guards against bugs, not a superuser — production also needs INSERT/SELECT-only grants."*

**H9 — Hóa đơn điện tử VN thật bị từ chối 409 vì trùng số ở ký hiệu khác (High).**
- Trước khi sửa: hóa đơn `C25TAA #123` và `C26TAA #123` của cùng nhà cung cấp; hóa đơn thứ hai nhận `409 DUPLICATE_INVOICE`.
- Nguyên nhân: khóa `UNIQUE (vendor_tax_code, invoice_no)` ở `001:77` bỏ qua mẫu số và ký hiệu, trong khi số hóa đơn đánh lại từ đầu theo từng ký hiệu (NĐ 123/2020, TT 78/2021).
- Cách sửa: migration `007` (commit `d2bdf18`) như mục 4.3.
- Test: `tests/integration/test_finance_ap_persistence_api.py:298` · `test_same_invoice_no_in_different_series_are_distinct_invoices`, và `:339` · `test_invoice_without_vn_identity_still_dedupes_on_vendor_and_number` (khóa cũ vẫn giữ cho hóa đơn không có định danh VN).
- Kể khi phỏng vấn: *"Real Vietnamese e-invoices were rejected as duplicates because invoice numbers restart per series. I widened the identity to tax code + template + series + number, used COALESCE in the unique index because Postgres treats NULLs as distinct, so legacy invoices still dedupe."*

**H10 — Cùng hóa đơn quét 2 lần (một lần thiếu ký hiệu) thành 2 bản tự duyệt (High).** Đây là mặt trái của `COALESCE`: `(MST, '', '', 123)` và `(MST, '1', 'C26TAA', 123)` là hai khóa khác nhau nên index không bắt. DB không tự giải quyết được trường hợp "có thể trùng", vì vậy bản sửa nằm ở repository (`_POSSIBLE_DUPLICATES_SQL`, `finance_ap/repository.py:325-337`) và ép hóa đơn sang `NEEDS_FINANCE_REVIEW`. Chi tiết thuộc module finance_ap.

**H2 — Cache độc trên `ai_extractions` (High).** Trước khi sửa: lần 1 Gemini timeout nên lưu `MANUAL_ENTRY`; lần 2 upload đúng file đó thì dính unique `(file_sha256, prompt_version)` và mãi trả `MANUAL_ENTRY`. Cách sửa: `004` đổi sang partial unique index (mục 4.4). Test: `tests/integration/test_ai_extraction_hardening.py:121` · `test_transient_provider_failure_does_not_poison_dedup_cache` (lab-notes ghi tên cũ `test_transient_manual_entry_not_poisoned_and_succeeds_on_retry`, tên này không còn trong code).

**H6/H8 — Outbox kẹt `PROCESSING` (High).** Phần DB của lỗi này là predicate của `idx_erp_outbox_pending` phải chứa `PROCESSING` (`006:9-11`) để query thu hồi lease dùng được index. Logic lease nằm ở module ERP.

**H7 — Hai hóa đơn đồng thời cùng PO đều MATCHED (High).** Phần DB là lựa chọn `FOR NO KEY UPDATE` (mục 4.7). Test: `tests/integration/test_finance_ap_concurrency.py` (6 thread, đúng 1 MATCHED).

**H16 — Một file migration lỗi kéo theo rollback các file chạy thành công trước nó (Low).**
- Trước khi sửa: DB đã có `001`–`008`, thêm hai file mới `009_a.sql` (tạo bảng) và `010_b.sql` (có lỗi). Chạy `scripts/migrate.py`: `010` lỗi, runner thoát với exception, và `009` cũng biến mất: bảng không có, `schema_migrations` không có dòng `009`. Không sai dữ liệu, nhưng người vận hành tưởng `009` đã áp rồi.
- Nguyên nhân: câu `SELECT version FROM schema_migrations` mở transaction ngầm, nên từng `conn.transaction()` chỉ là savepoint bên trong một transaction lớn (mục 2).
- Cách sửa: `conn.commit()` sau khi đọc danh sách version (`scripts/migrate.py:118-121`, commit `4d51a23`).
- Test: `test_failed_migration_keeps_earlier_files_of_the_same_run` (`tests/integration/test_migrate_runner.py:21`). Test ghi hai file probe vào thư mục tạm `tmp_path`: `900_migrate_probe_ok.sql` tạo bảng `zz_migrate_probe`, `901_migrate_probe_bad.sql` chạy `SELECT 1 / 0`. Gọi `apply_migrations` thật trên DB test, đòi `DivisionByZero`, rồi kiểm `schema_migrations` chỉ có `900_...` và bảng probe tồn tại (`to_regclass`). Phần `finally` xóa bảng probe và hai dòng version, để DB test dùng chung không bị bẩn cho test sau. Test tự `skip` nếu không kết nối được Postgres.
- Kể khi phỏng vấn: *"Our migration runner looked like it used one transaction per file, but a SELECT before the loop had opened psycopg's implicit transaction, so each per-file block was only a savepoint and one failing file rolled back the earlier ones in the same run. I committed right after reading the applied versions and added a test with a good and a failing probe migration."*

**H4 — Tràn `NUMERIC(18,2)` (High).** Hóa đơn có tỷ giá rất nhỏ khiến `computed_subtotal` vượt 18 chữ số và DB trả lỗi, API thành 500. Cách sửa là kiểm cả 4 cột tiền bằng `fits_ledger_numeric_18_2` trước khi INSERT. Ràng buộc kiểu dữ liệu của DB vẫn là chốt cuối, nhưng lỗi phải được bắt ở app để trả 422 có ý nghĩa.

## 7. Thực hành tự làm

Làm trên nhánh nháp: `git switch -c scratch/db-practice`. Các bài dùng Postgres cần container: `docker compose up -d postgres` (cổng 5439). Integration test tự DROP/CREATE DB `finance_ai_lab_test` ở đầu mỗi phiên pytest, nên không ảnh hưởng DB dev `finance_ai_lab`.

**Bài 1 — Đọc `schema_migrations`.**
- Bắt đầu: đã chạy `.\.venv\Scripts\python.exe scripts\migrate.py` ít nhất một lần.
- Làm: `docker compose exec postgres psql -U finance_app -d finance_ai_lab -c "SELECT version, applied_at FROM schema_migrations ORDER BY version;"`
- Quan sát: có 8 dòng từ `001_init_finance` tới `008_approval_logs_immutable`. Nếu DB này từng được dựng tay, `001`/`002` có thể có `applied_at` *sau* `003` (vì chúng được backfill). Chạy lại `migrate.py` thì nhận `[migrate] Up to date (no pending migrations).`
- Tự trả lời: dòng `003` được ghi bởi ai, file SQL hay runner? (Cả hai cùng thử ghi; `ON CONFLICT DO NOTHING` giữ lại một dòng.)
- Khôi phục: không cần, bài này chỉ đọc.

**Bài 2 — Chạy 007 hai lần thì sao?**
- Làm trên DB test, không làm trên DB dev: sau khi đã chạy ít nhất một integration test để có `finance_ai_lab_test`, chạy lệnh PowerShell sau hai lần (PowerShell 5.1 không hỗ trợ toán tử `<`, nên dùng pipe):
  `Get-Content -Raw migrations/007_vn_invoice_identity.sql | docker compose exec -T postgres psql -U finance_app -d finance_ai_lab_test -v ON_ERROR_STOP=1`
- Dự đoán trước, rồi đối chiếu: lần nào cũng thành công. `ADD COLUMN IF NOT EXISTS` bỏ qua cột đã có (kèm NOTICE); hai CHECK bị `DROP ... IF EXISTS` rồi tạo lại; `DROP CONSTRAINT IF EXISTS uq_invoices_vendor_invoice_no` chỉ in NOTICE; `CREATE UNIQUE INDEX IF NOT EXISTS` bỏ qua; `INSERT ... ON CONFLICT DO NOTHING` không thêm dòng.
- Câu hỏi mở rộng: `IF NOT EXISTS` của index chỉ so **tên**. Nếu có index trùng tên nhưng định nghĩa khác thì chuyện gì xảy ra? (Index cũ được giữ nguyên, im lặng.) Đây là lý do không được sửa migration đã áp mà phải thêm file mới.
- Khôi phục: DB test được tạo lại ở phiên pytest kế tiếp.

**Bài 3 — Phá thử trigger 008.**
- Làm: trong `migrations/008_approval_logs_immutable.sql`, comment 2 khối `CREATE TRIGGER` (dòng 37–45), giữ nguyên phần tạo function.
- Chạy: `.\.venv\Scripts\python.exe -m pytest "tests/integration/test_postgres_repository.py::test_approval_logs_are_append_only_except_explicit_purge" -v`
- Quan sát: test fail ở khối `with blocked()` đầu tiên với thông báo kiểu `DID NOT RAISE <class 'psycopg.errors.RestrictViolation'>`. Vì DB test được dựng lại từ `migrations/` ở mỗi phiên, file vừa sửa có hiệu lực ngay.
- Điểm đáng chú ý: mỗi lệnh phá đều nằm trong `conn.transaction(force_rollback=True)`. Kể cả khi không có trigger, dữ liệu cũng không bị đổi, nên dòng `assert ... == before` không phát hiện được gì. Chính `pytest.raises` mới bắt được lỗi.
- Cảnh báo: **đừng** chạy `scripts/migrate.py` vào DB dev khi file đang bị sửa. Nếu DB dev chưa có `008`, runner sẽ ghi `008` là "đã áp" mà không có trigger, và khôi phục file sau đó cũng không làm runner chạy lại.
- Khôi phục: `git checkout -- migrations/008_approval_logs_immutable.sql`, chạy lại test để thấy pass.

**Bài 4 — Phá thử `COALESCE` của 007.**
- Làm: đổi index ở `007:29-35` thành cột trần `(vendor_tax_code, invoice_template_code, invoice_series, invoice_no)`.
- Chạy: `.\.venv\Scripts\python.exe -m pytest "tests/integration/test_finance_ap_persistence_api.py::test_invoice_without_vn_identity_still_dedupes_on_vendor_and_number" -v`
- Quan sát: test fail vì lần POST thứ hai trả 201 thay vì 409. Hai dòng `(MST, NULL, NULL, số)` không bị coi là trùng.
- Khôi phục: `git checkout -- migrations/007_vn_invoice_identity.sql`.

**Bài 5 — Phá thử bản sửa H16.**
- Làm: ở `scripts/migrate.py:121`, comment dòng `conn.commit()`.
- Chạy: `.\.venv\Scripts\python.exe -m pytest tests/integration/test_migrate_runner.py -v`
- Quan sát mong đợi (suy từ code và tài liệu psycopg, chưa chạy): test fail ở `assert versions == {OK_VERSION}` vì `versions` rỗng; file `900_...` bị rollback cùng file lỗi `901_...`. Phần `finally` của test vẫn dọn dẹp, nên DB test không bị bẩn.
- Câu hỏi thêm: vì sao các test integration khác vẫn xanh khi bỏ `conn.commit()`? (Gợi ý: `recreate_test_database` chạy 8 file đều đúng, không file nào lỗi, nên transaction lớn vẫn commit trọn ở cuối.)
- Khôi phục: `git checkout -- scripts/migrate.py`.

## 8. Câu hỏi tự kiểm

1. Một transaction chạy `SET LOCAL finance_ai_lab.allow_audit_purge = 'on'` rồi `UPDATE approval_logs SET note = 'x'`. Kết quả là gì?
   A. Thành công vì đã bật cờ purge. B. Bị chặn với SQLSTATE 23001. C. Thành công nhưng ghi thêm một dòng log mới. D. Bị chặn vì `SET LOCAL` không chạy được trong trigger.
   <details><summary>Đáp án</summary>B. Cờ purge chỉ mở cho DELETE/TRUNCATE (`008:23-29`); UPDATE luôn rơi xuống `RAISE EXCEPTION`. Nhầm lẫn hay gặp là coi cờ purge như "chế độ admin" mở mọi thứ. Thiết kế cố ý: được phép xóa theo chính sách lưu trữ, không bao giờ được viết lại. Test kiểm đúng trường hợp này ở khối thứ hai của `test_approval_logs_are_append_only_except_explicit_purge`.</details>

2. Vì sao `create_invoice_matched_atomic` khóa PO bằng `FOR NO KEY UPDATE` mà không dùng `FOR UPDATE`?
   <details><summary>Đáp án</summary>Cả hai đều xếp hàng các hóa đơn cùng PO, vì `FOR NO KEY UPDATE` xung đột với chính nó. Khác biệt nằm ở `FOR KEY SHARE`, khóa mà PostgreSQL tự lấy trên dòng cha khi INSERT dòng con có FK (ví dụ thêm GRN vào PO). `FOR UPDATE` chặn `FOR KEY SHARE`, còn `FOR NO KEY UPDATE` thì không. Dùng `FOR UPDATE` thì kho phải chờ mỗi lần nhập GRN vào PO đang có hóa đơn được xử lý. Nhầm lẫn thường gặp là nghĩ "NO KEY" nghĩa là khóa yếu hơn nên không chặn được hóa đơn khác.</details>

3. Bỏ `COALESCE` trong `uq_invoices_vendor_template_series_no` thì trường hợp nào bị hỏng: hóa đơn VN đủ định danh, hay hóa đơn không có định danh VN?
   <details><summary>Đáp án</summary>Hóa đơn không có định danh VN (mẫu số/ký hiệu là `NULL`). Unique index mặc định coi các `NULL` là khác nhau, nên hai hóa đơn trùng MST + số mà đều thiếu ký hiệu sẽ cùng lọt. Hóa đơn VN đủ định danh không bị ảnh hưởng. Một số người nghĩ ngược lại vì `COALESCE` "trông như" xử lý dữ liệu VN.</details>

4. `claim_pending_batch` dùng `SKIP LOCKED`. Nếu bỏ `SKIP LOCKED` nhưng giữ `FOR UPDATE`, hệ thống có gửi trùng ERP không?
   <details><summary>Đáp án</summary>Không gửi trùng, vì worker thứ hai vẫn phải chờ khóa. Sau khi worker đầu commit, dòng đã thành `PROCESSING` với `next_retry_at` ở tương lai, nên khi được đánh giá lại nó không còn thỏa `next_retry_at <= NOW()` và không bị claim lần hai. Cái mất đi là thông lượng: các worker đứng xếp hàng sau nhau thay vì mỗi worker lấy một lô khác, và nếu chờ quá `lock_timeout` thì nhận lỗi. `SKIP LOCKED` là để tăng song song, còn tính đúng đến từ khóa dòng và lease.</details>

5. Đồng nghiệp đề xuất sửa trực tiếp `006_performance_indexes.sql` để thêm một index mới, vì "file đó vốn là file index". Bạn trả lời thế nào?
   <details><summary>Đáp án</summary>Không nên. Mọi DB đã ghi `006_performance_indexes` trong `schema_migrations` sẽ không bao giờ chạy lại file, nên index mới chỉ xuất hiện trên DB dựng mới. Kết quả là dev, CI và production lệch schema mà không ai biết, vì runner không có checksum. Cách đúng là tạo `009_...sql`.</details>

6. Trong lab, role `finance_app` có thể vượt qua trigger 008 không? Ở production cần làm gì thêm?
   <details><summary>Đáp án</summary>Có. `finance_app` là superuser và là chủ bảng, nên có thể `DROP TRIGGER`, `ALTER TABLE ... DISABLE TRIGGER`, hoặc đơn giản tự `SET LOCAL` cờ purge rồi DELETE (biến tùy biến thì role nào cũng đặt được). Production cần role app chỉ có `SELECT, INSERT` trên `approval_logs` và tách role chủ bảng/migration khỏi role app. Trigger chỉ là lớp chống bug.</details>

## 9. Còn mở / giới hạn

- **Đã đóng ở commit `4d51a23`:** transaction của runner (H16, mục 6). Bản sửa chọn `conn.commit()` thay vì bật `autocommit=True`; cả hai cách đều cho mỗi `transaction()` là transaction thật. Điểm cần nhớ: nếu sau này ai thêm một câu lệnh chạy ngoài khối `transaction()` vào giữa vòng lặp, transaction ngầm sẽ quay lại; test `test_migrate_runner.py` sẽ bắt được trường hợp đó.
- **`chk_invoices_sod` chưa có test chạm trực tiếp tới CHECK**: `test_approve_enforces_db_sod_optimistic_lock_and_writes_outbox` bị chặn ở tầng Python (`ForbiddenActionError`) trước khi tới UPDATE, nên CHECK trong DB chưa được chứng minh bằng test.
- **Không có index trên `invoices.po_number`** (static-source, chưa EXPLAIN): `_po_summary_on` cộng dồn hóa đơn theo `po_number` trong lúc giữ khóa PO. Khi bảng `invoices` lớn, câu này có thể quét toàn bảng và kéo dài thời gian giữ khóa, làm các request cùng PO dễ chạm `lock_timeout` 3 s. Đây là rủi ro hiệu năng chưa đo, chưa phải lỗi đã xác nhận.
- `scripts/migrate.py` mới có một test riêng (`tests/integration/test_migrate_runner.py`, chỉ kiểm commit từng file). Backfill, thứ tự theo tên file và việc bỏ BOM vẫn chỉ được chạy gián tiếp qua `tests/db_support.py · recreate_test_database`. Mapping `LockNotAvailable` → 409 `DB_LOCK_TIMEOUT` cũng chưa có test (đã có test cho `statement_timeout` → 503 ở `tests/integration/test_erp_integration_api.py:637`).
- Runner không có checksum, down-migration hay khóa chống hai tiến trình migrate chạy cùng lúc (ví dụ advisory lock).

## 10. Nhật ký thay đổi module

| Ngày | Commit | Thay đổi |
|---|---|---|
| 2026-12-10 | `8fbefc7` | Bản đầu: migration `001`–`006`, `scripts/migrate.py` có backfill |
| 2026-12-11 | `69d1e78` | `FOR NO KEY UPDATE` trên PO trong `create_invoice_matched_atomic` (H7) |
| 2026-12-11 | `ba0601a` | Lease outbox `PROCESSING` hết hạn ở lần thử cuối chuyển `FAILED` (H8) |
| 2026-12-11 | `540434b` | Migration `008`: trigger append-only `approval_logs` (H11) |
| 2026-12-11 | `d2bdf18` | Migration `007`: định danh hóa đơn VN mẫu số + ký hiệu + số (H9) |
| 2026-12-11 | `4d51a23` | H16: `scripts/migrate.py` commit sau khi đọc version, mỗi file một transaction thật; test `test_migrate_runner.py` |
| 2026-12-11 | — | Tạo tài liệu học này (chưa commit) |
| 2026-12-12 | `49dda0a` | Migration `011`: `ai_extractions.estimated_cost_usd` bỏ NOT NULL để lưu cost unknown cho model chưa có bảng giá (CHECK `>= 0` vẫn đúng với NULL, `SUM` bỏ qua NULL) |
