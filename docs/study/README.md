# Ôn tập finance-ai-lab theo từng module

Bộ tài liệu này tách những gì đã làm trong `finance-ai-lab` thành từng module để học dần. Mỗi lần code của một module thay đổi, chỉ cần đọc lại file của module đó và dòng mới nhất trong mục *Nhật ký thay đổi*, thay vì chờ mọi thứ xong rồi đọc một file tổng hợp.

`docs/lab-notes.html` vẫn giữ vai trò sổ tổng: lịch sử theo ngày, bảng lỗi F/I/H/N, flashcard. Các file ở đây là bài học: giải thích cơ chế, chỉ đường đọc code, có bài thực hành và câu hỏi tự kiểm. Trước khi học từng module, đọc bản đồ tổng [../project-flow.md](../project-flow.md) để biết các module nối với nhau thế nào.

## Bức tranh chung trong một phút

Một tờ hóa đơn nhà cung cấp đi qua năm chặng:

```mermaid
flowchart LR
  A["n8n / Portal<br/>gửi file hoặc JSON"] --> B["core<br/>API key, request id,<br/>timeout DB"]
  B --> C["ai_extraction<br/>đọc hóa đơn, kiểm số,<br/>effective confidence"]
  C -->|EXTRACTED| D["finance_ap<br/>đối chiếu PO–GRN,<br/>chống trùng, SoD, duyệt"]
  C -->|MANUAL_ENTRY| H["Người nhập tay"]
  D -->|APPROVED| E["erp_integration<br/>outbox, worker,<br/>đối soát"]
  E --> F["ERP / SAP"]
```

Cách đọc sơ đồ: mỗi ô là một module trong `src/finance_ai_lab/`. Dữ liệu chỉ đi tiếp khi chặng trước đã kiểm xong. Chặng nào nghi ngờ thì hóa đơn rơi về hàng chờ cho người xử lý (`MANUAL_ENTRY` hoặc `NEEDS_FINANCE_REVIEW`), không bao giờ tự ghi sai sổ hay gửi trùng sang ERP.

## Thứ tự học đề xuất

| Thứ tự | File | Học xong thì giải thích được |
|---|---|---|
| 1 | [01-core.md](01-core.md) | Vì sao key quyết định danh tính, tiền phải dùng `Decimal`, request nào cũng có `X-Request-ID`, transaction DB có timeout |
| 2 | [05-database-migrations.md](05-database-migrations.md) | Sáu bảng nghiệp vụ, ràng buộc nào ở DB làm lớp chặn thứ hai, các loại khóa dòng được dùng ở đâu |
| 3 | [02-finance-ap.md](02-finance-ap.md) | Đối chiếu 3 chiều lũy kế, khóa PO khi nộp đồng thời, chống trùng hóa đơn VN, SoD và optimistic lock |
| 4 | [03-ai-extraction.md](03-ai-extraction.md) | Coi output LLM là dữ liệu không tin cậy, cache theo SHA-256, vì sao không tin điểm confidence LLM tự chấm |
| 5 | [04-erp-integration.md](04-erp-integration.md) | Outbox pattern, lease và fencing, xử lý timeout khi không biết ERP đã ghi chưa, đối soát `in_sync` |
| 6 | [06-n8n-hitl.md](06-n8n-hitl.md) | n8n chỉ điều phối còn luật nghiệp vụ nằm ở API, các nhánh cảnh báo, portal React qua BFF (thay `/hitl` cũ) |
| 7 | [07-tests-quality.md](07-tests-quality.md) | Viết test bắt lỗi trước, mutation check, DB test riêng, bốn cổng chất lượng |

Học `core` và `database` trước vì ba module nghiệp vụ đều dựa vào hai phần này. Nếu chỉ có ít thời gian trước buổi phỏng vấn, ưu tiên `finance_ap` và `erp_integration`: đây là hai chỗ có nhiều câu chuyện lỗi về tiền và dữ liệu nhất.

## Cách học một module

1. Đọc mục bài toán và sơ đồ luồng, rồi tự kể lại luồng bằng lời của mình trước khi mở code.
2. Mở code theo thứ tự trong *Bản đồ code*. Với mỗi hàm, trả lời: hàm nhận gì, kiểm gì, ghi gì vào DB.
3. Làm ít nhất một bài *phá thử*: tạm bỏ một chốt chặn rồi chạy test để thấy test bắt được lỗi. Làm trên nhánh nháp (`git switch -c study/<module>`) và khôi phục bằng `git checkout -- <file>`.
4. Trả lời phần *Câu hỏi tự kiểm* mà không xem đáp án, rồi mới mở đáp án để so.
5. Tập kể to một câu chuyện lỗi của module bằng tiếng Anh trong khoảng một phút.

Học xong một module khi tự làm được ba việc: vẽ lại luồng không cần nhìn, chỉ ra một chốt chặn và test bảo vệ nó, giải thích một đánh đổi thiết kế (vì sao chọn cách này, khi nào nên đổi).

## Chuẩn bị môi trường cho bài thực hành

- Unit test không cần DB: `.\.venv\Scripts\python.exe -m pytest tests\unit -q`
- Integration test cần Postgres local cổng 5439: `docker compose up -d postgres`. Lần chạy nào test cũng tự xóa và tạo lại DB `finance_ai_lab_test`, nên không đụng dữ liệu dev trong `finance_ai_lab`.
- Chạy một file: `.\.venv\Scripts\python.exe -m pytest tests\integration\test_finance_ap_concurrency.py -q`

## Giữ tài liệu theo kịp code

Mỗi khi một module thay đổi, cập nhật file của module đó cùng lúc với code:

- thêm một dòng vào *Nhật ký thay đổi module* (ngày, commit, thay đổi gì);
- nếu có lỗi mới được sửa, thêm vào mục *Lỗi đã sửa* với input gây lỗi, cách sửa và tên test;
- nếu luồng đổi, sửa sơ đồ mermaid.

Muốn AI cập nhật giúp, dùng câu như: "cập nhật `docs/study/02-finance-ap.md` theo commit vừa rồi".

## Trạng thái nguồn

Nội dung bám code đến đợt 2026-12-12 trên `main` (portal qua BFF theo ADR-003 đã merge; PRD-002 và hạ tầng K0–K2 đã triển khai — xem nhật ký cuối mỗi file và `docs/project-flow.md`). Khi code và tài liệu khác nhau, code là nguồn đúng.
