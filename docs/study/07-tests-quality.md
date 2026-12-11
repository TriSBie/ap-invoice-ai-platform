# 07 — Tests và quality gates: chiến lược kiểm thử của repo

> Phạm vi: `tests/` (unit, integration, `conftest.py`, `db_support.py`), `scripts/check.ps1`, `.github/workflows/ci.yml`, `.gitattributes`, cấu hình `[tool.pytest/ruff/mypy]` trong `pyproject.toml`. Commit tham chiếu: `17b190b`.

## 1. Module này giải quyết bài toán gì

Hôm qua bộ test còn xanh. Hôm nay bạn mở UI HITL, nộp thử vài hóa đơn demo vào PO `PO-PEB-2026-001` (1.000 USD), rồi chạy lại `pytest` mà không sửa dòng code nào, và test 3-Way Matching đỏ. Lý do: integration test lúc đó dùng chung DB dev. Hóa đơn demo đã "ăn" hết ngân sách PO mẫu, nên hóa đơn của test bị cộng dồn thành `MISMATCH` (`tests/db_support.py:3-5` ghi lại đúng chuyện này).

Bài toán của module này là làm sao để **một kết quả test có ý nghĩa**:

- Test đỏ thì phải do code sai, không phải do dữ liệu ai đó để lại.
- Test xanh thì phải chứng minh được chốt chặn đang hoạt động, không phải xanh vì lý do khác.
- Mọi thay đổi phải qua cùng một bộ cổng kiểm tra ở máy cá nhân và trên CI.

Ví von: bếp dùng chung thì món hỏng có khi do người trước để lại chảo bẩn. Repo này cho mỗi phiên test một căn bếp mới tinh (DB `*_test` tạo lại từ đầu), và sau khi sửa lỗi còn cố tình "nêm sai muối" để chắc rằng người nếm (test) thật sự phát hiện được.

## 2. Luồng chạy

```mermaid
flowchart TD
    A[".\scripts\check.ps1"] --> B["1/4 ruff check src tests"]
    B -->|exit 0| C["2/4 ruff format --check src tests"]
    C -->|exit 0| D["3/4 mypy src tests (strict)"]
    D -->|exit 0| E["4/4 pytest -v"]
    B -->|exit ≠ 0| X["[FAIL] dừng ngay, trả exit code"]
    C -->|exit ≠ 0| X
    D -->|exit ≠ 0| X
    E --> F["conftest.py · _fresh_test_database (session, autouse)"]
    F --> G{"Có test nào trong thư mục integration?"}
    G -->|không| U["Chạy unit test, không đụng DB"]
    G -->|có| H["db_support.recreate_test_database()"]
    H --> I{"Tên DB kết thúc bằng _test?"}
    I -->|không| R["RuntimeError: từ chối, chưa kết nối gì"]
    I -->|có| J{"Kết nối DB postgres (admin) được?"}
    J -->|không| K["return False: test DB tự skip qua probe riêng"]
    J -->|có| L["DROP DATABASE ... WITH (FORCE) → CREATE DATABASE → scripts/migrate.py"]
    L --> M["Chạy unit + integration trên DB sạch"]
```

Từng bước theo code:

1. `scripts/check.ps1:56-59` chạy 4 cổng theo thứ tự. `Invoke-Gate` (`check.ps1:29-48`) đọc `$LASTEXITCODE`; khác 0 thì in `[FAIL]` và `exit` luôn (fail-fast). Lint rẻ nên chạy trước, pytest đắt nên chạy sau cùng.
2. `Resolve-Tool` (`check.ps1:10-27`) ưu tiên `ruff/mypy/pytest` trong `.venv\Scripts`, không có mới tìm trong `PATH`. Nhờ vậy phiên bản công cụ khớp với `pyproject.toml` thay vì bản cài global.
3. Khi pytest khởi động, fixture `_fresh_test_database` (`tests/conftest.py:12-20`) có `scope="session", autouse=True`, nghĩa là chạy đúng một lần cho cả phiên và tự áp cho mọi test. Fixture kiểm `request.session.items`: chỉ khi có ít nhất một test nằm dưới thư mục `integration` thì mới tạo lại DB. Chạy riêng `tests/unit` sẽ không chạm Postgres.
4. `recreate_test_database` (`tests/db_support.py:50-69`) kiểm tên DB **trước khi kết nối**, rồi nối vào DB quản trị `postgres` với `autocommit=True` (vì `DROP/CREATE DATABASE` không chạy được trong transaction), xóa DB cũ kể cả khi còn session đang mở (`WITH (FORCE)`), tạo DB mới và gọi chính `apply_migrations` của `scripts/migrate.py`.
5. Nếu Postgres không chạy, hàm trả `False`; từng file integration có probe riêng gọi `pytest.skip(...)` (ví dụ `tests/integration/test_postgres_repository.py:21-25`).

## 3. Bản đồ code

| File | Vai trò | Thứ tự đọc |
|---|---|---|
| `scripts/check.ps1` | 4 cổng chất lượng, fail-fast | 1 |
| `tests/conftest.py` | Fixture phiên tạo DB test; fixture `settings`, `client`, header MAKER/CHECKER/n8n | 2 |
| `tests/db_support.py` | `TEST_DSN`, chốt `_test`, `recreate_test_database`, `allow_audit_purge` | 3 |
| `tests/unit/test_architecture_boundaries.py` | Fitness test bằng AST cho ranh giới modular monolith (H5) | 4 |
| `tests/integration/test_finance_ap_concurrency.py` | Mẫu test đồng thời: 6 thread + `Barrier` (H7) | 5 |
| `tests/integration/test_postgres_repository.py` | Test repository trên Postgres thật, gồm test append-only (H11) và test 2 CHECKER duyệt đồng thời | 6 |
| `tests/integration/test_migrate_runner.py` | Chạy `apply_migrations` thật với hai file probe trong thư mục tạm (H16) | 6b |
| `tests/integration/test_finance_ap_hardening.py` · `_FakeInvoiceRepo` | Fake repository trong bộ nhớ cho test fast-path/overflow | 7 |
| `tests/unit/test_ai_extraction_evals.py` + `evals/expected_manifest.json` | Golden eval 8 ca chạy như test thường | 8 |
| `tests/unit/test_sample_pdfs.py` + `.gitattributes` | PDF mẫu phải đúng từng byte | 9 |
| `.github/workflows/ci.yml` | Cùng 4 cổng trên GitHub Actions, có Postgres 16 service | 10 |
| `pyproject.toml` (`[tool.pytest.ini_options]`, `[tool.ruff]`, `[tool.mypy]`) | `pythonpath = ["src"]`, `addopts = "-q"`, ruff rule set, `strict = true` | tham khảo |

Số liệu hiện tại (ngày 2026-12-11, commit `17b190b`): tổng **172 test** (`--collect-only`). `tests/unit` có 11 file, **103 test pass trong khoảng 1 giây** (đã chạy thật); `tests/integration` có 11 file, 69 test được thu thập (chỉ `--collect-only`, không chạy khi viết tài liệu).

## 4. Các khái niệm cốt lõi

### 4.1 Unit và integration khác nhau ở đâu

- **Unit** (`tests/unit/`): không cần Postgres, không mạng. Kiểm logic thuần như tiền tệ, validator header, service AI với provider giả (`_StubProvider` ở `tests/unit/test_ai_extraction_evals.py:16`), cấu trúc JSON của workflow n8n, ranh giới import. Chạy nhanh nên chạy liên tục khi đang code.
- **Integration** (`tests/integration/`): đi qua FastAPI `TestClient` và/hoặc Postgres thật. Kiểm những thứ chỉ DB mới trả lời được: constraint, trigger, khóa dòng, `SKIP LOCKED`, `statement_timeout`.

Ranh giới không hoàn toàn theo "có DB hay không". Một số test trong `integration/` dùng app đầy đủ với fake repository (mục 4.7), nên chạy được cả khi không có Postgres. Tiêu chí thực tế của repo là: test đi qua toàn bộ app/HTTP hoặc DB thật thì xếp vào integration.

### 4.2 `db_support.py`: DB dùng một lần và các chốt an toàn

```python
db_name = str(conninfo_to_dict(dsn).get("dbname", ""))
if not db_name.endswith("_test"):
    raise RuntimeError(f"Refusing to recreate database {db_name!r}: name must end in '_test'")
```

(`tests/db_support.py:52-55`)

- Tên DB được đọc từ DSN bằng `conninfo_to_dict` *trước khi* kết nối. Vì vậy, nếu ai đó lỡ đặt `FINANCE_AI_LAB_TEST_DSN` trỏ vào `finance_ai_lab` (DB dev), hàm dừng trước lệnh `DROP DATABASE`. Đây là chốt quan trọng nhất của file, vì `DROP ... WITH (FORCE)` sẽ ngắt mọi kết nối đang mở và xóa sạch dữ liệu.
- `FINANCE_AI_LAB_TEST_DSN` (`db_support.py:21-24`) cho phép mỗi worktree dùng một DB riêng (ví dụ `..._wt2_test`). Nếu hai phiên pytest dùng chung một DB test, phiên sau sẽ `DROP ... WITH (FORCE)` DB của phiên trước đang chạy dở.
- Trước commit `816ec30`, có 7 hằng `TEST_DSN` viết cứng rải trong các file test. Commit này gom chúng về một chỗ (`db_support.TEST_DSN`), nên đổi DSN chỉ cần một biến môi trường.
- `allow_audit_purge(conn)` (`db_support.py:29-35`) chạy `SET LOCAL finance_ai_lab.allow_audit_purge = 'on'`. Phần dọn dẹp của test gọi hàm này **trong cùng transaction** với lệnh `DELETE FROM approval_logs` (ví dụ `test_finance_ap_concurrency.py:57-66`). Nếu không có hàm này, trigger của migration 008 sẽ chặn chính phần dọn dẹp. Code trong `src/` không bao giờ được gọi cờ này (`AGENTS.md:45`).

Vì sao vừa có DB mới mỗi phiên, vừa còn dọn dẹp theo từng test? DB mới đảm bảo điểm xuất phát sạch cho cả phiên. Dọn theo từng test (xóa đúng các dòng có tiền tố `INV-REPO-TEST-%`, PO `PO-CONC-TEST-...`) giúp các test trong cùng phiên không cộng dồn vào PO mẫu của nhau, đúng kiểu lỗi đã gặp với DB dev.

### 4.3 Bốn cổng chất lượng và CI

| Cổng | Lệnh | Bắt được gì |
|---|---|---|
| 1 | `ruff check src tests` | Lỗi lint; rule set `E, F, I, UP, B, SIM, S` (`pyproject.toml`), trong đó `S` là bandit (bảo mật), chỉ bỏ `S101` để test dùng được `assert` |
| 2 | `ruff format --check src tests` | Code chưa format; chỉ kiểm, không sửa |
| 3 | `mypy src tests` | Sai kiểu dữ liệu, với `strict = true` và plugin `pydantic.mypy`; kiểm cả code trong test |
| 4 | `pytest -v` | Hành vi |

CI (`.github/workflows/ci.yml`) chạy cùng 4 cổng trên `ubuntu-latest`, Python 3.11, với service `postgres:16-alpine` ở cổng 5439 giống `docker-compose.yml`. Workflow chạy khi push lên `main`, khi có pull request, và khi bấm tay (`workflow_dispatch`). `permissions: contents: read` giữ token của workflow ở mức chỉ đọc.

Hai chi tiết nên biết:

- Bước `Apply migrations to the dev database (tests recreate finance_ai_lab_test)` (`ci.yml:50-51`) migrate DB `finance_ai_lab` theo `DATABASE_URL`, không phải DB test. DB test do `conftest.py` tạo ở cổng 4. Bước này đóng vai smoke test cho việc chạy migration trên DB "dev". Trước commit `17b190b` bước này tên là `Apply migrations (fresh isolated test database)`, dễ làm người đọc tưởng nó dựng DB test.
- Trên máy cá nhân, integration test **skip** khi Postgres không chạy. Bạn có thể thấy "xanh" với nhiều chữ `s` mà không phải đã kiểm. Trên CI luôn có Postgres, nên CI mới là nơi integration test chắc chắn chạy.

### 4.4 Fitness test ranh giới kiến trúc

`tests/unit/test_architecture_boundaries.py` không chạy app mà dùng module `ast` của Python để đọc mọi câu `import` trong `src/`, kể cả import tương đối như `from ..finance_ap import repository` (hàm `_iter_imported_targets`, dòng 15-43). Ba luật:

1. `test_module_services_do_not_import_web_frameworks` (dòng 46): `modules/*/service.py` không được import `fastapi`/`starlette`. Nhờ vậy service test được mà không cần HTTP.
2. `test_core_never_imports_modules` (dòng 64): `core/` không phụ thuộc module nghiệp vụ nào.
3. `test_modules_do_not_import_other_module_repositories` (dòng 79): module A không được import `finance_ai_lab.modules.B.repository`; muốn dùng thì đi qua service/factory của B.

Đây gọi là *architecture fitness function*: luật kiến trúc được viết thành test, nên vi phạm sẽ đỏ CI chứ không chỉ nằm trên tài liệu.

### 4.5 Kỷ luật regression test và mutation check

Quy trình sửa lỗi trong repo (thấy rõ ở các commit `fix(...)` và trường `test` của lab-notes):

1. **Viết test tái hiện lỗi trước** và chạy để thấy nó *đỏ* trên code cũ.
2. **Sửa code** cho tới khi test xanh.
3. **Mutation check**: tạm hoàn tác đúng phần sửa (hoặc bỏ chốt chặn), chạy lại và xác nhận test *đỏ*; sau đó khôi phục và xác nhận *xanh* lại.

Vì sao một test xanh chưa chứng minh được gì? Vì test có thể xanh vì lý do khác với lý do bạn nghĩ. Ba ví dụ ngay trong repo:

- **I2** (lab-notes): một test 422 gửi cùng lúc field lạ *và* chiết khấu lớn hơn subtotal. Bỏ hẳn một trong hai luật validate thì test vẫn xanh, vì luật còn lại vẫn trả 422. Cách sửa là tách thành `test_extra_field_returns_422` và `test_discount_greater_than_subtotal_returns_422` (`tests/integration/test_finance_ap_api.py:39`, `:51`), mỗi test kiểm đúng thông báo lỗi của luật mình (`"discount_amount cannot exceed" in f["msg"]`).
- **H11**: trong `test_approval_logs_are_append_only_except_explicit_purge`, mỗi lệnh phá đều chạy trong `conn.transaction(force_rollback=True)`. Comment ở `tests/integration/test_postgres_repository.py:205` nói thẳng: kể cả không có trigger, các lệnh đó cũng không lưu lại. Nếu test chỉ so dữ liệu trước/sau, nó sẽ xanh cả khi xóa trigger. Chính `pytest.raises(RestrictViolation, match="append-only")` mới làm test có giá trị, và chỉ mutation check (bỏ trigger rồi chạy) mới cho thấy điều đó.
- **H7**: test đồng thời chỉ có giá trị nếu nó thật sự tái hiện được race. Lab-notes ghi "mutation trên code cũ fail 5/5": chạy 5 lần trên code chưa sửa thì cả 5 lần đều đỏ. Đó là bằng chứng test không chỉ "may mắn" xanh.
- **H13**: unit test của worker thay `_read_env_file_value` bằng hàm giả (`tests/unit/test_erp_worker.py:13`) để không phụ thuộc `.env` trên máy dev. Hệ quả phụ: đường dẫn tới `.env` chưa từng được kiểm, và nó trỏ nhầm `src/.env` mà test vẫn xanh. Test sửa lỗi `test_project_env_path_points_to_repository_root_dotenv` (`:51`) gọi **hàm thật** `_project_env_path()` và so với gốc repo tính từ chính file test. Bài học: mock cô lập được môi trường nhưng cũng giấu luôn phần bị mock; cần ít nhất một test chạm vào phần thật.
- **Fencing `attempts`** (`04-erp-integration.md`): hai test fencing cũ đều cho worker mới chốt `SENT` trước, nên điều kiện `status = 'PROCESSING'` đã chặn worker cũ; xóa `AND attempts = %s` thì vẫn xanh. Test thêm ở commit `ef6bbe9`, `test_fencing_blocks_stale_worker_while_new_owner_is_still_processing` (`tests/integration/test_erp_integration_api.py:569`), dựng đúng tình huống mà chỉ `attempts` phân biệt được hai worker. Cách tìm ra loại lỗ hổng này: với mỗi điều kiện trong `WHERE`, hỏi "có test nào chỉ đỏ khi bỏ riêng điều kiện này không?".

Điều cần nhớ: test chứng minh một bản sửa khi nó **đỏ không có bản sửa và xanh khi có**. Chỉ có nửa sau thì chưa đủ.

### 4.6 Mẫu test đồng thời: thread + barrier

```python
barrier = threading.Barrier(PARALLEL_SUBMITS)
def submit(index: int) -> None:
    payload = _invoice_60m(po_number, index)
    barrier.wait()
    try:
        record, created = service.submit_invoice(...)
```

(`tests/integration/test_finance_ap_concurrency.py:104-118`)

- `threading.Barrier(6)` bắt 6 thread chờ nhau ở `barrier.wait()` rồi cùng chạy một lúc. Nếu không có barrier, thread 1 có thể xong trước khi thread 6 kịp khởi động, và race không bao giờ xảy ra.
- Phần chuẩn bị (dựng payload) làm trước barrier, để sau barrier các thread chỉ còn lao vào DB.
- Pool có `max_size=PARALLEL_SUBMITS + 2` (`:28`), nên mỗi thread có connection riêng. Nếu pool chỉ có 1 connection, các thread tự xếp hàng ở pool và test không còn đo được khóa của DB.
- Kết quả gom vào list có `threading.Lock`; exception trong thread được bắt và đưa vào `errors`, vì exception trong thread phụ không tự làm test fail. Sau đó `assert errors == []` và đếm: đúng 1 `MATCHED`, 5 `MISMATCH` (`:134-140`).
- Dữ liệu cách ly: PO riêng `PO-CONC-TEST-<uuid>` (100 triệu VND, GRN đủ), mỗi hóa đơn 60 triệu, nên một hóa đơn vừa đủ và hai hóa đơn là vượt. Đề bài được chọn để chỉ có một đáp án đúng.

**Biến thể: barrier đặt sau bước đọc.** `test_concurrent_approvals_of_one_invoice_commit_exactly_once` (`tests/integration/test_postgres_repository.py:229`) kiểm hai CHECKER duyệt cùng một hóa đơn. Barrier đặt trước lời gọi là chưa đủ: thread đầu vẫn có thể đọc, cập nhật và commit trước khi thread sau kịp đọc, và khi đó thread sau bị lớp kiểm mềm chặn (status đã `APPROVED`) nên không bao giờ chạm tới UPDATE có điều kiện. Test dùng `monkeypatch` thay `_load_modifiable_invoice` bằng một hàm bọc: gọi hàm thật, rồi `barrier.wait(timeout=10)`. Như vậy cả hai thread chắc chắn đã đọc xong `version = 1` trước khi bất kỳ thread nào UPDATE, nên chốt chặn thật trong SQL bắt buộc phải làm việc. Test kiểm cả kết quả trả về (một `approved`, một `INVOICE_VERSION_CONFLICT`) lẫn dữ liệu (1 dòng `approval_logs` `APPROVED`, 1 dòng `erp_outbox`). `timeout=10` ở barrier và `join(timeout=30)` giữ cho test không treo mãi nếu một thread chết. Mẫu này dùng được cho mọi luồng "đọc, kiểm, rồi ghi có điều kiện".

**Test cho script vận hành.** `tests/integration/test_migrate_runner.py` (H16) gọi `apply_migrations` thật với thư mục migration giả do test tự tạo trong `tmp_path`: một file đúng, một file `SELECT 1 / 0`. Test không đụng `migrations/` thật, dùng tên bảng/version riêng (`zz_migrate_probe`, `900_`, `901_`) và dọn trong `finally` cả trước lẫn sau khi chạy. Đây là cách test một script có tác dụng phụ lên DB mà không làm bẩn DB test dùng chung.

### 4.7 Fake hay Postgres thật

`_FakeInvoiceRepo` (`tests/integration/test_finance_ap_hardening.py:101-170`) cài đặt đủ các method của `InvoiceRepository` trong bộ nhớ, rồi được gắn vào app qua `app.dependency_overrides[get_db_service]` (`:173-182`). Nó đếm `po_lookup_calls`, `create_calls` và ném `AssertionError` nếu `create_invoice_with_audit` bị gọi. Nhờ vậy test như `test_idempotency_fast_path_skips_po_lookup` (`:309`) chứng minh được *đường đi* của code (replay idempotent không tra PO), còn `test_computed_subtotal_overflow_with_tiny_exchange_rate_returns_422` (`:386`) chứng minh 422 được trả *trước khi* chạm DB.

Dùng fake khi muốn kiểm luồng điều khiển hoặc khi cần test chạy nhanh, ổn định. Dùng Postgres thật khi điều cần kiểm là hành vi của chính DB: unique index với `COALESCE`, trigger 008, `FOR NO KEY UPDATE`, `SKIP LOCKED`, `statement_timeout` → 503 (`tests/integration/test_erp_integration_api.py:637`). Fake không tái hiện được những thứ này. Ví dụ, `create_invoice_matched_atomic` trong fake không có khóa nào, nên nếu chỉ test bằng fake thì lỗi H7 sẽ không bao giờ lộ ra.

### 4.8 Golden eval là test

`test_eight_golden_invoices_pass_with_100_percent_accuracy` (`tests/unit/test_ai_extraction_evals.py:45`) chạy `run_golden_evals` trên `evals/expected_manifest.json`. Đây là 8 hóa đơn mẫu có đáp án biết trước, và test yêu cầu `pass_rate == 1`. Test kế tiếp (`:54`) kiểm `false_accept_count == 0`: không ca nào được chấp nhận với confidence trên ngưỡng 0.75 trong khi dữ liệu trích xuất sai (bài học H12). Đưa eval vào pytest nghĩa là sửa prompt, parser hay ngưỡng mà làm hỏng một ca vàng thì CI đỏ, giống mọi regression khác. Provider thật (Gemini) không được gọi; eval dùng `LocalStructuredInvoiceExtractor` mặc định (`ai_extraction/service.py:193`), nên kết quả xác định và không tốn tiền.

### 4.9 Câu chuyện `.gitattributes`: `*.pdf binary`

`tests/unit/test_sample_pdfs.py:26-29` kiểm từng byte của 4 PDF mẫu:

```python
assert raw.startswith(b"%PDF-1.4")
assert b"xref\n" in raw
assert raw.rstrip().endswith(b"%%EOF")
```

PDF do `scripts/generate_sample_pdfs.py` sinh ra toàn ký tự ASCII, không có byte NUL (đã kiểm: cả 4 file có 0 byte NUL và 0 byte CR). Git đoán file là text nếu không thấy NUL, và trên Windows với `core.autocrlf=true` (máy này đang bật), Git đổi `\n` thành `\r\n` khi checkout. Bảng `xref` của PDF lưu **vị trí tính bằng byte** của từng object (`generate_sample_pdfs.py:292-299`). Thêm một byte `\r` ở mỗi dòng làm mọi offset lệch, và PDF hỏng dù mở bằng mắt vẫn thấy chữ. Test bắt được vì `b"xref\n"` biến thành `b"xref\r\n"`.

Cách sửa (commit `4a4dcc8`): `.gitattributes` có dòng `*.pdf binary`. Thuộc tính `binary` tắt chuyển đổi dòng và diff dạng text cho mọi PDF. Kiểm bằng `git check-attr binary -- evals/sample_pdfs/01_peb_usd_po_matched.pdf` → `binary: set`. Bài học: fixture nhị phân phải được khai báo với Git, không để Git tự đoán.

## 5. Quyết định thiết kế và đánh đổi

- **DROP/CREATE DB mỗi phiên, hay rollback sau mỗi test.** Rollback từng test (bọc test trong transaction) nhanh hơn, nhưng không test được những thứ cần nhiều transaction thật: commit giữa các thread, khóa giữa các connection, `SKIP LOCKED`. Repo chọn DB mới mỗi phiên cộng với dọn dẹp có tiền tố cho từng test. Đổi lại, phiên integration chậm hơn vài giây và không chạy song song được trên cùng một DSN.
- **Postgres thật qua Docker, không dùng SQLite.** SQLite không có `FOR NO KEY UPDATE`, partial index với `ON CONFLICT ... WHERE`, trigger PL/pgSQL hay `NUMERIC(18,2)` chính xác. Test trên SQLite sẽ xanh nhưng không chứng minh gì cho production.
- **Skip khi không có Postgres.** Tiện khi chỉ muốn chạy nhanh, nhưng dễ bị hiểu nhầm là đã kiểm. CI bù lại bằng cách luôn có Postgres. Nếu muốn chặt hơn, có thể làm cho integration test fail thay vì skip khi chạy trên CI.
- **mypy strict cho cả `tests/`.** Fake repository phải khớp chữ ký với interface; nếu interface đổi, mypy báo ngay ở fake thay vì để test chạy sai một cách im lặng.
- **Không ép coverage %.** Repo dựa vào regression test cho từng lỗi và mutation check thay vì một con số coverage. Coverage cao vẫn có thể đi kèm test không bắt được gì, như trường hợp I2.

## 6. Lỗi đã sửa liên quan đến chất lượng test

**Dùng chung DB dev làm test đỏ ngẫu nhiên** (không có id trong lab-notes; commit `816ec30`).
- Trước khi sửa: dữ liệu demo nộp vào `PO-PEB-2026-001` làm hóa đơn của test bị cộng dồn thành `MISMATCH`, test đỏ dù code đúng.
- Nguyên nhân: 7 file test cùng trỏ vào DB `finance_ai_lab`.
- Cách sửa: `tests/db_support.py` + fixture phiên trong `conftest.py`, chốt tên `_test`, `FINANCE_AI_LAB_TEST_DSN`.
- Kể khi phỏng vấn: *"Integration tests were flaky because they shared the dev database and demo invoices consumed the seeded PO budget. I made each pytest session drop, recreate and migrate a dedicated `*_test` database, with a guard that refuses any name not ending in `_test` before connecting."*

**PDF fixture hỏng do `autocrlf`** (commit `4a4dcc8`): xem mục 4.9.

**I2 — Một test kiểm hai luật cùng lúc** (Low): xem mục 4.5. Test: `test_extra_field_returns_422`, `test_discount_greater_than_subtotal_returns_422`.

**H5 — Import chéo repository giữa module, thiếu fitness test** (Med).
- Trước khi sửa: `ai_extraction/router.py` import thẳng `PostgresInvoiceRepository` của `finance_ap`.
- Cách sửa: `finance_ap/router.py` cung cấp factory `build_finance_ap_service()`, cộng thêm test AST (mục 4.4).
- Test hiện tại: `test_modules_do_not_import_other_module_repositories`, `test_module_services_do_not_import_web_frameworks`. Lab-notes ghi tên cũ `test_no_cross_module_repository_imports`, `test_service_layer_never_imports_fastapi`, những tên này không còn trong code.

**H7 — Race khi nộp đồng thời cùng PO** (High): test thread + barrier ở mục 4.6, mutation 5/5.
- Kể khi phỏng vấn: *"I wrote a six-thread test with a barrier that failed on the old code five times out of five, then serialized matching per PO with a row lock; exactly one invoice matches now, and reverting the fix makes the test fail again."*

**H11 — `approval_logs` sửa được** (High): ví dụ điển hình cho việc cần mutation check (mục 4.5); chi tiết DB ở tài liệu 05.

**H12 — Tin confidence do LLM tự chấm** (High): golden case 07/08 và chỉ số `false_accept_count = 0` biến lỗi này thành regression test cố định (mục 4.8).

**Đợt bịt lỗ hổng test ngày 2026-12-11 (commit `13fe8bf`…`17b190b`).** Các lỗi H13–H16 đều được tìm ra khi đọc code để viết bộ tài liệu này, và mỗi lỗi đi kèm một regression test (lab-notes ghi các test này được chạy đỏ trên code cũ; tài liệu này chưa tự chạy lại các test integration):
- **H13** (`04-erp-integration.md`): mock che mất đường dẫn `.env` sai; test mới gọi hàm thật (mục 4.5).
- **H14** (`06-n8n-hitl.md`): `test_reupload_of_already_processed_invoice_skips_alerts` kiểm rule nào nối tới node nào, không chỉ đếm output. Cùng commit, `test_intake_workflow_structure_and_required_nodes` có thêm assert cho option Webhook, nên N1 lần đầu có unit test chặn tái phát.
- **H15** (`02-finance-ap.md`): hai test integration cho replay khác cách viết số và cho hash lưu trước khi sửa. Test thứ hai tự ghi hash cũ vào DB bằng `UPDATE invoices SET request_hash = ...` để tái hiện dữ liệu cũ, thay vì phải giữ một DB từ phiên bản trước.
- **H16** (`05-database-migrations.md`): test script migrate với file probe (mục 4.6).
- Không phải lỗi code mà là chốt chặn chưa có test: fencing `attempts` và duyệt đồng thời (commit `ef6bbe9`, mục 4.5, 4.6).

## 7. Thực hành tự làm

Làm trên nhánh nháp: `git switch -c scratch/test-practice`. Khôi phục file bằng `git checkout -- <file>`.

**Bài 1 — Chỉ chạy unit test.**
- Bắt đầu: không cần Docker.
- Lệnh: `.\.venv\Scripts\python.exe -m pytest tests/unit -o addopts="" -q`
- Quan sát: `103 passed` trong khoảng 1 giây. Vì không có test nào thuộc `integration`, fixture phiên không gọi `recreate_test_database`. Tự kiểm bằng cách tắt Postgres (`docker compose stop postgres`) rồi chạy lại: kết quả vẫn y hệt.
- Ghi chú: `pyproject.toml` đã có `addopts = "-q"`. Gõ thêm `-q` sẽ thành rất im lặng và mất dòng tổng kết, nên dùng `-o addopts=""` khi muốn thấy số test.

**Bài 2 — Chạy một file integration.**
- Bắt đầu: `docker compose up -d postgres` (cổng 5439).
- Lệnh: `.\.venv\Scripts\python.exe -m pytest tests/integration/test_postgres_repository.py -v`
- Quan sát: mọi test `PASSED`. Mở `docker compose exec postgres psql -U finance_app -d finance_ai_lab_test -c "SELECT version FROM schema_migrations ORDER BY 1;"` sẽ thấy đủ 8 migration trong DB test vừa tạo. Sau đó `docker compose stop postgres` rồi chạy lại cùng lệnh: các test chuyển sang `SKIPPED` với lý do `Local Postgres container not reachable`. Đây chính là "xanh mà chưa kiểm" đã nói ở mục 4.3.
- Thêm (thử chốt an toàn): `$env:FINANCE_AI_LAB_TEST_DSN = "postgresql://finance_app:finance_dev_password@127.0.0.1:5439/finance_ai_lab"` rồi chạy lại. Kết quả mong đợi: `RuntimeError: Refusing to recreate database 'finance_ai_lab'` ở fixture phiên, DB dev không bị đụng. Xong thì `Remove-Item Env:FINANCE_AI_LAB_TEST_DSN`.

**Bài 3 — Tự làm mutation check trên bản sửa H4 (chỉ cần unit test).**
- Làm: ở `src/finance_ai_lab/core/money.py:43`, bỏ vế giới hạn trên, đổi thành `return all(v.is_finite() and Decimal("0") <= v for v in values)`.
- Lệnh: `.\.venv\Scripts\python.exe -m pytest tests/unit/test_core_hardening.py -o addopts="" -q`
- Quan sát: đúng 2 ca của `test_fits_ledger_numeric_18_2_rejects_out_of_range_or_non_finite` đỏ (`MAX_NUMERIC_18_2 + 0.01` và `1E+20`); các ca âm, NaN, Infinity vẫn xanh vì vế khác còn chặn. Như vậy mỗi vế của điều kiện đều có ca test riêng.
- Khôi phục: `git checkout -- src/finance_ai_lab/core/money.py`, chạy lại và thấy toàn bộ xanh.
- Mở rộng: làm tương tự với fitness test bằng cách thêm `from finance_ai_lab.modules.finance_ap.repository import PostgresInvoiceRepository` vào `src/finance_ai_lab/modules/ai_extraction/router.py`, rồi chạy `tests/unit/test_architecture_boundaries.py`. Test sẽ báo đúng file:dòng vi phạm.

**Bài 4 — Mutation check cho test đồng thời (cần Postgres).**
- Làm: trong `src/finance_ai_lab/modules/finance_ap/repository.py:632-635`, comment lệnh `conn.execute("SELECT id FROM purchase_orders ... FOR NO KEY UPDATE", ...)`, giữ dòng `po = self._po_summary_on(conn, po_number)`.
- Lệnh: `.\.venv\Scripts\python.exe -m pytest tests/integration/test_finance_ap_concurrency.py -v`, chạy 3–5 lần.
- Quan sát: thường fail ở `assert match_statuses.count("MATCHED") == 1` với số MATCHED lớn hơn 1. Nếu lần nào đó xanh, hãy nghĩ vì sao: race phụ thuộc vào thứ tự lập lịch thread, và đó là lý do lab-notes ghi số lần fail trên tổng số lần chạy.
- Khôi phục: `git checkout -- src/finance_ai_lab/modules/finance_ap/repository.py`.

## 8. Câu hỏi tự kiểm

1. Chạy `pytest tests/unit` khi Docker đang tắt. Điều gì xảy ra?
   A. Fixture phiên ném lỗi vì không kết nối được Postgres. B. Mọi test chạy và pass, không có kết nối DB nào. C. Unit test bị skip. D. Pytest treo chờ `connect_timeout`.
   <details><summary>Đáp án</summary>B. `_fresh_test_database` chỉ gọi `recreate_test_database` khi trong phiên có test thuộc thư mục `integration` (`conftest.py:19`). A và D là nhầm lẫn thường gặp khi tưởng fixture `autouse` luôn kết nối DB. Kể cả với integration, khi Postgres tắt thì hàm trả `False` sau tối đa 3 giây (`connect_timeout=3`) chứ không ném lỗi.</details>

2. Vì sao chốt kiểm tên `_test` phải nằm *trước* khi kết nối, không phải sau khi đã kết nối và đọc `current_database()`?
   <details><summary>Đáp án</summary>Hàm không kết nối vào DB đích mà kết nối vào DB quản trị `postgres` để chạy `DROP DATABASE`. Tên DB đích chỉ có trong DSN, nên kiểm từ DSN là cách trực tiếp nhất. Kiểm trước còn đảm bảo không có bất kỳ tác dụng phụ nào (kể cả mở kết nối) khi cấu hình sai. Đây là nguyên tắc "fail closed": cấu hình đáng ngờ thì dừng trước khi làm gì.</details>

3. Một bạn viết test cho trigger 008 chỉ gồm: chạy `UPDATE approval_logs ...` trong transaction `force_rollback=True` bọc trong `try/except`, rồi so dữ liệu trước/sau. Test xanh. Test này chứng minh được gì?
   <details><summary>Đáp án</summary>Gần như không chứng minh được gì. `force_rollback=True` luôn hủy thay đổi, nên dữ liệu trước/sau giống nhau dù có trigger hay không. Mutation check (bỏ trigger rồi chạy) sẽ cho thấy test vẫn xanh. Phải khẳng định chính exception: `pytest.raises(psycopg.errors.RestrictViolation, match="append-only")`.</details>

4. Trong test đồng thời, nếu bỏ `barrier.wait()` thì sao?
   A. Test luôn đỏ. B. Test có thể xanh trên code có lỗi vì các thread chạy gần như tuần tự. C. Test treo. D. Không ảnh hưởng vì pool có 8 connection.
   <details><summary>Đáp án</summary>B. Không có barrier thì thread đầu có thể xong transaction trước khi thread sau bắt đầu, nên race không xảy ra và code lỗi vẫn ra đúng 1 MATCHED. D sai vì số connection chỉ cho phép chạy song song, không ép các thread chạy cùng lúc. Test đồng thời mà không có cơ chế dồn thời điểm thì dễ thành test "xanh may mắn".</details>

5. Khi nào nên dùng `_FakeInvoiceRepo` thay cho Postgres thật? Cho một ví dụ fake *không thể* thay được.
   <details><summary>Đáp án</summary>Dùng fake khi kiểm luồng điều khiển của service/router: replay idempotent không tra PO, overflow bị chặn trước khi INSERT. Fake không thay được khi điều cần chứng minh là hành vi của DB, ví dụ H7: `create_invoice_matched_atomic` của fake không có khóa, nên không thể tái hiện hay chứng minh việc sửa race trên PO. Tương tự với trigger, unique index `COALESCE` và `SKIP LOCKED`.</details>

6. Vì sao PDF mẫu hỏng trên Windows dù file trên GitHub hoàn toàn đúng?
   <details><summary>Đáp án</summary>PDF sinh ra toàn ASCII, không có byte NUL, nên Git đoán là text. Với `core.autocrlf=true`, Git đổi LF thành CRLF khi checkout, làm lệch offset byte trong bảng `xref`. `.gitattributes` với `*.pdf binary` tắt chuyển đổi đó. Nhầm lẫn thường gặp là đi sửa script sinh PDF, trong khi lỗi nằm ở bước checkout.</details>

## 9. Còn mở / giới hạn

- Integration test skip im lặng khi không có Postgres. Trên máy cá nhân cần đọc số `skipped` trong kết quả; chưa có cơ chế ép fail khi chạy trên CI.
- Đã đóng ở commit `17b190b`: tên bước CI không khớp việc bước đó làm (mục 4.3), và docstring `tests/unit/test_ai_extraction_evals.py:1` ghi "6 cases" (nay là "8 cases", khớp `total_cases == 8`).
- Lệch tài liệu và code: lab-notes dùng tên test cũ cho H5 (xem mục 6), H2 (thực tế là `test_transient_provider_failure_does_not_poison_dedup_cache`) và H1 (thực tế là `test_cumulative_three_way_match_and_rejected_does_not_consume_budget`, `test_finance_ap_hardening.py:207`).
- `scripts/migrate.py` mới có test cho commit từng file (H16); backfill, thứ tự và BOM chưa có test riêng. Chưa có test cho mapping `LockNotAvailable` → 409 `DB_LOCK_TIMEOUT`, và cho CHECK `chk_invoices_sod` ở mức DB (test SoD hiện dừng ở tầng Python).
- Chốt `AND version = %s` khi duyệt vẫn chưa có test đỏ khi bỏ riêng nó, vì điều kiện `status IN (...)` chồng lên và cũng chặn người duyệt thứ hai (xem `02-finance-ap.md` bài 4). Đây là phòng thủ nhiều lớp có chủ ý: chỉ một thao tác giữ nguyên trạng thái (ví dụ sửa hóa đơn) mới cần riêng `version`. Lỗ hổng tương tự ở Switch n8n (đọc `linked_invoice_status` trước `math_preview`) đã được đóng bằng assert theo từng rule.
- Không đo coverage. Mutation check làm thủ công, chưa có công cụ tự động như `mutmut`.
- Các phiên pytest dùng chung một DSN không chạy song song được (`DROP ... WITH (FORCE)`); muốn song song phải đặt `FINANCE_AI_LAB_TEST_DSN` riêng.

## 10. Nhật ký thay đổi module

| Ngày | Commit | Thay đổi |
|---|---|---|
| 2026-12-10 | `8fbefc7` | Bản đầu: `tests/unit`, `tests/integration`, `scripts/check.ps1` |
| 2026-12-11 | `5e7e181` | CI GitHub Actions với Postgres service và 4 cổng |
| 2026-12-11 | `4800239` | CI thêm trigger chạy tay `workflow_dispatch` |
| 2026-12-11 | `69d1e78` | Test đồng thời 6 thread cho H7 |
| 2026-12-11 | `ba0601a` | Test outbox `PROCESSING` hết lease (H8) |
| 2026-12-11 | `816ec30` | DB `*_test` dùng một lần, `tests/db_support.py`, `FINANCE_AI_LAB_TEST_DSN` |
| 2026-12-11 | `4a4dcc8` | `.gitattributes`: `*.pdf binary` |
| 2026-12-11 | `540434b` | Test append-only H11, `allow_audit_purge` trong mọi cleanup |
| 2026-12-11 | `32261c7` | Test max attempts của outbox đọc từ settings |
| 2026-12-11 | `564de74` | Thêm `httpx2` vào extra `dev` cho Starlette `TestClient` |
| 2026-12-11 | `d2bdf18`, `d423929` | Test định danh hóa đơn VN (H9) và nghi trùng khi thiếu định danh (H10) |
| 2026-12-11 | `69be840` | Test check xác định và golden eval cho effective confidence (H12) |
| 2026-12-11 | — | Tạo tài liệu học này (chưa commit) |
| 2026-12-11 | `13fe8bf` | Test H13 gọi `_project_env_path()` thật |
| 2026-12-11 | `a1b397b` | Test H14 định tuyến Switch; assert option Webhook cho N1 |
| 2026-12-11 | `88ef06f` | Hai test integration idempotency cho H15 |
| 2026-12-11 | `4d51a23` | `tests/integration/test_migrate_runner.py` (H16) |
| 2026-12-11 | `ef6bbe9` | Test fencing `attempts` khi chủ mới còn `PROCESSING`; test 2 CHECKER duyệt đồng thời (barrier sau bước đọc) |
| 2026-12-11 | `17b190b` | Đổi tên bước CI migrate; docstring eval "8 cases". Tổng 172 test (103 unit, 69 integration) |
