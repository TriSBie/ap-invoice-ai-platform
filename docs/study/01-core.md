# 01 · `core/`: tầng dùng chung (cấu hình, danh tính, request, DB, tiền, lỗi)

> Phạm vi: `src/finance_ai_lab/core/` (`config.py`, `security.py`, `middleware.py`, `db.py`, `money.py`, `exceptions.py`) và `src/finance_ai_lab/main.py` (`create_app`).
> Viết theo code ở commit `f9cca8c` (nhánh `main`, 2026-12-11); số dòng trích dẫn sang `finance_ap/service.py` và `erp_integration/worker.py` đã cập nhật theo `17b190b`.

---

## 1. Module này giải quyết bài toán gì

Thử hình dung một ngày ở phòng kế toán phải trả (AP). Workflow n8n đọc hóa đơn từ email rồi gọi API để nộp. Cùng lúc đó, chị kế toán trưởng mở portal để duyệt hóa đơn. Mọi request đều đi qua cùng một app FastAPI, và có năm câu hỏi mà module nghiệp vụ nào cũng cần trả lời giống nhau:

1. **Ai đang gọi?** Nếu n8n chỉ cần gửi header `X-Actor-Role: CHECKER` là tự duyệt được hóa đơn, nguyên tắc tách bạch nhiệm vụ (SoD, Segregation of Duties: người tạo không được tự duyệt) mất tác dụng. Đây đúng là lỗi F1 đã từng xảy ra.
2. **Request này là request nào?** Khi kế toán báo "lúc 10h tôi bấm duyệt bị lỗi 500", đội vận hành cần một mã `X-Request-ID` để tìm đúng dòng log.
3. **Hai người cùng sửa một dòng thì sao?** Nếu kế toán A đang giữ khóa dòng hóa đơn, kế toán B không nên chờ vô hạn; B nên nhận `409` kèm lời nhắn "thử lại".
4. **Tiền làm tròn thế nào?** 1000,5 đồng không tồn tại trong thực tế, còn 0,1 + 0,2 bằng float thì ra `0.30000000000000004`.
5. **Lỗi trả về trông ra sao?** Portal, n8n và test cần một định dạng lỗi duy nhất để xử lý, và không được lộ stack trace hay câu SQL.

`core/` gom năm câu trả lời đó lại một chỗ để ba module `finance_ap`, `ai_extraction`, `erp_integration` dùng chung. Có thể ví `core/` như quầy lễ tân kiêm phòng kỹ thuật của một tòa nhà văn phòng: lễ tân kiểm thẻ ra vào và ghi sổ khách (security, middleware), phòng kỹ thuật lo điện nước dùng chung (DB pool, cấu hình). Các phòng ban (module) chỉ lo nghiệp vụ của mình và không được tự đục tường sang phòng bên cạnh (luật kiến trúc ở mục 6).

---

## 2. Luồng chạy của một request

```mermaid
flowchart TD
    A[Client: n8n hoặc Portal] --> B[ServerErrorMiddleware<br/>lớp ngoài cùng của Starlette]
    B --> C[RequestContextMiddleware<br/>gán X-Request-ID, đo latency, bắt lỗi chưa xử lý]
    C --> D[ExceptionMiddleware<br/>handler cho DomainError / HTTPException / 422]
    D --> E[Router của module]
    E --> F[Depends: get_settings<br/>bị override bằng Settings của create_app]
    F --> G[authenticate_client<br/>X-API-Key -> N8N hoặc PORTAL]
    G --> H[get_actor<br/>N8N -> svc-n8n/N8N_BOT; PORTAL -> đọc X-Actor-*]
    H --> I[require_roles<br/>kiểm RBAC theo endpoint]
    I --> J[Service: luật nghiệp vụ, tính tiền bằng money.py]
    J --> K[Repository: db.transaction]
    K --> L[set_config lock_timeout + statement_timeout<br/>chỉ trong transaction này]
    L --> M[(PostgreSQL)]
    M -- LockNotAvailable --> N[ConflictError 409 DB_LOCK_TIMEOUT]
    M -- QueryCanceled --> O[ServiceUnavailableError 503 DB_STATEMENT_TIMEOUT]
    N --> D
    O --> D
    D --> C
    C --> P[Response kèm X-Request-ID, X-Latency-Ms]
```

Đọc sơ đồ theo thứ tự request thật sự đi qua:

1. **Lúc khởi động**, `create_app` (`main.py:25`) dựng `Database` nếu có `DATABASE_URL` (`main.py:31-41`), gắn override cho `get_settings` (`main.py:62`), thêm middleware (`main.py:64`), đăng ký exception handler (`main.py:65`) rồi include ba router (`main.py:66-68`). Pool DB chỉ mở trong `lifespan` (`main.py:43-52`).
2. **Request vào**, `RequestContextMiddleware.dispatch` (`core/middleware.py:26`) kiểm `X-Request-ID`. Giá trị hợp lệ được giữ nguyên, giá trị sai bị thay bằng UUID4 (`core/middleware.py:16-20`). Kết quả lưu vào `request.state.request_id` để handler lỗi đọc lại.
3. **FastAPI giải dependency** của endpoint. Chuỗi `require_roles` → `get_actor` → `authenticate_client` → `get_settings` chạy trước khi vào thân hàm. Sai key trả 401, thiếu header actor trả 401, `X-Actor-Id` sai định dạng trả 400, role không hợp lệ hoặc không được phép trả 403.
4. **Service** chạy luật nghiệp vụ. Các phép tính tiền dùng `MONEY_CONTEXT` và `round_money` của `core/money.py`.
5. **Repository** mở `db.transaction()` (`core/db.py:64-85`). Câu lệnh đầu tiên đặt `lock_timeout` và `statement_timeout` cục bộ cho transaction. Nếu Postgres báo hết giờ chờ khóa hoặc hết giờ chạy câu lệnh, `db.py` đổi lỗi driver thành `DomainError` có mã HTTP.
6. **Lỗi nghiệp vụ** (`DomainError`) và `HTTPException` được handler trong `core/exceptions.py:60-102` đổi thành JSON `{"error": {...}, "request_id": ...}`.
7. **Lỗi lập trình** (ví dụ `RuntimeError`) không có handler riêng. Nó bay lên tới `RequestContextMiddleware`, bị bắt ở `core/middleware.py:37-40` và đổi thành 500 chung chung, vẫn giữ `X-Request-ID`.
8. **Trên đường ra**, middleware gắn `X-Request-ID` và `X-Latency-Ms` vào response (`core/middleware.py:43-44`) rồi ghi một dòng log có cấu trúc.

---

## 3. Bản đồ code

| File · hàm | Vai trò | Đọc khi nào |
|---|---|---|
| `main.py` · `create_app` | App factory: dựng DB, override settings, gắn middleware/handler/router | Đọc **đầu tiên** để thấy mọi mảnh ráp vào nhau ra sao |
| `core/config.py` · `Settings`, `get_settings` | Cấu hình có kiểu, fail-closed cho key, ràng buộc AI provider, giới hạn pool/timeout | Thứ hai |
| `core/security.py` · `authenticate_client`, `get_actor`, `require_roles` | Xác thực client bằng key, xác định actor, RBAC | Thứ ba, đọc kỹ nhất |
| `core/middleware.py` · `RequestContextMiddleware` | Request ID, latency log, lưới an toàn cho lỗi 500 | Thứ tư |
| `core/exceptions.py` · `DomainError` + handlers | Bộ lỗi miền và định dạng lỗi thống nhất | Đọc cùng middleware |
| `core/db.py` · `Database.transaction`, `require_database` | Pool psycopg, timeout theo transaction, map lỗi DB → 409/503 | Thứ năm |
| `core/money.py` · `round_money`, `currency_quantum`, `fits_currency` | Làm tròn tiền, số lẻ theo ISO 4217, giới hạn `NUMERIC(18,2)` | Cuối, rồi xem nơi dùng ở `finance_ap/service.py:164-183` |

Thứ tự đề xuất: `main.py` → `config.py` → `security.py` → `middleware.py` + `exceptions.py` → `db.py` → `money.py`. Lý do là đọc theo đúng thứ tự một request gặp chúng; `money.py` đứng cuối vì nó là thư viện thuần, không dính HTTP.

---

## 4. Các khái niệm cốt lõi

### 4.1 Settings fail-closed: thiếu key thì không cho khởi động

```python
# core/config.py:29-30
n8n_api_key: SecretStr = Field(min_length=32)
portal_api_key: SecretStr = Field(min_length=32)
```

Hai field này **không có giá trị mặc định**. `pydantic-settings` đọc biến môi trường `N8N_API_KEY`, `PORTAL_API_KEY` (hoặc file `.env`); thiếu một trong hai thì `Settings()` ném `ValidationError` và app không lên. "Fail-closed" nghĩa là khi cấu hình thiếu, hệ thống chọn đóng cửa thay vì chạy với giá trị mặc định nguy hiểm. Trước khi sửa (F3), mặc định là `dev-secret-key-change-me`, ai đọc repo cũng biết key này.

`SecretStr` làm giá trị bị che khi in ra (`repr` hiện `**********`), nên lỡ log cả object `Settings` thì key cũng không lộ. Muốn lấy giá trị thật phải gọi `.get_secret_value()` một cách tường minh, như ở `core/security.py:42`.

Validator chạy sau khi parse xong từng field (`core/config.py:55-69`) kiểm các ràng buộc liên trường:

- Hai key phải khác nhau (`:57-58`). Nếu trùng, key tự quyết định danh tính (mục 4.2) mất ý nghĩa vì mọi request đều khớp key n8n trước.
- `AI_PROVIDER=gemini` thì bắt buộc có `GEMINI_API_KEY`; `openai_compatible` thì bắt buộc có cả `AI_BASE_URL` (không rỗng sau khi strip) và `AI_API_KEY` (`:59-66`).
- `DB_POOL_MIN_SIZE <= DB_POOL_MAX_SIZE` (`:67-68`).

Các field AI (`:44-53`) đều có biên: `ai_timeout_seconds` 1–120 giây, `ai_max_file_bytes` 1 KB–10 MB, `ai_min_confidence` 0–1 kiểu `Decimal`. `ai_provider` là `Literal[...]`, gõ sai tên provider thì app không khởi động.

`database_url` thì ngược lại, được phép `None` (`:34`). Lý do: unit test và test hợp đồng API không cần Postgres. Endpoint cần DB sẽ gọi `require_database` (`core/db.py:88-94`) và trả `503 DATABASE_NOT_CONFIGURED`. Đây vẫn là fail-closed, chỉ dời thời điểm "đóng" từ lúc khởi động sang lúc gọi endpoint.

**`erp_outbox_max_attempts`** (`:9`, `:41`) đáng chú ý vì nó được hai tiến trình khác nhau đọc. API dispatch endpoint đọc qua `Settings` (`erp_integration/router.py:36`), còn ERP worker chạy độc lập và **không dựng `Settings`** vì worker không có API key. Để hai bên không lệch nhau, ràng buộc được tách thành kiểu dùng chung `ErpOutboxMaxAttempts = Annotated[int, Field(ge=1, le=50)]`; worker validate bằng `TypeAdapter(ErpOutboxMaxAttempts)` (`erp_integration/worker.py:92`) và lấy mặc định từ `Settings.model_fields[...]` (`worker.py:89`). Hai bên phải thống nhất vì lúc claim, dòng `PROCESSING` hết lease mà đã đạt số lần thử tối đa sẽ bị chuyển `FAILED` (xem H8). Nếu API dùng 5 còn worker dùng 3, hai bên đánh giá khác nhau về cùng một dòng outbox.

### 4.2 Key quyết định danh tính, không phải header

```python
# core/security.py:50-61
provided = (x_api_key or "").encode("utf-8")
is_n8n = _key_matches(provided, settings.n8n_api_key)
is_portal = _key_matches(provided, settings.portal_api_key)
if is_n8n:
    return ApiClient.N8N
if is_portal:
    return ApiClient.PORTAL
raise HTTPException(status_code=401, ...)
```

Đọc đoạn này theo ba ý:

- **Mỗi client một key.** Key không chỉ trả lời "có được vào không" mà còn trả lời "anh là ai": key n8n → `ApiClient.N8N`, key portal → `ApiClient.PORTAL`.
- **So sánh constant-time trên bytes.** `hmac.compare_digest` so sánh mất thời gian gần như nhau dù hai chuỗi khác nhau ở ký tự đầu hay ký tự cuối, nên kẻ tấn công không đo thời gian phản hồi để dò key từng ký tự được (timing attack). Hàm này nhận cả `str` lẫn `bytes`, nhưng với `str` chứa ký tự non-ASCII nó ném `TypeError: comparing strings with non-ASCII characters is not supported` (đã thử trên Python của repo). Starlette giải mã header theo latin-1, nên byte `0xE9` trở thành `"é"`. Bản cũ so sánh `str` nên request đó thành 500 (lỗi F6). Bản mới encode cả hai vế sang UTF-8 rồi so bytes (`core/security.py:40-42`).
- **Luôn tính cả hai phép so sánh** (`:52-53`) trước khi rẽ nhánh, để thời gian phản hồi không cho biết key gửi lên "gần giống" key nào.

Sau khi biết client, `get_actor` (`core/security.py:64-103`) quyết định actor:

```python
# core/security.py:73-74
if client is ApiClient.N8N:
    return ActorContext(actor_id=N8N_ACTOR_ID, role=ActorRole.N8N_BOT)
```

Với n8n, mọi header `X-Actor-*` bị **bỏ qua hoàn toàn**: n8n luôn là `svc-n8n` / `N8N_BOT`, và `N8N_BOT` không nằm trong danh sách role được duyệt hóa đơn. Test `test_n8n_client_ignores_actor_headers_even_if_malformed` (`tests/unit/test_core_hardening.py:237`) cố gửi `X-Actor-Id` chứa CRLF và role `CHECKER` cho client n8n, và kết quả vẫn là bot.

Với Portal, actor lấy từ header nhưng phải qua ba cửa:

1. Thiếu `X-Actor-Id` (sau khi bỏ khoảng trắng hai đầu) hoặc thiếu `X-Actor-Role` → `401 MISSING_ACTOR_HEADERS` (`:76-84`).
2. `X-Actor-Id` không khớp `^[A-Za-z0-9._:@-]{1,64}\Z` → `400 INVALID_ACTOR_ID` (`:85-92`). Giới hạn 64 ký tự khớp cột `created_by VARCHAR(64)` / `actor_id VARCHAR(64)` trong `migrations/001_init_finance.sql:71,109`; bộ ký tự hẹp chặn CRLF và ký tự điều khiển chui vào log.
3. Role phải thuộc `PORTAL_ROLES = {MAKER, CHECKER, ADMIN}` (`:27`, `:93-102`). Portal khai `N8N_BOT` cũng bị `403 INVALID_ACTOR_ROLE`, nên không ai mạo danh bot được.

Cuối cùng `require_roles(*allowed)` (`:106-120`) là một *dependency factory*: nó trả về một hàm `_checker` mà FastAPI gọi cho từng endpoint, ví dụ endpoint duyệt dùng `require_roles(ActorRole.CHECKER, ActorRole.ADMIN)` (`finance_ap/router.py:52-55`).

**Giới hạn hiện tại (quan trọng khi phỏng vấn):** danh tính người dùng Portal vẫn là **tự khai**. Ai có `PORTAL_API_KEY` đều tạo được hóa đơn với `X-Actor-Id: a` rồi duyệt với `X-Actor-Id: b`. Ràng buộc `created_by != approved_by` ở service và DB vẫn đúng, nhưng dữ liệu đưa vào nó không được kiểm chứng. Key portal còn nằm trong `sessionStorage` của trình duyệt. `docs/adr/002-portal-session-auth.md` đề xuất thay bằng session cookie `HttpOnly` ký HMAC, lấy actor từ bảng `portal_users`, chặn `X-Actor-*` với `400 ACTOR_HEADERS_NOT_ALLOWED`, thêm CSRF double-submit. ADR này đang ở trạng thái **Proposed, chưa triển khai**; code hiện tại vẫn đọc header.

### 4.3 Request ID và lưới an toàn 500

```python
# core/middleware.py:13, 16-20
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}\Z")

def _resolve_request_id(raw_request_id: str | None) -> str:
    if raw_request_id and REQUEST_ID_PATTERN.fullmatch(raw_request_id):
        return raw_request_id
    return str(uuid.uuid4())
```

Request ID do client gửi được **tái sử dụng** nếu an toàn, để n8n và API cùng log một mã cho một lần xử lý. Nếu giá trị dài quá 64 ký tự, có khoảng trắng, dấu `/`, `;` hay CRLF, middleware **không báo lỗi** mà âm thầm thay bằng UUID4. Chọn thay thế thay vì trả 400 là hợp lý, vì request ID chỉ phục vụ truy vết; từ chối cả request chỉ vì mã truy vết xấu là quá tay.

Về `\Z`: trong Python, `$` khớp cả trước dấu `\n` cuối chuỗi, còn `\Z` chỉ khớp ở đúng cuối chuỗi. Code dùng `fullmatch`, nên dù viết `$` thì `"req-1\n"` vẫn bị loại (đã thử: `re.fullmatch(r"^...{1,64}$", "req-1\n")` trả `None`). Chỉ khi vừa đổi sang `re.match` vừa dùng `$` thì `"req-1\n"` mới lọt. Viết cả `fullmatch` lẫn `\Z` là phòng thủ hai lớp; bài thực hành 2 cho bạn tự thấy điều này.

Phần bắt lỗi:

```python
# core/middleware.py:35-40
try:
    response = await call_next(request)
except Exception:
    logger.exception("Unhandled error request_id=%s", request_id)
    response = internal_error_response(request_id)
```

Starlette xếp middleware theo thứ tự: `ServerErrorMiddleware` (ngoài cùng) → middleware của người dùng → `ExceptionMiddleware` → router. Handler cho `Exception` đăng ký bằng `app.exception_handler(Exception)` thực chất chạy ở `ServerErrorMiddleware`, tức **bên ngoài** `RequestContextMiddleware`. Vì vậy trước khi sửa F4, response 500 đi ra mà không qua đoạn gắn header, và mất `X-Request-ID`. Sau khi sửa, middleware tự bắt lỗi nên response 500 vẫn có header. Handler `unhandled_exception_handler` (`core/exceptions.py:106-110`) vẫn được giữ cho lỗi phát sinh ngoài middleware, như comment ở `:104-105` giải thích.

`internal_error_response` (`core/exceptions.py:50-57`) chỉ trả `INTERNAL_SERVER_ERROR` và câu chung chung; chi tiết lỗi chỉ nằm trong log. Test `test_unhandled_error_keeps_request_id_header` kiểm cả hai: có header, và `"simulated bug"` không xuất hiện trong body.

### 4.4 Định dạng lỗi thống nhất và `DomainError`

Mọi lỗi trả ra có cùng hình:

```json
{"error": {"code": "FORBIDDEN_ROLE", "message": "..."}, "request_id": "req-123"}
```

Lỗi 422 thêm mảng `fields` với `loc` dạng `body.line_items.0.quantity` (`core/exceptions.py:84-102`). `DomainError` (`:10-17`) mang `code`, `message`, `http_status`; các lớp con `ForbiddenActionError` (403), `ConflictError` (409), `NotFoundError` (404), `ServiceUnavailableError` (503) chỉ cố định mã HTTP. Service ném `DomainError` thay vì `HTTPException`, nên service không phải biết mình đang chạy sau HTTP. Ví dụ `finance_ap/service.py:272-277` ném `DomainError(code="AMOUNT_EXCEEDS_LEDGER_LIMIT", http_status=422)`.

### 4.5 Transaction có timeout riêng

```python
# core/db.py:68-74
with self._pool.connection() as conn, conn.transaction():
    conn.execute(
        "SELECT set_config('lock_timeout', %s, true), "
        "set_config('statement_timeout', %s, true)",
        (f"{self._lock_timeout_ms}ms", f"{self._statement_timeout_ms}ms"),
    )
    yield conn
```

Có ba điểm cần hiểu:

- **`lock_timeout`** là thời gian tối đa một câu lệnh chờ lấy khóa (ví dụ khi `SELECT ... FOR UPDATE` đụng dòng người khác đang giữ). Hết giờ, Postgres báo SQLSTATE `55P03`, psycopg ném `LockNotAvailable`. **`statement_timeout`** là thời gian tối đa một câu lệnh được chạy; hết giờ thì báo `57014`, psycopg ném `QueryCanceled`.
- **`set_config(name, value, true)`**: tham số thứ ba `true` (is_local) tương đương `SET LOCAL`, tức giá trị chỉ sống tới khi transaction commit hoặc rollback. Điều này quan trọng với **connection pool**: connection được trả về pool và người khác mượn lại, nên dùng `SET` thường sẽ làm timeout "dính" sang request sau. Ngoài ra `SET` không nhận tham số bind (`%s`), còn `set_config` là hàm SQL nên truyền tham số được, tránh phải ghép chuỗi bằng f-string vào câu SQL.
- **Thứ tự `with`**: `conn.transaction()` nằm trong `try`. Khi lỗi xảy ra, block transaction rollback trước, rồi mới tới `except` đổi lỗi. Theo tài liệu psycopg 3, `pool.connection()` khi thoát sẽ commit nếu không lỗi và rollback nếu có lỗi, rồi trả connection về pool.

Map lỗi (`core/db.py:76-85`):

| Lỗi driver | Đổi thành | HTTP | Ý nghĩa cho client |
|---|---|---|---|
| `LockNotAvailable` | `ConflictError("DB_LOCK_TIMEOUT")` | 409 | Dòng đang bị người khác giữ, thử lại sau |
| `QueryCanceled` | `ServiceUnavailableError("DB_STATEMENT_TIMEOUT")` | 503 | DB đang chậm, thử lại sau |

Chọn 409 cho lock timeout vì đó là xung đột tranh chấp tài nguyên, không phải lỗi server. Chọn 503 cho statement timeout vì vấn đề nằm ở phía hạ tầng.

`connection()` (`:48-62`) dùng cho đọc, không bọc `transaction()` và không đặt `lock_timeout`; nó chỉ có `statement_timeout` ở cấp session, đặt qua tham số `options="-c statement_timeout=..."` khi pool tạo connection (`:38`).

Pool tạo với `open=False` (`:35`) và chỉ mở trong `lifespan` (`main.py:46-47`), nên import module hoặc dựng app trong test không tự kết nối DB.

### 4.6 Tiền: `Decimal`, `ROUND_HALF_UP`, số lẻ theo loại tiền

```python
# core/money.py:10, 27-33
MONEY_CONTEXT = Context(prec=50, rounding=ROUND_HALF_UP)

def currency_quantum(currency: Currency) -> Decimal:
    return Decimal(1).scaleb(-CURRENCY_MINOR_UNITS[currency])

def round_money(value: Decimal, quantum: Decimal = MONEY_QUANTUM) -> Decimal:
    return value.quantize(quantum, rounding=ROUND_HALF_UP, context=MONEY_CONTEXT)
```

- **Vì sao không dùng float:** `0.1 + 0.2` cho `0.30000000000000004`, và `Decimal(0.1)` để lộ giá trị nhị phân thật là `0.1000000000000000055511...`. `Decimal("0.1") + Decimal("0.2")` cho đúng `0.3`. Schema nhận tiền dưới dạng chuỗi/`Decimal` nên không bao giờ đi qua float.
- **`quantize(quantum)`** làm tròn về số chữ số lẻ của `quantum`. `currency_quantum(Currency.VND)` = `Decimal('1')` (0 số lẻ), `currency_quantum(Currency.USD)` = `Decimal('0.01')` (2 số lẻ), theo bảng ISO 4217 ở `:20-24`.
- **`ROUND_HALF_UP` thay vì mặc định:** context mặc định của Python dùng `ROUND_HALF_EVEN` (làm tròn kiểu ngân hàng, .5 về số chẵn gần nhất). Với `1000.5`, `HALF_EVEN` cho `1000`, `HALF_UP` cho `1001` (đã thử). Kế toán Việt Nam quen làm tròn nửa lên, nên code chọn tường minh.
- **`prec=50`:** context mặc định có độ chính xác 28 chữ số. Bản cũ nhận `quantity: "1E+30"`, khi `quantize` về `0.01` cần 33 chữ số nên ném `InvalidOperation` (đã thử: `Decimal('1E+30').quantize(Decimal('0.01'))` → `InvalidOperation`), dẫn tới 500. Bản mới giới hạn `max_digits=18` cho mọi field tiền (`finance_ap/schemas.py:41-57`), tối đa 500 dòng (`MAX_LINE_ITEMS`), và tính trong `localcontext(MONEY_CONTEXT)` (`finance_ap/service.py:168`), nên giá trị lớn nhất schema nhận được vẫn tính được.
- **`fits_currency`** (`:36-38`) trả `True` khi làm tròn không đổi giá trị. `Decimal("1000.00")` VND qua được vì bằng `1000`; `1000.5` VND thì không, và schema trả 422 (`finance_ap/schemas.py:78-83`).
- **`MAX_NUMERIC_18_2 = 9999999999999999.99`** (`:6`) là giá trị lớn nhất cột `NUMERIC(18,2)` chứa được (16 chữ số nguyên + 2 số lẻ). Service kiểm bốn cột tính toán trước khi INSERT để vượt giới hạn trả 422 thay vì 500 từ DB (H4).

### 4.7 App factory và override settings

```python
# main.py:30, 62
app_settings = settings or get_settings()
application.dependency_overrides[get_settings] = lambda: app_settings
```

`get_settings` có `@lru_cache` (`core/config.py:72-74`), nên trong production `Settings()` chỉ dựng một lần. Test truyền `Settings(_env_file=None, ...)` riêng (`tests/conftest.py:24-32`) để không phụ thuộc file `.env` trên máy. Dòng override bảo đảm mọi `Depends(get_settings)` trong app, ví dụ `SettingsDep` ở `core/security.py:37`, nhận đúng object test đã truyền, không phải object đọc từ môi trường. Chạy server bằng `uvicorn --factory finance_ai_lab.main:create_app` (README.md:54).

---

## 5. Quyết định thiết kế và đánh đổi

| Quyết định | Vì sao | Phương án khác | Khi nào nên đổi |
|---|---|---|---|
| API key riêng cho từng client, key quyết định role | Đơn giản, chặn được việc n8n tự nâng quyền (F1) | OAuth2 client credentials, mTLS | Khi có nhiều hơn vài client máy, hoặc cần xoay key không downtime |
| Portal tự khai `X-Actor-*` | Lab chưa có SSO | Session cookie ký HMAC (ADR-002), OIDC qua BFF | **Đã có đề xuất ADR-002**; bắt buộc đổi trước khi dùng thật vì SoD đang dựa vào dữ liệu tự khai |
| `DATABASE_URL` tùy chọn, fail-closed bằng 503 | Unit test không cần Postgres | Bắt buộc lúc khởi động | Khi deploy production nên bắt buộc để lỗi cấu hình lộ ra sớm |
| Timeout theo transaction bằng `set_config(..., true)` | An toàn với pool, có tham số bind | `SET LOCAL` (không bind được), timeout ở cấp role DB | Khi cần timeout khác nhau theo loại nghiệp vụ, thêm tham số cho `transaction()` |
| Lock timeout → 409, statement timeout → 503 | Client biết lỗi nào nên thử lại và vì sao | Trả 500 chung | Có thể thêm header `Retry-After` |
| Driver sync psycopg + `def` endpoint | FastAPI chạy `def` trong threadpool, code dễ đọc | `psycopg` async + `async def` | Khi số request đồng thời vượt kích thước threadpool / pool |
| `ROUND_HALF_UP`, `prec=50` | Đúng thói quen kế toán VN, không tràn context | `ROUND_HALF_EVEN` | Khi chuẩn kế toán của khách hàng quy định khác |
| Request ID xấu → thay UUID, không 400 | Truy vết không đáng làm hỏng request | Trả 400 | Ít khi cần đổi |
| `DomainError` thay vì `HTTPException` trong service | Service test được mà không cần HTTP | Ném `HTTPException` khắp nơi | Không nên đổi |

---

## 6. Vì sao có test ranh giới kiến trúc (`test_architecture_boundaries.py`)

Repo là **modular monolith**: một tiến trình, nhưng chia `core/` (hạ tầng dùng chung) và `modules/<context>/` (từng nghiệp vụ). Bên trong mỗi module, phụ thuộc đi một chiều:

```
router.py  →  schemas.py  →  service.py  →  repository.py  →  core/db.py
 (HTTP)        (hợp đồng)     (luật nghiệp vụ)   (SQL)
```

Router lo HTTP (header, status code, dependency), service lo luật nghiệp vụ, repository lo SQL. Luật này rất dễ bị phá vô tình: chỉ cần một dòng `from fastapi import HTTPException` trong service là luật nghiệp vụ dính vào web. Tài liệu kiến trúc không tự chặn được chuyện đó, nên lỗi H5 đã xảy ra: `ai_extraction/router.py` import thẳng `PostgresInvoiceRepository` của `finance_ap`.

`tests/unit/test_architecture_boundaries.py` dùng `ast` để đọc câu lệnh import trong từng file (kể cả import tương đối, được quy về tên đầy đủ ở `:28-42`) mà không cần chạy code. Có ba luật:

1. `test_module_services_do_not_import_web_frameworks` (`:46-61`): mọi `modules/*/service.py` không được import `fastapi` hay `starlette`. Nhờ vậy service gọi được từ worker, CLI hoặc unit test mà không cần app web. Ví dụ `tests/unit/test_money_and_settings.py:36` gọi thẳng `FinanceAPService().validate_invoice_math(...)`.
2. `test_core_never_imports_modules` (`:64-76`): `core/` không được import `finance_ai_lab.modules.*`. Đây là luật riêng cho tầng dùng chung: `core` nằm dưới đáy, ai cũng dùng nó; nếu `core` lại import một module, sẽ sinh vòng phụ thuộc, và đổi module nghiệp vụ có thể làm hỏng hạ tầng của module khác.
3. `test_modules_do_not_import_other_module_repositories` (`:79-104`): module A không được import `modules.B.repository`. Muốn dùng dữ liệu của B thì đi qua service/schemas hoặc factory của B, ví dụ `build_finance_ap_service(db)` ở `finance_ap/router.py:37-38`.

Cách đọc kết quả: khi test fail, message có dạng `src/.../service.py:3 imports forbidden web framework 'fastapi.status'`, chỉ thẳng file và dòng vi phạm.

**Giới hạn của test:** nó chỉ kiểm import **trực tiếp**. Service vẫn import `core.exceptions` (để dùng `DomainError`) và `core.security` (để dùng `ActorContext`), mà hai file này lại import `fastapi` (`core/exceptions.py:3`, `core/security.py:8`). Như vậy khi chạy, service vẫn kéo theo `fastapi` một cách gián tiếp. Hiện tại điều này không gây lỗi gì, nhưng nếu muốn tách `ai_extraction` thành service riêng không có FastAPI thì phải chuyển `DomainError`/`ActorContext` sang file không import web, ví dụ dùng `http.HTTPStatus` của stdlib.

---

## 7. Lỗi đã sửa trong module này

| ID | Mức | Tóm tắt | Nơi sửa trong core |
|---|---|---|---|
| F1 | High | n8n tự khai CHECKER để duyệt | `security.py` · `authenticate_client`, `get_actor` |
| F3 | Med | Key mặc định công khai trong repo | `config.py` · `Settings` |
| F4 | Med | Số rất lớn → 500 và mất `X-Request-ID` | `money.py` (`MONEY_CONTEXT`), `middleware.py` |
| F6 | Med | API key non-ASCII → 500 | `security.py` · `_key_matches` |
| I1 | Low | VND làm tròn tới hào | `money.py` · `currency_quantum`, `fits_currency` |
| H3 | High | Header dài / có CRLF → 500 DB, giả mạo log | `middleware.py`, `security.py` |
| H4 | High | Tràn `NUMERIC(18,2)` ở cột tính toán | `money.py` (hằng số), kiểm ở service |
| H5 | Med | Import chéo repository, chưa có fitness test | Test kiến trúc (mục 6) |

F2 và F5 nằm ở `finance_ap/schemas.py`, I2 nằm ở test integration; ba lỗi đó thuộc tài liệu module `finance_ap`.

### F1 · n8n tự khai CHECKER (High)

- **Trước khi sửa:** gửi key dùng chung kèm `X-Actor-Role: checker` tới endpoint duyệt, nhận `200 APPROVED`. Bot tự động duyệt được hóa đơn, phá SoD.
- **Nguyên nhân:** một key cho mọi client; role lấy từ header do client tự khai.
- **Cách sửa:** mỗi client một key; key n8n luôn thành `svc-n8n`/`N8N_BOT` (`core/security.py:73-74`); Portal chỉ được khai MAKER/CHECKER/ADMIN (`:98-102`).
- **Test:** `test_n8n_key_cannot_self_declare_checker_to_approve`, `test_n8n_key_always_acts_as_bot_identity`, `test_portal_cannot_assert_bot_role` trong `tests/integration/test_regressions_day1_review.py:38-60`; `test_n8n_client_ignores_actor_headers_even_if_malformed` trong `tests/unit/test_core_hardening.py:237`.
- **Kể khi phỏng vấn:** *"In review I found the n8n bot could approve invoices by sending `X-Actor-Role: CHECKER`, because one shared API key let every client self-declare its role. I split keys per client so the key decides identity: the n8n key is always pinned to a bot role that can never approve, and I added regression tests for the exact bypass. The portal path is still self-declared, so I wrote ADR-002 proposing signed session cookies."*

### F3 · API key mặc định công khai (Med)

- **Trước:** deploy quên đặt env thì app vẫn chạy với key `dev-secret-key-change-me` có sẵn trong repo.
- **Nguyên nhân:** `Settings` có default cho secret.
- **Sửa:** `SecretStr` bắt buộc, tối thiểu 32 ký tự, hai key phải khác nhau (`core/config.py:29-30`, `:57-58`).
- **Test:** `test_settings_require_api_keys`, `test_settings_reject_short_api_key`, `test_settings_reject_shared_key_for_both_clients` (`tests/unit/test_money_and_settings.py:99-113`). Test thứ hai dùng đúng chuỗi key cũ để chứng minh nó không còn hợp lệ.

### F4 · Số rất lớn làm sập request và mất `X-Request-ID` (Med)

- **Trước:** `quantity: "1E+30"` → `decimal.InvalidOperation` → 500, và response 500 không có `X-Request-ID`.
- **Nguyên nhân:** hai lỗi chồng nhau. (1) Field không giới hạn số chữ số, context mặc định chỉ 28 chữ số. (2) Lỗi chưa xử lý đi ra `ServerErrorMiddleware`, nằm ngoài middleware gắn header.
- **Sửa:** `max_digits=18`, tối đa 500 dòng, `MONEY_CONTEXT` precision 50; middleware tự bắt lỗi (`core/middleware.py:35-40`).
- **Test:** `test_oversized_quantity_returns_422_not_500`, `test_unhandled_error_keeps_request_id_header` (`tests/integration/test_regressions_day1_review.py:103-125`); `test_largest_accepted_values_do_not_overflow_decimal_context` (`tests/unit/test_money_and_settings.py:60`) đẩy mọi field lên giá trị lớn nhất schema cho phép, nhân 500 dòng, và kiểm không có exception.
- **Kể khi phỏng vấn:** *"A huge quantity like 1E+30 crashed the validator with a 500, and that 500 had no request ID, so support could not trace it. I bounded every money field to 18 digits, computed inside a 50-digit Decimal context so the largest accepted input can never overflow, and moved the catch-all into the request middleware so even unexpected 500s keep the trace header."*

### F6 · API key non-ASCII làm sập request (Med)

- **Trước:** header `X-API-Key` chứa byte `0xE9` → 500 thay vì 401.
- **Nguyên nhân:** `compare_digest` trên `str` ném `TypeError` với ký tự non-ASCII.
- **Sửa:** so sánh trên bytes (`core/security.py:40-42`, `:50`).
- **Test:** `test_non_ascii_api_key_returns_401_not_500` (`tests/integration/test_regressions_day1_review.py:73`).

### I1 · VND bị làm tròn tới hào (Low)

- **Trước:** hóa đơn 1000,5 đồng vẫn `AUTO_VALIDATED`, vì mọi loại tiền dùng chung quantum 0,01.
- **Sửa:** `CURRENCY_MINOR_UNITS` + `currency_quantum` (`core/money.py:20-28`); số khai VND có phần lẻ trả 422 qua `fits_currency`.
- **Test:** `test_vnd_amounts_round_to_whole_dong`, `test_vnd_accepts_trailing_zero_decimals` (`tests/unit/test_money_and_settings.py:23-57`); `test_vnd_declared_amount_with_fraction_returns_422` (`tests/integration/test_regressions_day1_review.py:142`).

### H3 · Header dài hoặc chứa CRLF (High)

- **Trước:** `X-Actor-Id` dài hơn 64 ký tự làm tràn cột `VARCHAR(64)` khi ghi audit → 500 từ DB; `\r\n` trong header chèn dòng giả vào log. `X-Request-ID` cũng được ghi vào cột `request_id VARCHAR(64)` (`migrations/001_init_finance.sql:113`, `003_ai_extractions.sql:25`).
- **Sửa:** `X-Request-ID` sai thì sinh UUID4 (`core/middleware.py:13-20`); `X-Actor-Id` sai thì `400 INVALID_ACTOR_ID` (`core/security.py:28`, `:85-92`).
- **Test:** cả nhóm request ID và actor ID trong `tests/unit/test_core_hardening.py:112-234`. Test CRLF (`:146-161`) gọi thẳng ASGI app bằng `_call_asgi_with_raw_request_id` vì client `httpx` của `TestClient` tự chặn header có CRLF, nên đi qua `TestClient` sẽ không tái hiện được đầu vào xấu.

### H4 · Tràn `NUMERIC(18,2)` ở cột tính toán (High)

- **Trước:** chỉ chặn `base_total_vnd`; hóa đơn có tỷ giá nhỏ vẫn có thể có `computed_subtotal` vượt 18 chữ số → 500 từ DB.
- **Sửa:** kiểm cả bốn cột trước khi INSERT, ở `finance_ap/service.py:265-277` và `ai_extraction/service.py:279-291`.
- **Lệch với lab-notes:** lab-notes ghi "thêm `fits_ledger_numeric_18_2()` và kiểm cả 4 cột". Hàm đó có trong `core/money.py:41-43` và có unit test (`tests/unit/test_core_hardening.py:88-106`), nhưng **code nghiệp vụ không gọi nó**; hai service so trực tiếp `value > MAX_NUMERIC_18_2`. Hiện không có đầu vào cụ thể nào gây sai, vì schema ép mọi field tiền `ge=0` hoặc `gt=0` và từ chối NaN/Infinity, nên phần kiểm âm và không hữu hạn của hàm chưa cần tới. Đây là mã chưa dùng, chưa phải lỗi.
- **Test:** `test_computed_subtotal_overflow_with_tiny_exchange_rate_returns_422` (`tests/integration/test_finance_ap_hardening.py:386`).

### H5 · Import chéo repository (Med)

Xem mục 6. **Lệch với lab-notes:** lab-notes ghi tên test `test_no_cross_module_repository_imports`, `test_service_layer_never_imports_fastapi`; tên thật trong code là `test_modules_do_not_import_other_module_repositories`, `test_module_services_do_not_import_web_frameworks`, cộng thêm `test_core_never_imports_modules`.

---

## 8. Thực hành tự làm

Nên làm trên nhánh nháp: `git switch -c practice/core`. Mỗi bài đều khôi phục được bằng `git checkout -- <file>`. Các lệnh dưới chạy từ thư mục repo `D:/TESO/INTERVIEW/finance-ai-lab`. Bản gốc chạy ba file unit test liên quan cho kết quả `45 passed` (đã chạy ngày 2026-12-11):

```powershell
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/test_core_hardening.py tests/unit/test_money_and_settings.py tests/unit/test_architecture_boundaries.py -q
```

### Bài 1 · Đổi cách làm tròn sang kiểu ngân hàng

- **Điều kiện bắt đầu:** ba file test trên đều pass.
- **Việc làm:** trong `src/finance_ai_lab/core/money.py`, đổi `ROUND_HALF_UP` ở dòng 33 (trong `round_money`) thành `ROUND_HALF_EVEN` và thêm `ROUND_HALF_EVEN` vào dòng import 1.
- **Lệnh:** `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/test_money_and_settings.py -q`
- **Cần quan sát:** `test_vnd_amounts_round_to_whole_dong` fail, vì `1000.5` giờ thành `1000` chứ không phải `1001` (1000 là số chẵn gần nhất). Hãy tự giải thích vì sao `1001.5` dưới `ROUND_HALF_EVEN` lại thành `1002`, tức là kiểu làm tròn ngân hàng không phải lúc nào cũng làm tròn xuống.
- **Khôi phục:** `git checkout -- src/finance_ai_lab/core/money.py`

### Bài 2 · Nới regex request ID để thấy CRLF lọt qua

- **Việc làm:** trong `src/finance_ai_lab/core/middleware.py`, (a) chỉ đổi `\Z` thành `$` ở dòng 13 rồi chạy test; sau đó (b) đổi thêm `fullmatch` thành `match` ở dòng 18 rồi chạy lại.
- **Lệnh:** `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/test_core_hardening.py -q -k request_id`
- **Cần quan sát:** ở bước (a) mọi test vẫn pass vì `fullmatch` vẫn đòi khớp tới hết chuỗi. Ở bước (b), test `test_request_id_blocks_crlf_injection_and_generates_uuid4` với payload `b"req-1\n"` fail, vì `$` khớp trước `\n` cuối. Kết luận: hai lớp phòng thủ, bỏ một lớp vẫn còn lớp kia.
- **Khôi phục:** `git checkout -- src/finance_ai_lab/core/middleware.py`

### Bài 3 · Cho phép hai client dùng chung một key

- **Việc làm:** trong `src/finance_ai_lab/core/config.py`, comment hai dòng 57-58 (kiểm hai key khác nhau).
- **Lệnh:** `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/test_money_and_settings.py -q -k settings`
- **Cần quan sát:** `test_settings_reject_shared_key_for_both_clients` fail. Câu hỏi cho bạn: nếu hai key trùng nhau, `authenticate_client` sẽ trả client nào cho key Portal, và chuyện gì xảy ra với người dùng Portal? (Gợi ý: đọc thứ tự `if` ở `core/security.py:54-57`.)
- **Khôi phục:** `git checkout -- src/finance_ai_lab/core/config.py`

### Bài 4 · Cho service import FastAPI

- **Việc làm:** thêm dòng `from fastapi import status` vào đầu `src/finance_ai_lab/modules/erp_integration/service.py`.
- **Lệnh:** `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/unit/test_architecture_boundaries.py -q`
- **Cần quan sát:** `test_module_services_do_not_import_web_frameworks` fail với message chỉ đúng file và dòng. Thử thêm `from finance_ai_lab.modules.finance_ap import repository` vào `ai_extraction/service.py` để thấy luật thứ ba fail.
- **Khôi phục:** `git checkout -- src/finance_ai_lab/modules/erp_integration/service.py src/finance_ai_lab/modules/ai_extraction/service.py`

### Bài 5 (tùy chọn, file integration) · So sánh key trên `str`

- **Việc làm:** sửa `_key_matches` để so `str` như bản cũ: đổi `core/security.py:42` thành `return hmac.compare_digest(provided.decode("utf-8"), expected.get_secret_value())`. Bản này vẫn hỏng với ký tự `é` vì `compare_digest` trên `str` không nhận non-ASCII.
- **Lệnh:** `.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider tests/integration/test_regressions_day1_review.py -q -k non_ascii`
- **Lưu ý:** bản thân test này không cần DB (fixture `settings` không có `DATABASE_URL`). Nhưng file nằm trong `tests/integration/`, nên fixture phiên `_fresh_test_database` (`tests/conftest.py:12-20`) sẽ **DROP và tạo lại** DB `finance_ai_lab_test` nếu Postgres local cổng 5439 đang chạy (`docker compose up -d postgres`). Nếu Postgres không chạy, fixture bỏ qua. Đừng chạy khi có người khác đang dùng DB test đó.
- **Cần quan sát:** test nhận 500 thay vì 401.
- **Khôi phục:** `git checkout -- src/finance_ai_lab/core/security.py`

---

## 9. Câu hỏi tự kiểm

**Câu 1.** n8n gửi `X-API-Key: <key n8n>`, `X-Actor-Id: u-checker-02`, `X-Actor-Role: CHECKER` tới endpoint duyệt hóa đơn. Kết quả là gì?

A. 200, vì header hợp lệ và CHECKER được duyệt
B. 400 `INVALID_ACTOR_ID`
C. 403 `FORBIDDEN_ROLE`
D. 403 `INVALID_ACTOR_ROLE`

<details><summary>Đáp án</summary>

**C.** Với client n8n, `get_actor` bỏ qua header và trả `svc-n8n`/`N8N_BOT` (`core/security.py:73-74`). Sau đó `require_roles(CHECKER, ADMIN)` thấy `N8N_BOT` không có trong danh sách nên trả `FORBIDDEN_ROLE`. Phương án D là nhầm lẫn phổ biến: `INVALID_ACTOR_ROLE` chỉ xuất hiện ở nhánh Portal khi role khai không thuộc `PORTAL_ROLES`, mà nhánh n8n không bao giờ đọc role. Phương án A chính là hành vi của lỗi F1 trước khi sửa.
</details>

**Câu 2.** Vì sao `db.transaction()` dùng `set_config('lock_timeout', %s, true)` mà không dùng `SET lock_timeout = ...`?

<details><summary>Đáp án</summary>

Có hai lý do. (1) Tham số `true` làm giá trị chỉ sống trong transaction hiện tại, giống `SET LOCAL`. Connection được trả về pool cho request khác dùng lại, nên `SET` thường sẽ làm timeout dính sang request sau. (2) `SET` không nhận tham số bind, muốn truyền giá trị phải ghép chuỗi; `set_config` là hàm SQL nên truyền `%s` được. Nhầm lẫn hay gặp là nghĩ `set_config` chỉ là cú pháp khác của `SET`: điểm quan trọng nằm ở tham số `is_local` và ở việc dùng chung connection qua pool.
</details>

**Câu 3.** Client gửi `X-Request-ID: abc def` (có khoảng trắng). Điều gì xảy ra?

A. 400 Bad Request
B. Request chạy bình thường, response có `X-Request-ID` là một UUID4 mới
C. Request chạy bình thường, response trả lại `abc def`
D. 500 vì header không hợp lệ

<details><summary>Đáp án</summary>

**B.** `_resolve_request_id` không báo lỗi mà thay bằng UUID4 (`core/middleware.py:16-20`). Request ID chỉ phục vụ truy vết, không đáng làm hỏng request. Nên phân biệt với `X-Actor-Id` sai định dạng: trường hợp đó **trả 400** vì actor ID là dữ liệu nghiệp vụ được ghi vào audit; thay bừa bằng giá trị khác sẽ làm sai lịch sử duyệt.
</details>

**Câu 4.** Một route ném `RuntimeError`. Vì sao trước bản sửa F4, response 500 không có `X-Request-ID`, dù đã có `@app.exception_handler(Exception)`?

<details><summary>Đáp án</summary>

Handler cho `Exception` được Starlette gắn vào `ServerErrorMiddleware`, lớp middleware ngoài cùng, nằm bên ngoài `RequestContextMiddleware`. Exception đi xuyên qua `RequestContextMiddleware` (lúc đó chưa có `try/except`), nên đoạn gắn header không chạy; `ServerErrorMiddleware` dựng 500 ở lớp ngoài. Bản sửa bắt lỗi ngay trong middleware (`core/middleware.py:35-40`). Nhầm lẫn hay gặp là nghĩ mọi exception handler chạy ở cùng một chỗ: `DomainError`/`HTTPException` được xử lý ở `ExceptionMiddleware` (bên trong), còn `Exception` thì ở ngoài cùng.
</details>

**Câu 5.** `round_money(Decimal("2.675"), Decimal("0.01"))` trả về gì, và nếu thay bằng `round(2.675, 2)` trên float thì sao?

<details><summary>Đáp án</summary>

`round_money` trả `Decimal("2.68")` (HALF_UP trên giá trị thập phân chính xác). `round(2.675, 2)` trên float trả `2.67`, vì `2.675` lưu dưới dạng nhị phân thực ra là `2.67499999...`. Đây là lý do tiền phải đi từ chuỗi vào `Decimal`, không đi qua float. Nhầm lẫn hay gặp là đổ lỗi cho chế độ làm tròn của `round()`, trong khi gốc rễ là float không biểu diễn chính xác được `2.675`.
</details>

**Câu 6.** Test kiến trúc đang pass. Có thể kết luận "service hoàn toàn không phụ thuộc FastAPI" không?

<details><summary>Đáp án</summary>

Không. Test chỉ kiểm import trực tiếp trong `service.py`. Service import `core.exceptions` và `core.security`, và hai file đó import `fastapi`, nên khi chạy, service vẫn kéo FastAPI vào theo đường gián tiếp. Kết luận đúng là "service không dùng trực tiếp API web nào, và luật nghiệp vụ không ném `HTTPException`". Muốn độc lập hoàn toàn thì phải tách `DomainError`/`ActorContext` ra file không import web.
</details>

---

## 10. Còn mở / giới hạn

- **Danh tính Portal tự khai.** SoD hiện dựa vào `X-Actor-Id`/`X-Actor-Role` do trình duyệt gửi; ADR-002 mới ở trạng thái Proposed. Đây là giới hạn lớn nhất của `core/security.py`.
- **`fits_ledger_numeric_18_2` chưa được dùng** trong code nghiệp vụ (chỉ có unit test), lệch với mô tả H4 trong lab-notes. Chưa có đầu vào gây sai.
- **`default_currency`** (`core/config.py:31`) không được đọc ở đâu trong `src/`; đây là cấu hình chết.
- **`hmac.compare_digest` vẫn lộ độ dài:** theo tài liệu Python, khi hai giá trị khác độ dài, thời gian có thể tiết lộ độ dài nhưng không tiết lộ nội dung. Rủi ro thấp vì key dài tối thiểu 32 ký tự.
- **Test kiến trúc chỉ kiểm import trực tiếp** (mục 6).
- **`connection()` không đặt `lock_timeout`**, chỉ có `statement_timeout` cấp session. Ổn cho các truy vấn đọc hiện tại; nếu sau này ai dùng `connection()` cho `SELECT ... FOR UPDATE` thì sẽ chờ khóa tới `statement_timeout` thay vì `lock_timeout`.
- **Chưa kiểm chứng runtime:** tài liệu này dựa trên đọc code và unit test (`45 passed`). Các test integration được trích theo tên và nội dung, chưa chạy trong lượt viết này.

---

## 11. Nhật ký thay đổi module

Lấy từ `git log --oneline -- src/finance_ai_lab/core src/finance_ai_lab/main.py`. Mỗi lần sửa `core/` hoặc `main.py`, thêm một dòng ở cuối bảng.

| Ngày | Commit | Thay đổi |
|---|---|---|
| 2026-12-10 | `8fbefc7` | Bản đầu: Settings fail-closed, key theo client, middleware request ID, DB pool có timeout, money theo ISO 4217, định dạng lỗi thống nhất. Các bản sửa F1, F3, F4, F6, I1, H3, H4 đã có sẵn trong commit này; diễn biến trước đó chỉ được ghi trong `docs/lab-notes.html` |
| 2026-12-11 | `32261c7` | `erp_outbox_max_attempts` + kiểu dùng chung `ErpOutboxMaxAttempts` để API và worker cùng giới hạn số lần thử |
| 2026-12-11 | `69be840` | Chỉ đổi mặc định `ai_prompt_version` từ `ap-invoice-v1` lên `ap-invoice-v2` (đi cùng bản sửa H12 ở `ai_extraction`), để kết quả cache theo prompt cũ không bị dùng lại |
