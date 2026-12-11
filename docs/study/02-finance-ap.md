# 02 · finance_ap: tính tiền hóa đơn, đối chiếu PO–GRN–Invoice, chống trùng và duyệt

Phạm vi: `src/finance_ai_lab/modules/finance_ap/` (`router.py`, `schemas.py`, `service.py`, `repository.py`) cùng các migration mà module này dựa vào (`001`, `007`, `008`). Số dòng trích dẫn khớp commit `17b190b`.

## 1. Module này giải quyết bài toán gì

Một nhà máy kết cấu thép đặt mua 12 tấn thép, tổng 1000 USD (PO `PO-PEB-2026-001`). Kho đã nhận đủ hàng và lập phiếu nhập kho (GRN). Nhà cung cấp gửi hóa đơn thứ nhất 600 USD, vài ngày sau gửi tiếp hóa đơn 600 USD với số khác. Nếu hệ thống chỉ so từng hóa đơn với PO thì cả hai đều "khớp", và công ty trả 1200 USD cho lô hàng 1000 USD. Bây giờ thêm hai tình huống nữa: n8n chạy nhiều worker nên hai hóa đơn có thể tới **cùng một lúc**; và cùng một tờ hóa đơn có thể được quét hai lần, lần đầu AI không đọc được ký hiệu.

`finance_ap` là lớp quyết định một hóa đơn có được đi tiếp hay phải dừng lại cho kế toán xem. Nó làm năm việc:

1. Tính lại tiền bằng `Decimal` (tạm tính, chiết khấu, VAT, tổng, quy đổi VND) và so với số nhà cung cấp khai.
2. Đối chiếu 3 chiều **lũy kế**: hóa đơn này cộng các hóa đơn trước trên cùng PO, so với PO (đặt bao nhiêu) và GRN (đã nhận bao nhiêu).
3. Ghi hóa đơn đúng một lần dù client gửi lại (Idempotency-Key) và dù nhiều request song song (khóa dòng PO).
4. Chống trùng hóa đơn điện tử Việt Nam theo mẫu số + ký hiệu + số.
5. Cho người khác người tạo duyệt (SoD), chặn ghi đè khi hai người thao tác cùng lúc (optimistic lock), và ghi audit + outbox ERP trong cùng một transaction.

Ví von: PO là hạn mức thẻ tín dụng của một đơn hàng, GRN là số tiền hàng thực sự đã giao, mỗi hóa đơn là một lần quẹt. Ngân hàng phải trừ dồn các lần quẹt trước, và hai lần quẹt cùng giây không được cùng nhìn thấy "hạn mức còn nguyên".

## 2. Luồng chạy của `POST /api/v1/finance-ap/invoices`

```mermaid
sequenceDiagram
    participant C as Client n8n hoặc Portal
    participant R as router.create_invoice
    participant S as FinanceAPService.submit_invoice
    participant Repo as PostgresInvoiceRepository
    participant DB as PostgreSQL
    C->>R: JSON + Idempotency-Key + API key
    R->>S: payload đã qua Pydantic, actor từ API key
    S->>Repo: get_by_idempotency_key
    alt key đã có
        S-->>R: hash khớp thì trả bản cũ, lệch thì 409
    end
    S->>S: validate_invoice_math và chặn NUMERIC 18,2
    S->>Repo: create_invoice_matched_atomic với callback decide
    Repo->>DB: BEGIN, khóa dòng PO FOR NO KEY UPDATE
    Repo->>DB: CTE tổng hợp PO, GRN, đã billed
    Repo->>DB: tìm hóa đơn có thể trùng
    Repo->>S: decide(po, possible_duplicate_ids)
    S-->>Repo: CreateInvoiceData với match_status và status
    Repo->>DB: INSERT invoices ON CONFLICT idempotency_key DO NOTHING
    Repo->>DB: INSERT approval_logs SUBMITTED, rồi COMMIT
    R-->>C: 201, hoặc 200 kèm X-Idempotency-Replayed
```

Đọc theo thứ tự request thực sự đi qua code:

1. **Router** (`router.py:90-114`) bắt buộc header `Idempotency-Key` dài 8–128 ký tự (`router.py:101`) và chỉ cho MAKER, CHECKER, ADMIN, N8N_BOT nộp (`router.py:48-51`). Danh tính `actor` lấy từ API key ở `core`, không lấy từ body.
2. **Schemas** chạy trước khi vào service: chuẩn hóa mã số thuế, viết hoa ký hiệu, bắt buộc tỷ giá với ngoại tệ, kiểm số lẻ theo loại tiền (`schemas.py:60-87`, `schemas.py:127-144`).
3. **Fast path idempotency** (`service.py:253-261`): nếu key đã tồn tại thì trả luôn, không đụng tới PO hay GRN.
4. **Tính tiền** (`service.py:263`) và chặn tràn cột `NUMERIC(18,2)` cho 4 cột tiền (`service.py:265-277`), trả 422 trước khi chạm DB.
5. **Một transaction duy nhất** trong repository (`repository.py:629-640`): khóa PO, đọc lũy kế, tìm hóa đơn nghi trùng, gọi `decide` của service để quyết định trạng thái, rồi INSERT hóa đơn và audit log.
6. Router đổi status code: `created=False` nghĩa là replay, trả 200 và header `X-Idempotency-Replayed: true` (`router.py:111-113`).

Vòng đời trạng thái hóa đơn (cột `status`, CHECK ở `migrations/001_init_finance.sql:86-88`):

```mermaid
stateDiagram-v2
    [*] --> AUTO_VALIDATED: toán đúng, MATCHED, không nghi trùng
    [*] --> NEEDS_FINANCE_REVIEW: còn lại mọi trường hợp
    AUTO_VALIDATED --> APPROVED: CHECKER hoặc ADMIN khác người tạo
    NEEDS_FINANCE_REVIEW --> APPROVED: CHECKER hoặc ADMIN khác người tạo
    AUTO_VALIDATED --> REJECTED
    NEEDS_FINANCE_REVIEW --> REJECTED
    APPROVED --> POSTED_TO_ERP: worker erp_integration
```

Điểm hay bị hiểu nhầm: `AUTO_VALIDATED` **không** phải là tự duyệt. Nó chỉ có nghĩa "máy kiểm không thấy vấn đề", vẫn cần một CHECKER bấm duyệt. `APPROVABLE_STATUSES` ở `repository.py:189` chứa cả hai trạng thái chờ. `POSTED_TO_ERP` do module `erp_integration` đặt (`erp_integration/repository.py:227`), không phải `finance_ap`.

## 3. Bản đồ code

| Thứ tự đọc | File · hàm | Vai trò |
|---|---|---|
| 1 | `schemas.py` · `InvoiceValidateRequest`, `InvoiceCreateRequest` (`:45-144`) | Hợp đồng đầu vào: giới hạn chữ số, chuẩn hóa MST/ký hiệu, luật tỷ giá |
| 2 | `service.py` · `validate_invoice_math` (`:159-222`) | Toán hóa đơn bằng `Decimal`, trả danh sách chênh lệch |
| 3 | `service.py` · `submit_invoice` + `decide` (`:241-358`) | Idempotency fast path, chặn tràn, luật quyết định trạng thái. Hàm băm request ở `:41-83` |
| 4 | `service.py` · `_evaluate_three_way_match` (`:86-145`) | So lũy kế với PO và GRN (tiền và số lượng) |
| 5 | `repository.py` · `create_invoice_matched_atomic` (`:607-640`) | Transaction + khóa PO, nơi gọi `decide` |
| 6 | `repository.py` · `_po_summary_on` (`:474-555`) | Bốn CTE tổng hợp PO, GRN, tiền và số lượng đã billed |
| 7 | `repository.py` · `_insert_invoice_with_audit` (`:376-461`) | INSERT idempotent, map lỗi unique/FK thành 409/404, ghi `SUBMITTED` |
| 8 | `repository.py` · `_POSSIBLE_DUPLICATES_SQL` (`:322-352`) | Tìm hóa đơn cùng MST + số mà định danh VN thiếu một phía |
| 9 | `repository.py` · `_load_modifiable_invoice`, `approve_invoice_atomic`, `reject_invoice_atomic` (`:244-285`, `:642-773`) | SoD, optimistic lock, audit log, outbox |
| 10 | `router.py` | Gắn role cho từng endpoint, factory `build_finance_ap_service` (`:37-38`) |

Nên đọc service trước repository: service chứa luật nghiệp vụ, repository chỉ lo "đọc đúng dữ liệu dưới đúng khóa". Đọc xong `decide` rồi mới đọc `create_invoice_matched_atomic` sẽ thấy rõ vì sao callback được truyền xuống.

## 4. Các khái niệm cốt lõi

### 4.1 Toán hóa đơn bằng `Decimal` và quantum theo loại tiền

```python
# service.py:168-183
with localcontext(MONEY_CONTEXT):
    computed_subtotal = round_money(sum((round_money(item.quantity * item.unit_price, quantum)
                                         for item in payload.line_items), Decimal("0")), quantum)
    discount = round_money(payload.discount_amount, quantum)
    taxable_amount = round_money(max(computed_subtotal - discount, Decimal("0")), quantum)
    computed_vat = round_money(taxable_amount * payload.vat_rate, quantum)
    computed_total = round_money(taxable_amount + computed_vat, quantum)
    base_total_vnd = round_money(computed_total * payload.exchange_rate, vnd_quantum)
```
(trích rút gọn, giữ nguyên công thức)

Cách đọc:

- **Làm tròn từng dòng rồi cộng** giống cách hóa đơn giấy in từng dòng thành tiền. Làm tròn một lần ở cuối có thể lệch tối đa nửa đơn vị mỗi dòng so với số nhà cung cấp in.
- **VAT tính trên số sau chiết khấu** (`taxable_amount`), còn `declared_subtotal` được so với tạm tính **trước** chiết khấu. Unit test minh họa: 2×350 + 10×30 = 1000 USD, chiết khấu 100, VAT 8% trên 900 = 72, tổng 972, quy đổi 972 × 25450 = 24.737.400 VND (`tests/unit/test_finance_ap_service.py:17-50`).
- **`quantum` theo ISO 4217**: `currency_quantum` trả `1` cho VND và `0.01` cho USD/THB (`core/money.py:27-28`). Vì vậy `base_total_vnd` luôn là số đồng chẵn.
- **`MONEY_CONTEXT` precision 50, `ROUND_HALF_UP`** (`core/money.py:10`). Context mặc định của Python chỉ 28 chữ số; tích của hai số 18 chữ số có thể dài 36 chữ số, khi đó `quantize` ném `InvalidOperation` và request thành 500 (lỗi F4).
- Toán sai **không** làm request thất bại. Nó chỉ thêm chuỗi vào `discrepancies` và đẩy hóa đơn sang `NEEDS_FINANCE_REVIEW`. Đây là chủ ý: hóa đơn vẫn phải được lưu để kế toán xử lý.

Sau khi tính, `submit_invoice` chặn 4 cột tiền vượt `MAX_NUMERIC_18_2 = 9999999999999999.99` (`service.py:265-277`). Lý do: tỷ giá rất nhỏ có thể làm `computed_subtotal` tràn cột trong khi `base_total_vnd` vẫn vừa (lỗi H4).

### 4.2 Đối chiếu 3 chiều lũy kế và vì sao phải tách CTE

Luật ở `service.py:105-144`: lấy `already_billed + hóa đơn hiện tại`, rồi kiểm bốn điều: PO phải `OPEN`, đúng vendor, đúng loại tiền; lũy kế tiền không vượt `ordered_subtotal` của PO; lũy kế tiền không vượt `received_amount` của GRN; lũy kế số lượng không vượt `received_qty` của GRN. Tiền được so ở mức **trước VAT** (`taxable_amount`), khớp với cách PO và GRN ghi giá trị.

Dữ liệu lũy kế đến từ `_po_summary_on` (`repository.py:479-537`), gồm 4 CTE:

| CTE | Tổng hợp gì | Số dòng trả về |
|---|---|---|
| `target_po` | Dòng PO theo `po_number` | 0 hoặc 1 |
| `grn_agg` | `SUM(received_qty)`, `SUM(received_amount)` của mọi GRN | luôn 1 (aggregate không có GROUP BY) |
| `billed_amount_agg` | `SUM(GREATEST(computed_subtotal - discount_amount, 0))` các hóa đơn chưa `REJECTED` | luôn 1 |
| `billed_qty_agg` | `SUM(quantity)` sau khi bung `line_items` bằng `jsonb_array_elements` | luôn 1 |

Câu SELECT cuối `CROSS JOIN` bốn khối này, nên kết quả là 1×1×1×1 dòng. Nếu không có PO thì `target_po` rỗng và cả câu trả về 0 dòng, hàm trả `None`.

**Vì sao không JOIN thẳng tất cả rồi SUM?** Vì JOIN nhân dòng trước khi cộng (Cartesian product theo từng PO). Ví dụ lấy đúng dữ liệu của test H1: hóa đơn #1 có 600 USD (1 dòng hàng), hóa đơn #3 có 400 USD (2 dòng hàng). Nếu tính tiền đã billed trong cùng câu có `jsonb_array_elements`, hóa đơn #3 xuất hiện 2 lần nên tổng thành 600 + 400×2 = 1400 thay vì 1000. Tương tự, nếu PO có 2 phiếu GRN và JOIN với 2 hóa đơn thì `SUM(received_amount)` bị nhân đôi. Mỗi CTE tự gom về một dòng trước, nên không còn gì để nhân. Bước 5 của `test_cumulative_three_way_match_and_rejected_does_not_consume_budget` kiểm đúng điều này bằng chuỗi `previously_billed=1000.00` (`tests/integration/test_finance_ap_hardening.py:290-305`).

Hai chi tiết cần nhớ:

- Công thức `GREATEST(computed_subtotal - discount_amount, 0)` trong SQL phải khớp `max(computed_subtotal - discount, 0)` trong `validate_invoice_math`. Đổi một bên mà quên bên kia thì lũy kế lệch.
- Hóa đơn `REJECTED` không tiêu ngân sách PO (`WHERE inv.status <> 'REJECTED'`), còn hóa đơn đang chờ duyệt, kể cả `MISMATCH`, **vẫn** tiêu.

### 4.3 Một transaction, khóa dòng PO `FOR NO KEY UPDATE`

```python
# repository.py:629-640
with self._db.transaction() as conn:
    po = None
    if po_number is not None:
        conn.execute("SELECT id FROM purchase_orders WHERE po_number = %s FOR NO KEY UPDATE",
                     (po_number,))
        po = self._po_summary_on(conn, po_number)
    data = decide(po, _find_possible_duplicate_ids(conn, identity))
    return _insert_invoice_with_audit(conn, data, actor_role=actor_role, request_id=request_id)
```

Đây là mẫu **check-then-act** được gói trong khóa. Nếu "đọc lũy kế" và "INSERT" ở hai transaction khác nhau (code trước H7), sáu request song song đều đọc `already_billed = 0` rồi đều được `MATCHED`. Khi có khóa dòng PO, request thứ hai phải chờ request thứ nhất COMMIT mới lấy được khóa.

Vì sao request thứ hai thấy được hóa đơn vừa commit? PostgreSQL mặc định chạy `READ COMMITTED`: **mỗi câu lệnh** lấy snapshot mới. Câu tổng hợp CTE chạy **sau** khi khóa được cấp, nên snapshot của nó đã chứa hóa đơn của request trước. Ý này quan trọng: nếu đổi sang `REPEATABLE READ`, snapshot bị chốt ở câu đầu tiên của transaction (câu `set_config` trong `core/db.py:70-73`, chạy trước lúc chờ khóa), và lỗi quay lại dù vẫn có khóa.

**Vì sao `FOR NO KEY UPDATE` mà không phải `FOR UPDATE`?** Khi INSERT một dòng có khóa ngoại trỏ tới PO (`goods_receipts.po_id`, `invoices.po_number`), PostgreSQL kiểm FK bằng cách lấy khóa `FOR KEY SHARE` trên dòng PO. Bảng xung đột của PostgreSQL:

| Khóa đang giữ | `FOR KEY SHARE` (kiểm FK) có phải chờ không |
|---|---|
| `FOR UPDATE` | Có, phải chờ |
| `FOR NO KEY UPDATE` | Không |

`FOR UPDATE` là khóa mạnh nhất, dành cho trường hợp sẽ xóa dòng hoặc đổi cột khóa. Ở đây chỉ cần tuần tự hóa các lần nộp hóa đơn trên cùng PO, nên `FOR NO KEY UPDATE` là đủ: hai lần nộp vẫn chặn nhau (hai `FOR NO KEY UPDATE` xung đột với nhau), nhưng kho nhập GRN cho PO đó hoặc bất kỳ INSERT nào khác chỉ kiểm FK thì không phải xếp hàng sau transaction nộp hóa đơn.

Đánh đổi kèm theo: transaction có `lock_timeout` mặc định 3000 ms (`core/config.py:35`). Nếu hàng đợi trên một PO quá dài, request chờ quá hạn nhận `409 DB_LOCK_TIMEOUT` (`core/db.py:76-80`) và client phải thử lại. Hóa đơn không có PO (`NO_PO`) không khóa gì, vì không có ngân sách nào để bảo vệ.

### 4.4 Callback `decide`: luật ở service, khóa ở repository

Repository không biết "thế nào là MATCHED". Nó chỉ biết khóa, đọc, và gọi `decide(po, possible_duplicate_ids)` (`service.py:279-345`) **trong lúc vẫn giữ khóa**. Service trả về `CreateInvoiceData` đã có `match_status` và `status`. Luật chốt trạng thái nằm ở `service.py:313-319`:

```python
final_status = (AUTO_VALIDATED if math_res.is_valid_math and match_status == "MATCHED"
                and not possible_duplicate_ids else NEEDS_FINANCE_REVIEW)
```

Phương án khác là chuyển toàn bộ luật đối chiếu xuống SQL hoặc stored procedure. Cách đó cũng an toàn về đồng thời, nhưng luật tiền bạc bị tách khỏi Python, khó unit test và khó đọc. Callback giữ được cả hai: tính đúng nhờ khóa, luật vẫn đọc được trong service. Nhược điểm là service phải biết `decide` chạy trong transaction, nên không được gọi I/O chậm (HTTP, LLM) bên trong nó.

Nếu `decide` ném `NotFoundError` (PO không tồn tại, `service.py:289-293`) thì exception thoát khỏi `with transaction()` và mọi thứ rollback.

### 4.5 Idempotency-Key và `request_hash`

Idempotency key là "mã đơn hàng do client tự đặt": gửi lại cùng mã thì server trả kết quả cũ thay vì tạo bản mới. n8n retry sau timeout là trường hợp điển hình.

- `request_hash` là SHA-256 của payload sau khi Pydantic chuẩn hóa, dump JSON `sort_keys=True` và không khoảng trắng (`_hash_document`, `service.py:46-48`).
- Cùng key, cùng hash: trả bản cũ, `created=False`, router trả **200** + `X-Idempotency-Replayed: true`.
- Cùng key, khác hash: **409 `IDEMPOTENCY_PAYLOAD_MISMATCH`**. Không được âm thầm trả bản cũ, vì client đang tưởng mình gửi một hóa đơn khác.
- Có hai lớp kiểm. Fast path ở service (`service.py:253-261`) xử lý retry tuần tự mà không cần khóa PO. Lớp thứ hai là `ON CONFLICT (idempotency_key) DO NOTHING` (`repository.py:371`) cho hai request cùng key tới song song: request sau INSERT không ra dòng nào, đọc lại dòng đã có và so hash (`repository.py:431-447`).

**So số theo giá trị, không theo cách viết (H15).** `Decimal` nhớ cả số chữ số lẻ: `Decimal("1000")` và `Decimal("1000.00")` bằng nhau khi so `==`, nhưng `model_dump(mode="json")` xuất chúng thành hai chuỗi khác nhau `"1000"` và `"1000.00"`. Nếu băm thẳng chuỗi JSON, một lần retry chỉ đổi cách viết số sẽ bị coi là payload khác. Bản hiện tại dump ở `mode="python"` để giữ nguyên đối tượng `Decimal`, rồi đưa mọi `Decimal` về một dạng duy nhất trước khi băm:

```python
# service.py:64-67, 75-78
def _normalize_decimals(value):
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    ...
def _canonical_request_hash(payload):
    dumped = _normalize_decimals(payload.model_dump(mode="python"))
    return _hash_document(_without_unset_optional_fields(dumped))
```

Cách đọc: `normalize()` bỏ số 0 thừa ở cuối, nên `1000.00` thành `1E+3`; `format(..., "f")` viết lại ở dạng thập phân thường, nên ra `"1000"`. Vì vậy `"1000"`, `"1000.00"` và `"1E+3"` cho cùng một chuỗi, `"0.0800"` thành `"0.08"` (đã kiểm bằng lệnh Python cục bộ). Hàm đi đệ quy qua `dict` và `list`, nên đơn giá trong `line_items` cũng được chuẩn hóa. Giá trị `Enum` (ví dụ `currency`) được `_json_value` (`service.py:51-54`) đổi về `.value`; kiểu nào khác lạ thì ném `TypeError` thay vì băm một chuỗi không ổn định.

**Hash cũ vẫn được chấp nhận.** Các hóa đơn tạo trước commit `88ef06f` đã lưu `request_hash` tính theo cách cũ (băm thẳng `mode="json"`). Nếu chỉ so với hash mới, một lần retry hợp lệ của chính request cũ (đúng byte cũ, ví dụ `"1000.00"`) sẽ nhận 409, vì hash mới của nó là bản đã chuẩn hóa. Vì vậy fast path so với cả hai:

```python
# service.py:255-256
# Rows stored before amount normalization carry the legacy hash.
if existing.request_hash not in (request_hash, _legacy_request_hash(payload)):
```

`_legacy_request_hash` (`service.py:81-83`) tái tạo đúng công thức cũ. Đây là cùng kỹ thuật với `_HASH_OMIT_IF_NONE` bên dưới: đổi cách băm thì phải giữ cho dữ liệu đã lưu vẫn khớp. Phương án khác là chạy migration tính lại hash cho mọi dòng cũ, nhưng không làm được, vì DB không lưu payload gốc để băm lại. Hai giới hạn cần biết: dòng cũ vẫn nhạy cách viết số (retry phải gửi đúng định dạng cũ mới khớp hash cũ); và nhánh `ON CONFLICT` (`repository.py:442`) chỉ so hash mới, điều này đủ vì nhánh đó chỉ gặp khi hai request mới cùng key chạy song song, cả hai đều mang hash mới.

`_HASH_OMIT_IF_NONE` (`service.py:43`): hai field `invoice_template_code`, `invoice_series` được thêm sau khi ra mắt. Nếu cứ dump nguyên, mọi payload cũ giờ có thêm `"invoice_series": null`, hash đổi, và một lần retry hợp lệ của request gửi trước migration sẽ bị 409. Bỏ hai key này khi giá trị là `None` giữ hash cũ ổn định; khi có giá trị thì vẫn tính vào hash. Đây là kỹ thuật chung khi thêm field optional vào một payload đã được băm.

### 4.6 Định danh hóa đơn điện tử VN và cờ "possible duplicate"

Theo NĐ 123/2020 và TT 78/2021, một hóa đơn điện tử được xác định bởi MST người bán + **mẫu số** (`invoice_template_code`, một chữ số 1–9, `1` là hóa đơn GTGT) + **ký hiệu** (`invoice_series`, ví dụ `C26TAA`: C/K + 2 số năm + 3 chữ) + số hóa đơn. Số hóa đơn đánh lại theo từng ký hiệu, nên `C25TAA #123` và `C26TAA #123` là hai hóa đơn thật khác nhau (lỗi H9).

Migration `007_vn_invoice_identity.sql:29-35` tạo unique index:

```sql
ON invoices (vendor_tax_code, COALESCE(invoice_template_code, ''),
             COALESCE(invoice_series, ''), invoice_no);
```

Vì sao `COALESCE`? Trong unique index của PostgreSQL, hai giá trị `NULL` mặc định được coi là khác nhau. Không có `COALESCE`, hai hóa đơn nước ngoài cùng MST và số nhưng không có ký hiệu sẽ cùng lọt. Đổi `NULL` thành `''` giữ được luật cũ `(MST, số)` cho hóa đơn không có định danh VN. PostgreSQL 15+ có cú pháp `NULLS NOT DISTINCT` cho cùng mục đích; repo chọn index biểu thức. Vi phạm index này ném `UniqueViolation`, được đổi thành **409 `DUPLICATE_INVOICE`** (`repository.py:417-425`).

Nhưng chính `COALESCE` tạo lỗ hổng H10: lần quét đầu AI không đọc được ký hiệu (`'', ''`), lần sau đọc ra `('1', 'C26TAA')`. Hai bộ khóa khác nhau, index không chặn, và trước khi sửa cả hai đều `AUTO_VALIDATED`. Cách sửa là một kiểm tra **mềm** (`repository.py:325-337`):

- cùng MST + số, chưa `REJECTED`;
- với mẫu số và ký hiệu, từng cặp hoặc bằng nhau, hoặc một bên `NULL`;
- loại trừ trường hợp khớp hoàn toàn (đã để unique index xử lý).

Kết quả không chặn INSERT, chỉ thêm discrepancy `Possible duplicate of invoice #<id>` và ép `NEEDS_FINANCE_REVIEW` (`service.py:307-319`). Chọn "mềm" vì thiếu ký hiệu không chứng minh được là trùng; chặn cứng sẽ từ chối nhầm hóa đơn thật.

| Bản cũ (mẫu, ký hiệu) | Bản mới | Kết quả |
|---|---|---|
| `(NULL, NULL)` | `(NULL, NULL)` | 409 `DUPLICATE_INVOICE` (index) |
| `('1','C25TAA')` | `('1','C26TAA')` | Tạo bình thường, không cờ |
| `(NULL, NULL)` | `('1','C26TAA')` | Tạo, cờ possible duplicate, `NEEDS_FINANCE_REVIEW` |
| `('1','C26TAA')` | `('1','c26taa')` | Schema viết hoa thành `C26TAA`, 409 (index) |

**Khe hở đồng thời đã ghi nhận** (`repository.py:623-627`): truy vấn nghi trùng không được tuần tự hóa riêng. Hai request cùng MST + số, một có và một không có ký hiệu, gửi song song vào **hai PO khác nhau hoặc không PO** sẽ không cùng chờ một khóa, mỗi bên không thấy dòng chưa commit của bên kia, nên cả hai có thể `AUTO_VALIDATED`. Nếu cùng PO thì khóa PO đã tuần tự hóa chúng. Repo chấp nhận rủi ro này vì hiếm; trùng chính xác vẫn bị index chặn.

### 4.7 Duyệt, từ chối: SoD, optimistic lock, audit, outbox

`approve_invoice_atomic` (`repository.py:642-718`) chạy trong một transaction:

1. `_load_modifiable_invoice` (`repository.py:244-285`) đọc hóa đơn và kiểm theo thứ tự: không có thì 404; trạng thái không thuộc `APPROVABLE_STATUSES` thì 409 `INVALID_INVOICE_STATE`; người duyệt trùng `created_by` lưu **trong DB** (so sánh sau `strip().lower()`) thì 403 `SOD_VIOLATION`; `version` khác `expected_version` thì 409 `INVOICE_VERSION_CONFLICT`.
2. `UPDATE ... SET version = version + 1 WHERE id = %s AND version = %s AND status IN (...)` (`repository.py:663-677`). Không dòng nào bị cập nhật thì 409.
3. Ghi `approval_logs` hành động `APPROVED` kèm snapshot.
4. Ghi `erp_outbox` sự kiện `INVOICE_APPROVED_FOR_ERP` với key `erp-post-invoice-{id}`, `ON CONFLICT DO NOTHING` (`repository.py:705-717`).

**Optimistic lock** nghĩa là không khóa lúc người dùng mở màn hình, mà gửi kèm `version` đã thấy; lúc ghi, điều kiện `version = expected` chỉ đúng cho người tới trước. Vì sao bước 1 đã kiểm version mà bước 2 vẫn phải có `AND version = %s`? Bước 1 là SELECT không khóa. Hai CHECKER cùng gửi `expected_version=1` đều qua bước 1; UPDATE của người thứ hai chờ khóa dòng, và khi người thứ nhất commit, PostgreSQL ở `READ COMMITTED` đánh giá lại `WHERE` trên phiên bản dòng mới (`version=2`), không khớp, trả 0 dòng, thành 409. Bước 1 chỉ để trả mã lỗi rõ ràng; bước 2 mới là chốt chặn thật.

Test `test_concurrent_approvals_of_one_invoice_commit_exactly_once` (`tests/integration/test_postgres_repository.py:229`, commit `ef6bbe9`) dựng đúng tình huống này. Hai thread cùng gọi `approve_invoice_atomic(expected_version=1)` với hai CHECKER khác nhau. Test thay `_load_modifiable_invoice` bằng một hàm bọc: đọc xong thì chờ ở `threading.Barrier(2)`. Nhờ vậy cả hai thread chắc chắn đã qua bước 1 trước khi một thread nào chạy UPDATE, chứ không phụ thuộc may rủi lập lịch. Test đòi kết quả đúng là một `approved` và một `INVOICE_VERSION_CONFLICT`, đồng thời DB chỉ có 1 dòng `approval_logs` `APPROVED` và 1 dòng `erp_outbox`. Bỏ **cả hai** điều kiện `AND version = %s` và `AND status IN (...)` trong UPDATE thì cả hai thread đều cập nhật được (người sau chờ khóa dòng rồi ghi đè), có 2 dòng log `APPROVED`, và test đỏ. Bỏ **riêng** `AND version = %s` thì test vẫn xanh (suy từ code, chưa chạy): người thứ nhất đã đổi status sang `APPROVED`, nên khi UPDATE của người thứ hai được đánh giá lại, điều kiện `status IN (...)` loại dòng đó. Với các thao tác hiện có (duyệt, từ chối đều đổi status), hai điều kiện chồng lên nhau; `version` chỉ có vai trò riêng nếu sau này có thao tác tăng `version` mà vẫn giữ hóa đơn ở trạng thái chờ duyệt, ví dụ sửa số liệu hóa đơn.

**SoD hai lớp**: service kiểm ở bước 1, và DB có `CONSTRAINT chk_invoices_sod CHECK (approved_by IS NULL OR LOWER(TRIM(approved_by)) <> LOWER(TRIM(created_by)))` (`migrations/001_init_finance.sql:91-93`). Nếu sau này ai đó viết đường duyệt khác mà quên kiểm, DB vẫn từ chối. Role cũng bị giới hạn ở router: chỉ CHECKER, ADMIN được duyệt/từ chối (`router.py:52-55`), key n8n luôn là `N8N_BOT` nên nhận 403 `FORBIDDEN_ROLE`.

**Cùng transaction cho cả ba bản ghi** (invoice, audit, outbox) là cốt lõi của outbox pattern: không bao giờ có hóa đơn `APPROVED` mà thiếu sự kiện gửi ERP, hoặc ngược lại. Request duyệt không gọi ERP; worker ở `erp_integration` đọc outbox sau. Từ migration `008`, `approval_logs` chỉ cho INSERT (trigger chặn UPDATE/DELETE), nên audit không sửa lại được.

`reject_invoice_atomic` (`repository.py:720-773`) giống hệt nhưng không ghi outbox và **không** truyền `enforce_sod_actor_id`: người tạo có role CHECKER vẫn tự từ chối được hóa đơn của mình. Đây là quyết định có chủ ý, được ghi thành comment ở `repository.py:729-731` (commit `ef6bbe9`): SoD chỉ áp cho việc duyệt, theo PRD "CHECKER chỉ duyệt hóa đơn do người khác tạo". Từ chối không chuyển tiền đi đâu; hóa đơn rời hàng chờ thanh toán và thôi chiếm ngân sách PO, nên người tạo được phép rút lại hóa đơn của mình.

## 5. Quyết định thiết kế và đánh đổi

| Quyết định | Phương án khác | Vì sao chọn | Khi nào nên đổi |
|---|---|---|---|
| Khóa dòng PO (pessimistic) khi nộp | `SERIALIZABLE` + retry; advisory lock theo PO | Đơn giản, dễ giải thích, không cần vòng retry ở mọi caller | Khi một PO nhận rất nhiều hóa đơn/giây và `DB_LOCK_TIMEOUT` thường xuyên |
| Optimistic lock khi duyệt | Khóa dòng hóa đơn lúc mở màn hình | Người duyệt có thể mở màn hình hàng phút; khóa lâu sẽ chặn người khác | Hầu như không cần đổi |
| Luật trong service qua `decide` | Luật trong SQL/stored procedure | Unit test được, luật tiền nằm một chỗ | Nếu cần nhiều service khác dùng chung luật ngay trong DB |
| Chống trùng mềm khi thiếu định danh | Chặn cứng 409 | Thiếu ký hiệu không chứng minh là trùng | Khi AI đọc ký hiệu đủ tin cậy, hoặc có tra cứu cơ quan thuế |
| Hóa đơn chờ duyệt, kể cả `MISMATCH`, vẫn tiêu ngân sách PO | Chỉ tính hóa đơn `APPROVED` | Thiên về an toàn: thà đẩy hóa đơn sau sang review còn hơn cho lọt | Khi review chậm làm hóa đơn hợp lệ bị đẩy sang review quá nhiều |
| Hóa đơn `REJECTED` vẫn giữ chỗ trong unique index | Partial index loại `REJECTED` | Hóa đơn đã từ chối không được nộp lại với cùng định danh; nhà cung cấp phải phát hành hóa đơn thay thế | Nếu nghiệp vụ cho phép nộp lại sau khi sửa |

## 6. Lỗi đã sửa trong module này

| Id | Trước khi sửa (input → kết quả sai) | Nguyên nhân | Cách sửa | Test chứng minh |
|---|---|---|---|---|
| F2 | Hóa đơn 1080 USD không gửi `exchange_rate` có `base_total_vnd = 1080`, vẫn `AUTO_VALIDATED` | Tỷ giá mặc định 1 cho mọi loại tiền | Ngoại tệ bắt buộc gửi tỷ giá và khác 1, kiểm bằng `model_fields_set` (`schemas.py:72-76`) | `test_foreign_currency_without_exchange_rate_returns_422`, `test_foreign_currency_with_rate_one_returns_422` |
| F4 | `quantity: "1E+30"` gây `InvalidOperation`, trả 500 | Không giới hạn chữ số, context 28 chữ số | `max_digits=18`, tối đa 500 dòng, `MONEY_CONTEXT` precision 50 | `test_oversized_quantity_returns_422_not_500` |
| F5 | MST `1-2-3-4-5-6` hoặc chữ số Ả Rập được nhận, lách được khóa trùng bằng đổi format | `isdigit()` nhận mọi chữ số Unicode | Regex `[0-9]{10}(?:-?[0-9]{3})?` + chuẩn hóa một dạng (`schemas.py:13`, `:60-68`) | `test_malformed_tax_codes_return_422`, `test_tax_code_is_normalized_to_one_canonical_form` |
| I1 | Hóa đơn 1000,5 đồng vẫn `AUTO_VALIDATED` | Một quantum 0,01 cho mọi loại tiền | Quantum theo ISO 4217, số khai VND có phần lẻ trả 422 | `test_vnd_amounts_round_to_whole_dong`, `test_vnd_declared_amount_with_fraction_returns_422` |
| H1 | PO nhận 1000 USD, hai hóa đơn 600 USD khác số đều `MATCHED` | Chỉ so hóa đơn hiện tại với GRN | Cộng lũy kế hóa đơn chưa `REJECTED`, tách CTE tránh nhân dòng | `test_cumulative_three_way_match_and_rejected_does_not_consume_budget` (`test_finance_ap_hardening.py`) |
| H4 | Tỷ giá 0.000001, `computed_subtotal` 2e16 vượt cột, DB trả 500 | Chỉ chặn `base_total_vnd` | Chặn cả 4 cột tiền trước INSERT (`service.py:265-277`) | `test_computed_subtotal_overflow_with_tiny_exchange_rate_returns_422` |
| H5 | `ai_extraction/router.py` import thẳng `PostgresInvoiceRepository` | Ranh giới module chỉ ghi trên giấy | Factory `build_finance_ap_service` (`router.py:37-38`) + AST fitness test | `test_modules_do_not_import_other_module_repositories`, `test_module_services_do_not_import_web_frameworks` (`tests/unit/test_architecture_boundaries.py`) |
| H7 | 6 request song song, mỗi cái 60M trên PO 100M, hơn một cái `AUTO_VALIDATED` | Đọc lũy kế và INSERT tách rời dưới `READ COMMITTED` | Gộp vào một transaction, khóa PO `FOR NO KEY UPDATE`, luật qua `decide` | `test_concurrent_invoices_on_same_po_cannot_all_pass_three_way_match` (`test_finance_ap_concurrency.py`) |
| H9 | `C25TAA #123` và `C26TAA #123` cùng người bán: bản thứ hai bị 409 | Unique `(MST, số)` bỏ qua mẫu số và ký hiệu | Migration `007`: 2 cột + CHECK + unique index có `COALESCE` | `test_same_invoice_no_in_different_series_are_distinct_invoices` |
| H10 | Cùng hóa đơn quét 2 lần, lần đầu thiếu ký hiệu: 2 bản đều `AUTO_VALIDATED` | Index coi `NULL` là `''` nên thiếu và đủ không đụng nhau | Tìm nghi trùng trong transaction, ép `NEEDS_FINANCE_REVIEW` | `test_partial_vn_identity_is_flagged_as_possible_duplicate` (2 thứ tự), `test_distinct_vn_series_with_same_number_are_not_flagged` |
| H11 | `UPDATE approval_logs` từ app role chạy được | Migration 001 không có trigger | Migration `008` trigger append-only | `test_approval_logs_are_append_only_except_explicit_purge` (`test_postgres_repository.py`) |
| H15 | Lần đầu gửi `declared_subtotal: "1000"`, retry cùng Idempotency-Key gửi `"1000.00"` (cùng giá trị): 409 `IDEMPOTENCY_PAYLOAD_MISMATCH` thay vì replay 200 | `request_hash` băm chuỗi JSON giữ nguyên cách viết `Decimal` | Chuẩn hóa mọi `Decimal` trước khi băm (`format(value.normalize(), "f")`); replay chấp nhận thêm `_legacy_request_hash` cho dòng lưu trước khi sửa (commit `88ef06f`, mục 4.5) | `test_idempotency_replay_ignores_number_formatting`, `test_idempotency_replay_accepts_hash_stored_before_canonicalisation` (`tests/integration/test_finance_ap_persistence_api.py:474`, `:495`) |

Test của F2, F4, F5 (bản 422) và I1 (bản 422) nằm ở `tests/integration/test_regressions_day1_review.py`; `test_tax_code_is_normalized_to_one_canonical_form` và `test_vnd_amounts_round_to_whole_dong` nằm ở `tests/unit/test_money_and_settings.py`.

F1 (n8n tự khai CHECKER) và H3 (header dài/CRLF) sửa ở `core`, nhưng hệ quả rơi vào module này: F1 là lý do `ApproveActorDep` không bao giờ nhận `N8N_BOT`, H3 là lý do `request_id` ghi vào `approval_logs` luôn hợp lệ. Xem `01-core.md`.

Kể khi phỏng vấn (tiếng Anh, ngắn):

- **H1:** "Our 3-way match only compared the current invoice with the goods receipt, so two 600 USD invoices both matched a 1000 USD PO. I made the check cumulative over all non-rejected invoices on that PO, using separate CTEs so joining GRNs, invoices and line items could not multiply the sums. A regression test walks through match, overbill, reject, then refill the budget exactly."
- **H7:** "Under parallel n8n workers, six 60M invoices on a 100M PO could all auto-validate because each read a stale billed total. I moved the read, the decision and the insert into one transaction that locks the PO row with FOR NO KEY UPDATE, so FK checks from goods receipts are not blocked. A 6-thread test now asserts exactly one MATCHED, and it fails on the old code."
- **H9/H10:** "Vietnamese invoice numbers restart per series, so our unique key rejected real invoices. I added template and series to the key, then found during review that a rescan missing the series would slip past the index. Instead of a hard block I flag it as a possible duplicate and force finance review."
- **H15:** "Our idempotency check hashed the JSON as written, so a retry that sent 1000.00 instead of 1000 got a 409 payload mismatch. I normalized every Decimal before hashing, and because rows stored earlier carry the old hash, replays accept either hash. Two integration tests pin the formatting case and the legacy-row case."

## 7. Thực hành tự làm

Làm trên nhánh nháp: `git switch -c study/finance-ap`. Sau mỗi bài khôi phục bằng `git checkout -- <file>`.

Bài 2–4 là test integration: cần Postgres local cổng 5439 (`docker compose up -d postgres`). Phiên pytest có test integration sẽ tự DROP và tạo lại DB `finance_ai_lab_test` rồi chạy migration (`tests/conftest.py:10-20`, `tests/db_support.py:50-69`), nên không trỏ nó vào DB thật. Kết quả mong đợi ở bài 2–4 suy ra từ code và tên test, chưa chạy thật trong lúc viết tài liệu này.

**Bài 1 · Phá công thức VAT (unit test, không cần DB).**
- Bắt đầu: code gốc. Chạy `.venv/Scripts/python.exe -m pytest -p no:cacheprovider tests/unit/test_finance_ap_service.py -q`, thấy 2 test pass (đã chạy thật khi viết tài liệu).
- Việc làm: ở `service.py:181`, đổi `taxable_amount * payload.vat_rate` thành `computed_subtotal * payload.vat_rate` (tính VAT trước chiết khấu).
- Quan sát: `test_decimal_precision_with_discount_and_usd_conversion` fail vì `computed_vat` thành 80.00, khác 72.00 đã khai, nên `is_valid_math` là `False`.
- Rút ra: test này khóa thứ tự "chiết khấu trước, VAT sau". Khôi phục: `git checkout -- src/finance_ai_lab/modules/finance_ap/service.py`.

**Bài 2 · Bỏ khóa PO (H7).**
- Việc làm: ở `repository.py:633`, xóa ` FOR NO KEY UPDATE` khỏi chuỗi SQL.
- Chạy: `.venv/Scripts/python.exe -m pytest -p no:cacheprovider tests/integration/test_finance_ap_concurrency.py -q`.
- Quan sát mong đợi: assert `match_statuses.count("MATCHED") == 1` (`test_finance_ap_concurrency.py:137`) fail, số `MATCHED` lớn hơn 1. Đây là race nên có thể cần chạy vài lần; `threading.Barrier` làm 6 thread xuất phát cùng lúc để tăng khả năng lộ lỗi.
- Bài mở rộng: thay bằng `FOR UPDATE`. Test vẫn pass (vẫn tuần tự hóa), nhưng một INSERT GRN song song vào PO đó sẽ phải chờ. Tự giải thích vì sao test hiện tại không phân biệt được hai loại khóa.
- Khôi phục: `git checkout -- src/finance_ai_lab/modules/finance_ap/repository.py`.

**Bài 3 · Bỏ cờ possible duplicate (H10).**
- Việc làm: ở `service.py:317`, xóa dòng `and not possible_duplicate_ids`.
- Chạy: `.venv/Scripts/python.exe -m pytest -p no:cacheprovider tests/integration/test_finance_ap_persistence_api.py -q -k partial_vn_identity`.
- Quan sát mong đợi: cả hai tham số `no-series-then-series` và `series-then-no-series` fail ở `assert second["status"] == "NEEDS_FINANCE_REVIEW"`. Discrepancy "Possible duplicate" vẫn có, chỉ trạng thái sai. Điều này cho thấy test kiểm đúng hệ quả nghiệp vụ, không chỉ kiểm thông báo.
- Khôi phục như trên với `service.py`.

**Bài 4 · Bỏ điều kiện chốt trong UPDATE duyệt.**
- Việc làm, bước A: ở `repository.py:672`, xóa dòng `AND version = %s` và bỏ `expected_version` khỏi tuple tham số ở dòng 676. Chạy `.venv/Scripts/python.exe -m pytest -p no:cacheprovider tests/integration/test_finance_ap_persistence_api.py tests/integration/test_postgres_repository.py -q -k "approval_lifecycle or concurrent_approvals"`.
- Quan sát mong đợi ở bước A: cả hai test vẫn pass. `approval_lifecycle` pass vì `_load_modifiable_invoice` đã trả 409 cho `expected_version=99` trước khi tới UPDATE. `concurrent_approvals` pass vì điều kiện `status IN (...)` còn lại vẫn chặn người duyệt thứ hai (mục 4.7).
- Bước B: xóa thêm dòng `AND status IN ('AUTO_VALIDATED', 'NEEDS_FINANCE_REVIEW')` ở dòng 673. Chạy lại. Quan sát mong đợi: `test_concurrent_approvals_of_one_invoice_commit_exactly_once` đỏ ở `assert sorted(outcomes) == ["INVOICE_VERSION_CONFLICT", "approved"]` vì cả hai thread đều duyệt được. Trước commit `ef6bbe9` không có test nào bắt được bước B.
- Thử thêm (tự suy luận trước khi chạy): giữ nguyên SQL, chỉ comment dòng `barrier.wait(timeout=10)` trong test. Nếu thread đầu commit trước khi thread sau kịp đọc, thread sau bị bước 1 chặn với `INVALID_INVOICE_STATE` (status đã là `APPROVED`) và không bao giờ tới UPDATE. Hệ quả: test thành chập chờn ngay trên code đúng (kết quả không khớp `INVOICE_VERSION_CONFLICT`), và cũng không chắc bắt được bước B. Barrier làm cả hai thread chắc chắn đi tới UPDATE.
- Rút ra: đọc test để biết nó thật sự chứng minh điều gì, và barrier phải đặt **sau bước đọc** thì mới ép được cả hai thread cùng qua lớp kiểm mềm. Các kết quả ở bài này suy từ code, chưa chạy.
- Khôi phục: `git checkout -- src/finance_ai_lab/modules/finance_ap/repository.py tests/integration/test_postgres_repository.py`.

## 8. Câu hỏi tự kiểm

**Câu 1.** Vì sao khóa PO dùng `FOR NO KEY UPDATE` thay vì `FOR UPDATE`?
A. `FOR UPDATE` không tuần tự hóa được hai lần nộp hóa đơn.
B. `FOR UPDATE` xung đột với `FOR KEY SHARE` mà PostgreSQL lấy khi kiểm khóa ngoại, nên INSERT GRN vào PO đó sẽ phải chờ.
C. `FOR NO KEY UPDATE` cho phép transaction sau đọc số liệu cũ nên nhanh hơn.
D. `FOR UPDATE` chỉ có ở `SERIALIZABLE`.

<details><summary>Đáp án</summary>

B. Hai `FOR NO KEY UPDATE` vẫn chặn nhau nên việc nộp hóa đơn vẫn tuần tự. Khác biệt là chúng không chặn `FOR KEY SHARE` của việc kiểm FK. A sai: `FOR UPDATE` cũng tuần tự hóa, chỉ là chặn nhiều hơn cần thiết. C nhầm giữa khóa và snapshot: dữ liệu mới có được là nhờ `READ COMMITTED` lấy snapshot mới cho mỗi câu lệnh, không nhờ loại khóa.
</details>

**Câu 2.** Một đồng nghiệp đề xuất đặt transaction nộp hóa đơn sang `REPEATABLE READ` "cho chắc". Giữ nguyên khóa PO, lỗi H7 có quay lại không?

<details><summary>Đáp án</summary>

Có. Ở `REPEATABLE READ`, snapshot được chốt ở câu lệnh đầu tiên của transaction, tức câu `set_config` trong `core/db.py:70-73`, chạy trước lúc chờ khóa PO. Khi lấy được khóa, câu CTE vẫn dùng snapshot cũ, không thấy hóa đơn vừa commit, nên lại tính `already_billed` thiếu. Dòng PO chỉ bị khóa chứ không bị sửa nên PostgreSQL cũng không báo lỗi serialization. Nhầm lẫn thường gặp là nghĩ "isolation cao hơn luôn an toàn hơn"; ở đây cơ chế đúng dựa vào snapshot theo từng câu của `READ COMMITTED`.
</details>

**Câu 3.** PO có 2 phiếu GRN (600 và 400 USD) và đã có 2 hóa đơn chưa bị từ chối. Nếu viết một câu `JOIN purchase_orders, goods_receipts, invoices` rồi `SUM(grn.received_amount)`, kết quả là bao nhiêu?
A. 1000 B. 2000 C. 600 D. Tùy thứ tự JOIN

<details><summary>Đáp án</summary>

B. Mỗi GRN ghép với 2 hóa đơn nên có 4 dòng, mỗi GRN bị cộng 2 lần: (600+400)×2 = 2000. Đây là Cartesian product trong phạm vi một PO. Bốn CTE trong `_po_summary_on` gom từng nguồn về đúng một dòng trước khi `CROSS JOIN`, nên không có gì để nhân. D sai vì JOIN bên trong cho cùng tập dòng bất kể thứ tự.
</details>

**Câu 4.** n8n gửi lại đúng Idempotency-Key, payload giống hệt về giá trị nhưng lần này `declared_subtotal` là `"1000"` thay vì `"1000.00"`. Server trả gì?

<details><summary>Đáp án</summary>

Từ commit `88ef06f`: **200** kèm `X-Idempotency-Replayed: true` và đúng hóa đơn cũ. Hash mới chuẩn hóa mọi `Decimal` bằng `format(value.normalize(), "f")`, nên `"1000"` và `"1000.00"` cùng thành `"1000"` (test `test_idempotency_replay_ignores_number_formatting`). Trước commit đó, câu trả lời là 409 `IDEMPOTENCY_PAYLOAD_MISMATCH` (lỗi H15), vì hash băm thẳng chuỗi JSON mà Pydantic giữ nguyên số chữ số lẻ của `Decimal`. Ngoại lệ còn lại: nếu hóa đơn được tạo **trước** commit này, dòng đó lưu hash cũ, và chỉ retry gửi đúng cách viết cũ mới khớp; đổi cách viết số với dòng cũ vẫn bị 409. Nhầm lẫn hay gặp là nghĩ "đã chuẩn hóa thì mọi dòng đều so theo giá trị". `"c26taa"` và `"C26TAA"` cho cùng hash ở cả hai cách băm vì schema viết hoa trước khi băm.
</details>

**Câu 5.** Hóa đơn ở trạng thái `AUTO_VALIDATED`. Ba người lần lượt gọi `/approve`: (a) key n8n, (b) chính người tạo đăng nhập với role CHECKER, (c) một CHECKER khác nhưng gửi `expected_version=2` trong khi DB đang là 1. Mỗi người nhận mã gì, và hóa đơn đã được chi tiền chưa?

<details><summary>Đáp án</summary>

(a) 403 `FORBIDDEN_ROLE` ở router, vì key n8n luôn là `N8N_BOT`. (b) 403 `SOD_VIOLATION`, so với `created_by` lưu trong DB, không phân biệt hoa thường. (c) 409 `INVOICE_VERSION_CONFLICT`. Hóa đơn chưa được chi: `AUTO_VALIDATED` chỉ nghĩa là máy kiểm không thấy vấn đề, vẫn chờ người duyệt. Kể cả khi đã `APPROVED`, request duyệt chỉ ghi outbox; việc gửi ERP do worker làm sau.
</details>

**Câu 6.** Đang có hóa đơn `(MST X, mẫu NULL, ký hiệu NULL, số 123)` ở trạng thái `REJECTED`. Nộp lại đúng bộ đó thì sao? Nộp `(X, '1', 'C26TAA', 123)` thì sao?

<details><summary>Đáp án</summary>

Bộ giống hệt: 409 `DUPLICATE_INVOICE`, vì unique index không loại hóa đơn `REJECTED`. Bộ có ký hiệu: được tạo, và **không** bị cờ possible duplicate, vì truy vấn nghi trùng bỏ qua hóa đơn `REJECTED` (`repository.py:329`). Nhầm lẫn hay gặp là nghĩ hai cơ chế chống trùng dùng chung một tập dữ liệu; thật ra index cứng tính mọi trạng thái, còn kiểm tra mềm chỉ tính hóa đơn còn hiệu lực.
</details>

## 9. Còn mở / giới hạn

- **Khe hở đồng thời của kiểm tra nghi trùng** (`repository.py:623-627`): hai request cùng MST + số, một có một thiếu ký hiệu, khác PO hoặc không PO, gửi song song có thể cùng `AUTO_VALIDATED`. Hướng sửa (đề xuất, chưa làm): `pg_advisory_xact_lock` theo `hashtext(vendor_tax_code || invoice_no)` trước khi tìm nghi trùng.
- **Đã đóng:** hash nhạy định dạng số (H15, commit `88ef06f`); approve chưa có test đồng thời (commit `ef6bbe9`, mục 4.7); câu hỏi reject có cần SoD không (commit `ef6bbe9` ghi rõ là chủ ý, mục 4.7).
- **Dòng tạo trước `88ef06f` vẫn nhạy định dạng số**: chúng chỉ khớp qua `_legacy_request_hash`, tức phải gửi đúng cách viết cũ. Không sửa được vì DB không lưu payload gốc để tính lại hash.
- **`_HASH_OMIT_IF_NONE` chưa có regression test riêng**: `test_idempotency_fast_path_skips_po_lookup` tính hash bằng chính hàm hiện tại. Test hash cũ của H15 dùng payload không có mẫu số/ký hiệu, nên cũng không chứng minh được việc bỏ hai key `None`.
- **Điều kiện `AND version = %s` riêng lẻ vẫn chưa có test bắt được**: khi bỏ riêng nó, `status IN (...)` vẫn chặn race duyệt–duyệt (bài 4). Hiện không có thao tác nào tăng `version` mà giữ hóa đơn ở trạng thái chờ duyệt, nên đây chưa phải lỗi, chỉ là chốt chặn chưa được test riêng.
- **Đối chiếu theo tổng, không theo dòng hàng/SKU**; số lượng chỉ so với GRN, không so `ordered_qty` của PO.
- **`PARTIALLY_BILLED`** có trong CHECK của `purchase_orders` nhưng không code nào đặt; nếu có ai đặt tay, mọi hóa đơn trên PO đó thành `MISMATCH` vì luật yêu cầu `OPEN` (`service.py:93`).
- **Endpoint `/invoices/approval-check`** (Day 1) tin `created_by` từ payload (`schemas.py:109`); chỉ dùng minh họa, luồng thật dùng DB.
- **Lệch với lab-notes**: H1 ghi test `test_cumulative_three_way_match_blocks_overbilling_and_ignores_rejected`, code hiện tại tên là `test_cumulative_three_way_match_and_rejected_does_not_consume_budget`. H4 ghi "thêm `fits_ledger_numeric_18_2()` và kiểm ở finance_ap và ai_extraction", nhưng hàm này chỉ được định nghĩa ở `core/money.py:41` và chỉ được gọi trong `tests/unit/test_core_hardening.py`; `service.py:271-277` so trực tiếp `value > MAX_NUMERIC_18_2`. Hiệu quả tương đương vì schema đã chặn số âm. H5 ghi test `test_no_cross_module_repository_imports`, `test_service_layer_never_imports_fastapi`; tên hiện tại là `test_modules_do_not_import_other_module_repositories`, `test_module_services_do_not_import_web_frameworks`.

## 10. Nhật ký thay đổi module

Nguồn: `git log -- src/finance_ai_lab/modules/finance_ap/ migrations/` (chỉ đọc).

| Ngày | Commit | Thay đổi |
|---|---|---|
| 2026-12-10 | `8fbefc7` | Bản đầu: toán `Decimal`, đối chiếu 3 chiều lũy kế (H1 và các lỗi F/I đã nằm trong bản này), idempotency, SoD, optimistic lock, outbox |
| 2026-12-11 | `69d1e78` | H7: gộp đối chiếu + INSERT vào một transaction, khóa PO `FOR NO KEY UPDATE`, callback `decide` |
| 2026-12-11 | `d2bdf18` | H9: migration `007`, thêm mẫu số + ký hiệu vào định danh, `_HASH_OMIT_IF_NONE` |
| 2026-12-11 | `540434b` | H11: migration `008`, `approval_logs` chỉ cho INSERT |
| 2026-12-11 | `d423929` | H10: cờ possible duplicate khi định danh VN thiếu một phía, ép `NEEDS_FINANCE_REVIEW` |
| 2026-12-11 | `88ef06f` | H15: `request_hash` chuẩn hóa `Decimal`, replay chấp nhận thêm `_legacy_request_hash` |
| 2026-12-11 | `ef6bbe9` | Test 2 CHECKER duyệt đồng thời (barrier sau bước đọc); comment ghi SoD chỉ áp cho duyệt, không áp cho từ chối |
