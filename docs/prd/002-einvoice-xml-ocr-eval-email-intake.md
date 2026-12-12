# PRD-002: Hóa đơn điện tử XML, đo độ chính xác OCR & tiếp nhận hóa đơn qua email

- **Owner:** IT Enterprise Applications / Finance Ops
- **Status:** Đã triển khai T-201–T-207, T-209, T-210 (chi tiết và bằng chứng chạy thật: `docs/backlog-report.md` mục 10). Còn mở: T-208 (ảnh chụp điện thoại từ bản in giả lập — việc tay).
- **Liên quan:** `docs/prd/001-ap-invoice-automation.md` (M1–M5), JD Application Developer (Full-Stack) mục 3 "Automation & AI Solutions" (n8n, AI integration, OCR)
- **Ước lượng:** 5–6 ngày công, chia 11 task (mục 7)

---

## 0. Tóm tắt

Ba hạng mục đi chung một pipeline và dùng chung một bộ dữ liệu:

1. **XML hóa đơn điện tử là đường chính, OCR là đường dự phòng.** Hóa đơn điện tử VN luôn có file XML ký số. Parse XML thì đúng gần như tuyệt đối, rẻ và có chữ ký để xác thực nguồn gốc. OCR chỉ dùng khi nhà cung cấp gửi mỗi PDF hoặc ảnh scan.
2. **Đo OCR bằng số thật.** Một bộ sinh dữ liệu tạo XML giả lập, render ra PDF tiếng Việt có dấu, rồi làm bẩn thành bản scan. Vì cả ba sinh từ cùng một XML, đáp án chuẩn có sẵn và bảng độ chính xác theo từng trường được tính tự động.
3. **n8n nhận hóa đơn từ hộp thư.** IMAP Trigger tách file đính kèm. Email có XML thì gửi XML, không có thì gửi PDF/ảnh. Sau đó dùng lại toàn bộ workflow intake hiện có.

## 1. Hiện trạng và khoảng trống (static-source, 2026-12-11)

| # | Hiện trạng | Bằng chứng | Hệ quả |
|---|---|---|---|
| H1 | Có 8 golden case, trong đó 7 file `.txt` và 1 PDF lỗi cố ý | `evals/golden_invoices/`, `evals/expected_manifest.json` | Eval chỉ đo logic chặn lỗi, chưa đo được độ chính xác OCR trên bản scan |
| H2 | Provider `local` chỉ dò chuỗi `INVOICE_NO:` trong PDF | `providers.py:154-160` | Không đọc được PDF thật |
| H3 | Provider OpenAI-compatible gặp PDF scan thì trả lỗi | `providers.py:531` | Chỉ có Gemini đọc được PDF/ảnh |
| H4 | Allowlist MIME chỉ gồm PDF/PNG/JPEG/TXT, chưa có XML | `schemas.py:16-23` | Không nhận được hóa đơn điện tử |
| H5 | Bộ sinh PDF mẫu dùng font Type1 Helvetica/Courier | `scripts/generate_sample_pdfs.py:1-8` | Không hiển thị được tiếng Việt có dấu, nên không dùng làm dữ liệu OCR |
| H6 | `invoice_no` không được chuẩn hóa | `finance_ap/schemas.py:48` (không có validator), khóa chống trùng ở `migrations/007` | XML ghi `SHDon=123`, bản in ghi `00000123`: **cùng một hóa đơn lọt qua thành hai bản ghi**, có nguy cơ trả tiền trùng |
| H7 | Model mặc định là `gemini-2.5-flash` và bảng giá chỉ có các model đời 2.x | `config.py` `ai_model_name`, `providers.py` `MODEL_PRICING_PER_MILLION` | Theo một nguồn (SysArt, 12/2026), model này đã bị deprecate. Model không có trong bảng giá bị tính chi phí 0 mà không báo (`estimate_cost_usd`) |
| H8 | Workflow n8n chỉ nhận file qua webhook | `workflows/n8n/ap-invoice-intake.workflow.json` | Chưa có kênh email, là kênh thực tế của bộ phận AP |

## 2. Quyết định đã chốt

| ID | Quyết định | Lý do |
|---|---|---|
| D1 | **Nhánh B (VLM đọc thẳng ảnh) dùng Gemini bản miễn phí, chỉ với dữ liệu giả lập** | Không cần GPU local. Bản miễn phí cho Google dùng dữ liệu để cải thiện sản phẩm và có thể có người đọc, nên **tuyệt đối không gửi chứng từ thật** |
| D2 | OCR mặc định là **Tesseract 5 + `vie`** | Apache 2.0, chạy CPU. Theo benchmark nom-vn (5/2026), đây là engine tốt nhất cho bản in tiếng Việt. PaddleOCR PP-OCRv5 và RapidOCR rớt dấu nhiều |
| D3 | XML là đường chính, OCR là dự phòng | Đúng nghiệp vụ hóa đơn điện tử VN (NĐ 123/2020, NĐ 70/2025) |
| D4 | Dùng **GreenMail** làm mail server khi test | Apache 2.0, chạy Docker, có IMAP, không cần tài khoản thật, không có nguy cơ gửi nhầm ra ngoài |
| D5 | Chỉ dùng thư viện license permissive (Apache/MIT/BSD) | Loại PyMuPDF (AGPL), Surya (weights giới hạn doanh thu), MinerU (điều khoản riêng) |

## 3. Phạm vi

**Trong phạm vi:**
- Parse và verify XML hóa đơn GTGT.
- OCR cho PDF scan và ảnh.
- Eval 3 nhánh kèm báo cáo.
- Workflow n8n nhận qua IMAP.
- Chuẩn hóa số hóa đơn.

**Ngoài phạm vi (ghi backlog):**
- Hóa đơn điều chỉnh/thay thế (thẻ tham chiếu hóa đơn gốc).
- Hóa đơn có **nhiều mức thuế suất**: model hiện chỉ có một `vat_rate`, xem R3.
- Hóa đơn bán hàng, phiếu xuất kho.
- Tra cứu cổng `hoadondientu.gdt.gov.vn`.
- VLM chạy local, VietOCR, PP-StructureV3.
- Đọc chứng từ viết tay.
- Production mail server (TLS, OAuth2 Gmail/M365).

## 4. Yêu cầu

### 4.1 Bộ sinh dữ liệu giả lập (G)

- **G1.** Có một file spec mô tả 6 hóa đơn gốc đủ đa dạng:
  - VND 10%;
  - VND 8%;
  - USD có tỷ giá;
  - nhiều dòng (≥ 12 dòng, có thể sang trang 2);
  - có chiết khấu thương mại;
  - không chịu thuế (`KCT`).

  Tên hàng là tiếng Việt có dấu, theo ngữ cảnh nhà thép tiền chế: thép tấm SS400, xà gồ C200, bu lông neo M24, tôn mạ kẽm…
- **G2.** Mỗi hóa đơn gốc sinh ra:
  1. XML đúng cấu trúc `HDon/DLHDon/...`, **ký XML-DSig bằng CA giả lập** (RSA-SHA256), có thêm một biến thể SHA1;
  2. PDF có **font TTF nhúng** hỗ trợ tiếng Việt (Noto Sans/Serif, license OFL);
  3. ba mức scan: `clean` (render 300 DPI), `noisy` và `bad` (Augraphy).
- **G3.** Sinh thêm các ca lỗi:
  - XML bị sửa số tiền sau khi ký (chữ ký phải hỏng);
  - XML có `DOCTYPE`/entity (phải bị chặn);
  - XML có `NMua/MST` khác MST công ty;
  - XML có 2 mức thuế suất.
- **G4.** Ghi một **manifest đáp án** sinh tự động từ chính dữ liệu XML, có cờ `"synthetic": true`.
- **G5.** Chạy lại với cùng seed phải ra cùng kết quả: cùng manifest, cùng nội dung XML.

*Nghiệm thu:* chạy lệnh sinh một lần ra đủ khoảng 18 bản scan, 6 XML hợp lệ, các ca lỗi và manifest. Mở PDF thấy đúng dấu tiếng Việt.

### 4.2 Luồng XML hóa đơn điện tử (X)

- **X1. Nhận file:** thêm `application/xml` và `text/xml` vào allowlist. Kiểm tra magic bytes: sau BOM/khoảng trắng phải bắt đầu bằng `<?xml` hoặc `<`. Giới hạn kích thước dùng lại `AI_MAX_FILE_BYTES`.
- **X2. Parse an toàn:**
  - `lxml` với `resolve_entities=False`, `no_network=True`, `load_dtd=False`;
  - **từ chối mọi `DOCTYPE`**;
  - XML hỏng → `MANUAL_ENTRY` kèm lỗi rõ ràng, không trả 500.
- **X3. Định tuyến:** file XML luôn đi qua `XmlEInvoiceExtractor`, **không phụ thuộc `AI_PROVIDER`**. Các loại file khác giữ nguyên provider đang cấu hình.
- **X4. Map sang `ExtractedInvoicePayload`** (bảng chi tiết ở mục 5.2). Mọi số tiền phải là `Decimal`.
- **X5. Verify chữ ký người bán** bằng lxml và Cryptography trong bản triển khai T-204:
  - chỉ map dữ liệu từ `DLHDon` đã xác minh, với một tham chiếu nội bộ từ chữ ký tại `DSCKS/NBan`;
  - tin cậy theo CA cấu hình (`EINVOICE_TRUSTED_CA_PEM`);
  - **MST trong chứng thư phải khớp `NBan/MST`**, để chặn trường hợp ai đó ký bằng một chứng thư hợp lệ của người khác;
  - SHA1 chỉ được chấp nhận khi bật `EINVOICE_ALLOW_SHA1=true`.
- **X6. Kiểm tra nghiệp vụ:**
  - `NMua/MST` phải bằng `COMPANY_TAX_CODE`. Thiếu cấu hình này thì XML đi `MANUAL_ENTRY` (fail-closed).
  - Tổng các dòng = `TgTCThue`.
  - `TgTTTBSo` khớp công thức đang dùng ở `failed_extraction_checks`.
- **X7. Kết quả:**
  - Chữ ký hợp lệ và mọi kiểm tra đạt → confidence `1.000`, đi tiếp vào 3-way match như hiện tại.
  - Chữ ký sai, thiếu, hoặc một kiểm tra không đạt → `MANUAL_ENTRY`, ghi lý do vào `validation_errors`.
  - Có nhiều mức thuế suất → `MANUAL_ENTRY` với lý do `MULTI_VAT_RATE_UNSUPPORTED`.
- **X8. Chuẩn hóa số hóa đơn (sửa H6):** khi hóa đơn có mẫu số và ký hiệu và `invoice_no` toàn chữ số thì bỏ số 0 ở đầu (`00000123` → `123`). Cần:
  - migration `009` chuẩn hóa dữ liệu cũ;
  - **regression test** cho ca cùng hóa đơn đến qua XML trước rồi qua OCR sau, phải bị chặn trùng.

*Nghiệm thu:*
- 5 XML hợp lệ ra `EXTRACTED` với 100% trường đúng. Hóa đơn chiết khấu thương mại chạy theo kết quả của R2: chưa chốt được mapping thì phải ra `MANUAL_ENTRY` với lý do rõ ràng.
- Mỗi ca lỗi ở G3 ra `MANUAL_ENTRY` với đúng mã lỗi.
- Test hồi quy chống trùng đạt.

### 4.3 OCR thật và bảng độ chính xác theo từng trường (O)

- **O1. Nhánh A (OCR → LLM):**
  - `pypdfium2` render từng trang ở 300 DPI → Tesseract `vie+eng` → ghép text các trang;
  - gửi text dạng `text/plain` cho **chính `GeminiVisionInvoiceExtractor` hiện có** (provider này đã nhận được text);
  - ảnh PNG/JPEG đi thẳng vào Tesseract.
- **O2. Nhánh B (VLM):** `GeminiVisionInvoiceExtractor` đọc thẳng PDF hoặc ảnh. Không viết code mới cho nhánh này.
- **O3. Nhánh C (lớp text của PDF, làm mốc so sánh):** lấy text bằng `pypdfium2` → Gemini text. Chỉ chạy với bản `clean` dạng PDF.
- **O4. Eval runner theo từng trường** chạy trên manifest G4. Báo cáo theo nhánh × mức scan:
  - (a) độ chính xác của từng trường sau chuẩn hóa: `invoice_no`, `vendor_tax_code`, `invoice_template_code`, `invoice_series`, `currency`, `exchange_rate`, `discount_amount`, `vat_rate`, `declared_subtotal`, `declared_vat`, `declared_total`;
  - (b) **tỷ lệ chứng từ đúng toàn bộ trường quan trọng**: MST, số, ký hiệu, tiền trước thuế, thuế, tổng;
  - (c) dòng hàng: tỷ lệ đúng số dòng, tỷ lệ đúng `quantity`/`unit_price`, CER của `description` (tính bằng `rapidfuzz`);
  - (d) `false_accept_count` (gate cho qua một trích xuất sai) và `false_reject_count` (gate chặn một trích xuất đúng);
  - (e) độ trễ p50, số token, chi phí ước tính theo giá bản trả phí, kèm ghi chú bản miễn phí không tốn tiền.
- **O5. Không đốt quota:**
  - cache kết quả thô theo `(case, nhánh, model, prompt_version)` vào thư mục bị gitignore;
  - giãn cách giữa các lần gọi (tham số);
  - gặp HTTP 429 thì dừng gọn, lần sau chạy tiếp từ cache.
- **O6. Chặn dữ liệu thật:** script eval **từ chối chạy** nếu manifest không có `"synthetic": true`.
- **O7. Báo cáo** ghi ra `evals/reports/ocr-eval-<ngày>.md` và `.json`, kèm tên model, ngày chạy, prompt version, phiên bản Tesseract và **giới hạn của dữ liệu giả lập**.
- **O8.** Bổ sung 3–5 ảnh chụp bằng điện thoại từ bản in của hóa đơn giả lập, làm thủ công.

*Nghiệm thu:*
- Có báo cáo đủ các bảng (a)–(e).
- **`false_accept_count = 0` ở mọi nhánh.** Nếu khác 0 thì đó là phát hiện phải sửa gate trước khi kết thúc.
- Các test cũ trong `test_ai_extraction_evals.py` (8 case) không đổi kết quả.

### 4.4 Tiếp nhận qua email bằng n8n (E)

- **E1.** Workflow mới `ap-invoice-email-intake.workflow.json`:
  1. `Email Trigger (IMAP)`, `Format=Resolved`, file đính kèm nằm ở `attachment_0..n`, chỉ lấy thư `UNSEEN`, đánh dấu đã đọc;
  2. Code node tách mỗi file đính kèm thành một item, kèm `messageId`, `from`, `filename`, `mime`, `size`;
  3. lọc: chỉ giữ `.xml/.pdf/.png/.jpg/.jpeg/.zip`; bỏ ảnh dưới khoảng 10 KB (logo trong chữ ký email);
  4. `.zip` giải nén bằng node Compression có sẵn rồi lọc lại;
  5. gom theo `messageId`: có XML thì chỉ gửi XML, không có thì gửi từng PDF/ảnh;
  6. đặt lại `mimeType` theo đuôi file, vì email hay gắn `application/octet-stream`;
  7. **POST multipart sang webhook intake hiện có** (`/webhook/ap-invoice-intake`) để dùng lại phần routing, cảnh báo và error handler, không nhân bản logic.
- **E2.** Thông tin IMAP chỉ nằm trong **n8n Credentials**, không có trong file JSON. Gắn error workflow `PEB AP Invoice Error Handler`.
- **E3.** Thêm service GreenMail vào `docker-compose.yml` dưới profile `mail` (SMTP 3025, IMAP 3143). Thêm script gửi mail mẫu dùng `smtplib` (thư viện chuẩn) cho 5 kịch bản:
  - XML + PDF;
  - chỉ PDF;
  - file zip;
  - có logo trong chữ ký;
  - gửi lại email cũ.
- **E4.** Không dựa vào địa chỉ người gửi để xác thực, vì email có thể bị giả mạo. Xác thực nguồn gốc là việc của chữ ký XML (X5).

*Nghiệm thu:*
- 5 kịch bản ra đúng trạng thái.
- Email gửi lại trả `deduplicated: true`, không tạo hóa đơn mới.
- `test_n8n_workflows.py` có thêm test cấu trúc và test "không có secret" cho workflow mới.

### 4.5 Yêu cầu phi chức năng

- **Dữ liệu:** key Gemini bản miễn phí chỉ dùng với dữ liệu sinh từ G. Khi bật luồng email với key này, n8n **chỉ được nối vào GreenMail**, không nối vào hộp thư thật. Ghi rõ quy tắc này trong `.env.example` và README.
- **Bảo mật:** chặn XXE (X2); giới hạn kích thước sau khi giải nén zip trong n8n; dùng lại các kiểm tra upload hiện có (magic bytes, cắt đường dẫn trong tên file).
- **CI:**
  - không gọi mạng;
  - unit test mock OCR và Gemini;
  - một integration test cho Tesseract tự `skip` khi máy không có binary;
  - workflow CI cài `tesseract-ocr tesseract-ocr-vie` qua apt.
- **Dependency:**
  - runtime thêm `lxml`, `signxml`, `pypdfium2`, `pytesseract`;
  - extra mới `[eval]` gồm `reportlab`, `augraphy`, `rapidfuzz` (Augraphy kéo theo OpenCV/numpy nặng nên không đưa vào image Docker);
  - Dockerfile cài thêm `tesseract-ocr tesseract-ocr-vie`.
- **Chất lượng:** `scripts/check.ps1` (ruff, ruff format, mypy strict, pytest) phải pass. Ranh giới module giữ đúng `AGENTS.md`: provider mới nằm trong `ai_extraction`, không import `repository` của module khác.

## 5. Thiết kế kỹ thuật

### 5.1 Luồng tổng thể

```mermaid
flowchart LR
  Mail["Hộp thư AP (GreenMail khi lab)"] --> IMAP["n8n Email Trigger (IMAP)"]
  IMAP --> Split["Tách đính kèm, lọc, giải nén zip, gom theo email"]
  Split -->|"có XML: gửi XML"| WH["Webhook intake hiện có"]
  Split -->|"không XML: gửi PDF/ảnh"| WH
  WH --> API["POST /api/v1/ai-extraction/invoices"]
  API --> Route{"content-type"}
  Route -->|"xml"| X["XmlEInvoiceExtractor: parse an toàn, verify chữ ký, map"]
  Route -->|"pdf/ảnh/txt"| P["Provider theo AI_PROVIDER: gemini / ocr_gemini / local"]
  X --> Gate["Pydantic + kiểm tra toán học + effective confidence"]
  P --> Gate
  Gate --> AP["finance_ap: chống trùng (số HĐ đã chuẩn hóa), 3-way match, SoD"]
```

### 5.2 Map XML sang `ExtractedInvoicePayload`

| Trường payload | Thẻ XML | Ghi chú |
|---|---|---|
| `invoice_template_code` | `TTChung/KHMSHDon` | |
| `invoice_series` | `TTChung/KHHDon` | |
| `invoice_no` | `TTChung/SHDon` | Chuẩn hóa theo X8 |
| `currency` | `TTChung/DVTTe` | Chỉ nhận VND/USD/THB, loại khác → `MANUAL_ENTRY` |
| `exchange_rate` | `TTChung/TGia` | Bỏ trống khi là VND |
| `vendor_tax_code` | `NDHDon/NBan/MST` | Dùng validator MST hiện có |
| (kiểm tra, không lưu) | `NDHDon/NMua/MST` | Phải bằng `COMPANY_TAX_CODE` |
| `line_items[]` | `DSHHDVu/HHDVu` với `TChat=1` | `THHDVu` → description, `SLuong` → quantity, `DGia` → unit_price |
| (bỏ, ghi warning) | `HHDVu` với `TChat=2` (khuyến mại) hoặc `TChat=4` (ghi chú) | |
| `discount_amount` | `TToan/TTCKTMai` | Quan hệ với dòng `TChat=3`: xem R2 |
| `vat_rate` | `TToan/THTTLTSuat/LTSuat/TSuat` | `"10%"` → `0.10`; `KCT`/`KKKNT` → `0` kèm warning; có > 1 mức → `MANUAL_ENTRY` |
| `declared_subtotal` / `declared_vat` / `declared_total` | `TgTCThue` / `TgTThue` / `TgTTTBSo` | |
| `po_number` | Không có thẻ chuẩn | Để `None`. Có thể lấy từ `TTKhac` nếu nhà cung cấp ghi, đưa vào backlog |
| `confidence` | — | `1.000` khi chữ ký hợp lệ và mọi kiểm tra đạt |

### 5.3 Cấu hình mới

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `COMPANY_TAX_CODE` | không có | MST công ty mua hàng. Thiếu thì mọi XML → `MANUAL_ENTRY` |
| `EINVOICE_TRUSTED_CA_PEM` | không có | Đường dẫn CA tin cậy. Lab trỏ tới CA giả lập, production trỏ tới chuỗi CA được cấp phép tại VN |
| `EINVOICE_ALLOW_SHA1` | `false` | Có chấp nhận chữ ký SHA1 hay không |
| `AI_PROVIDER` | thêm giá trị `ocr_gemini` | Nhánh A: Tesseract rồi Gemini |
| `AI_MODEL_NAME` | đổi sang model Flash đang có bản miễn phí | Kiểm tra lại trên AI Studio khi chạy; bảng giá có `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-2.5-flash-lite` ở bản miễn phí |
| `OCR_DPI` | `300` | Độ phân giải khi render PDF ra ảnh |

## 6. Stack và license

| Mục đích | Công cụ | License | Dùng ở |
|---|---|---|---|
| Parse XML | `lxml` | BSD | runtime |
| Verify / ký XML-DSig | `lxml` + `cryptography` cho profile RSA của lab | BSD / Apache 2.0 | runtime + bộ sinh dữ liệu |
| Render PDF ra ảnh, lấy lớp text | `pypdfium2` | Apache 2.0 / BSD-3 | runtime |
| OCR | Tesseract 5 + `tessdata vie` + `pytesseract` | Apache 2.0 | runtime (binary cài qua apt hoặc bản UB Mannheim trên Windows) |
| VLM / LLM | Gemini API bản miễn phí | Điều khoản Google | nhánh A và B, chỉ dữ liệu giả lập |
| Tạo PDF tiếng Việt | `reportlab` + font Noto Sans/Serif | BSD / OFL | `[eval]` |
| Làm bẩn bản scan | `augraphy` | MIT | `[eval]` |
| Chấm điểm text | `rapidfuzz` | MIT | `[eval]` |
| Mail server test | GreenMail (Docker `greenmail/standalone`) | Apache 2.0 | compose profile `mail` |
| Workflow | n8n (self-host, node Email Trigger IMAP, Compression, HTTP Request) | Sustainable Use License, cho phép dùng nội bộ | đã có |

## 7. Danh sách việc cần làm

| Task | Nội dung | File chính | Kiểm chứng | Ước lượng |
|---|---|---|---|---|
| **T-201** | Đổi model Gemini mặc định, thêm giá model mới vào `MODEL_PRICING_PER_MILLION`. Model không có giá thì ghi warning thay vì im lặng trả 0 | `core/config.py`, `providers.py`, `.env.example` | unit test `estimate_cost_usd` | 1 giờ |
| **T-202** | Chuẩn hóa `invoice_no` (X8) + migration `009` + **regression test** chống trùng giữa XML và OCR | `finance_ap/schemas.py`, `migrations/009_*.sql`, `tests/integration/...` | test fail trên code cũ, pass sau khi sửa | 0,5 ngày |
| **T-203** | Bộ sinh dữ liệu (G1–G5): spec → XML ký bằng CA giả → PDF có dấu → 3 mức scan + ca lỗi + manifest | `scripts/generate_einvoice_dataset.py`, `evals/einvoice/spec.json`, `evals/einvoice/` | chạy 2 lần ra cùng kết quả; mở PDF kiểm tra dấu | 1 ngày |
| **T-204** | `XmlEInvoiceExtractor` (X1–X7): allowlist, parse an toàn, verify chữ ký, map, kiểm tra nghiệp vụ, định tuyến theo content-type, thêm settings | `ai_extraction/providers.py` (hoặc `einvoice_xml.py`), `service.py`, `schemas.py`, `core/config.py` | unit test từng ca lỗi ở G3 + các XML hợp lệ | 1 ngày |
| **T-205** | Nhánh A: provider `ocr_gemini` (pypdfium2 → Tesseract → Gemini text). Cài Tesseract cho Dockerfile và CI | `providers.py`, `router.py`, `Dockerfile`, `.github/workflows/ci.yml` | unit test mock + integration test `skipif` không có Tesseract | 0,5–1 ngày |
| **T-206** | Eval runner theo từng trường (O4–O7): cache, giãn cách, xử lý 429, chặn manifest không synthetic | `ai_extraction/eval_runner.py`, `scripts/run_ocr_eval.py` | unit test phần chấm điểm với payload mẫu | 0,5–1 ngày |
| **T-207** | Chạy eval 3 nhánh × 3 mức scan, viết báo cáo, sửa gate nếu `false_accept_count > 0` | `evals/reports/ocr-eval-<ngày>.md/.json` | báo cáo đủ bảng (a)–(e) | 0,5 ngày |
| **T-208** | In 3–5 hóa đơn giả lập, chụp bằng điện thoại, thêm vào manifest (làm tay) | `evals/einvoice/photos/` | có trong báo cáo T-207 | 30 phút |
| **T-209** | GreenMail trong compose (profile `mail`) + script gửi 5 kịch bản mail | `docker-compose.yml`, `scripts/send_test_emails.py` | đăng nhập IMAP thấy đủ 5 thư | 0,5 ngày |
| **T-210** | Workflow n8n email (E1–E2) + test cấu trúc + cập nhật runbook | `workflows/n8n/ap-invoice-email-intake.workflow.json`, `tests/unit/test_n8n_workflows.py`, `workflows/n8n/README.md` | chạy 5 kịch bản end-to-end | 0,5 ngày |
| **T-211** | Cập nhật README, `system-context.md`, PRD-001 (mục "Kế tiếp"), `docs/study/` | docs | đọc lại | 1 giờ |

**Thứ tự:** T-201 và T-202 → T-203 → T-204 → T-205 → T-206 → T-207 (T-208 làm song song) → T-209 → T-210 → T-211.

**Việc cần người dùng duyệt hoặc tự làm:**
- tạo Gemini API key bản miễn phí;
- cài Tesseract trên Windows;
- chạy migration `009` trên DB dev;
- sửa `docker-compose.yml` và Dockerfile;
- import workflow vào n8n;
- chụp ảnh ở T-208.

## 8. Definition of Done

- [ ] `scripts/check.ps1` pass. 8 golden case cũ vẫn đạt 100%.
- [ ] 5 XML hợp lệ ra `EXTRACTED` và đúng 100% trường; hóa đơn chiết khấu xử lý theo R2. Mọi ca lỗi XML ra `MANUAL_ENTRY` với đúng mã lỗi.
- [ ] Regression test chống trùng giữa XML và OCR pass.
- [ ] Có báo cáo eval đủ (a)–(e), `false_accept_count = 0` ở mọi nhánh, nêu rõ giới hạn của dữ liệu giả lập.
- [ ] 5 kịch bản email chạy end-to-end qua GreenMail và n8n.
- [ ] Không có chứng từ thật nào được gửi lên Gemini bản miễn phí. Không có secret trong file workflow JSON.

## 9. Rủi ro và câu hỏi mở

| ID | Rủi ro / câu hỏi | Cách xử lý |
|---|---|---|
| R1 | Cục Thuế ban hành **định dạng XML mới ngày 30/5/2025** (n1a.vn dẫn là QĐ 1510, số hiệu chưa tự kiểm tra). Tên thẻ hoặc `PBan` có thể khác QĐ 1450 | Lấy **một file XML thật** chỉ để đối chiếu cấu trúc trên máy local: không commit, không gửi lên Gemini |
| R2 | Chưa rõ quan hệ giữa dòng chiết khấu `TChat=3`, `TTCKTMai` và `TgTCThue` | Đối chiếu QĐ và file thật ở R1 trước khi chốt mapping. Tạm thời có `TChat=3` → `MANUAL_ENTRY` |
| R3 | Hóa đơn nhiều mức thuế suất không biểu diễn được vì model chỉ có một `vat_rate` | Tạm thời `MANUAL_ENTRY` + backlog đổi model sang thuế theo từng dòng (đụng `finance_ap`, migration) |
| R4 | Hạn mức bản miễn phí Gemini (RPM/RPD) chưa biết và có thể đổi | Cache + giãn cách + dừng gọn khi 429 (O5); ghi model và ngày chạy vào báo cáo |
| R5 | Bản scan giả lập không giống hệt scan thật | Bổ sung ảnh chụp điện thoại (T-208); ghi giới hạn này trong báo cáo |
| R6 | Danh tính trong chứng thư VN: MST nằm ở thuộc tính nào của subject còn tùy CA | Lab: CA giả lập đặt MST vào một thuộc tính cố định. Production: đối chiếu với chứng thư thật của từng CA |
| R7 | Số liệu Tesseract/PaddleOCR lấy từ **một** benchmark trên ảnh tổng hợp (nom-vn) | Chính T-207 là phép đo lại trên dữ liệu của project |
| R8 | n8n tự gọi webhook intake của chính nó: webhook hiện không có xác thực | Lab chấp nhận được. Production cần header auth cho webhook, ghi backlog |

## 10. Nguồn tham khảo (truy cập 2026-12-11)

- QĐ 1450/QĐ-TCT, cấu trúc XML hóa đơn điện tử: thuvienphapluat.vn/van-ban/Thue-Phi-Le-Phi/Quyet-dinh-1450-QD-TCT-2021-...-490526.aspx
- Chuẩn định dạng hóa đơn điện tử áp dụng từ 30/5/2025: luatvietnam.net/vn/chuan-dinh-dang-hoa-don-dien-tu-ap-dung-tu-30-5-2025-vbpl136151.html
- NĐ 70/2025/NĐ-CP sửa đổi NĐ 123/2020, hiệu lực 01/06/2025: gdt.gov.vn
- Công cụ đọc XML hóa đơn: n1a.vn/cong-cu/doc-hoa-don-dien-tu-xml
- Benchmark OCR tiếng Việt (nom-vn, 5/2026): nom-vn.nrl.ai/tasks/ocr, github.com/nrl-ai/nom-vn/blob/main/docs/sota_vn_2026q2.md
- So sánh license các OCR engine (12/2026): holofin.ai/guides/best-open-source-ocr-engines/
- signxml: xml-security.github.io/signxml/ (cấu hình SHA1, "see what is signed", thiết lập tin cậy)
- pypdfium2 (license): github.com/pypdfium2-team/pypdfium2; PyMuPDF là AGPL: pymupdf.io/licensing
- Augraphy: github.com/sparkfish/augraphy
- Gemini API: giá và dữ liệu bản miễn phí: aistudio.google.com/docs/pricing; Gemini API Additional Terms (hiệu lực 23/03/2026)
- n8n Email Trigger (IMAP): docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.emailimap; HTTP Request Form-Data: docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.httprequest
- GreenMail: greenmail-mail-test.github.io/greenmail/
