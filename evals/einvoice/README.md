# Bộ dữ liệu hóa đơn điện tử giả lập

Từ thư mục gốc, cài các gói cho bộ sinh và truyền đường dẫn đến font TrueType hỗ trợ tiếng Việt. Noto Sans Regular là font dùng theo thiết kế PRD.

```powershell
python -m pip install -e ".[eval,eval-augmentation]"
python scripts/generate_einvoice_dataset.py --font D:/fonts/NotoSans-Regular.ttf
```

Khi môi trường chỉ có Pillow, cài `.[eval]` và thêm `--scan-backend pillow`. Hai chế độ sinh mức nhiễu khác nhau. Manifest ghi rõ chế độ đã sử dụng để báo cáo OCR có thể đối chiếu. Bản `clean` luôn render PDF ở 300 DPI.

Kết quả nằm trong `generated/` và có thể đổi bằng `--out`. Manifest có đáp án lấy từ XML, đường dẫn XML/PDF, danh sách ảnh theo trang cho từng mức scan và kết quả kỳ vọng cho các biến thể XML. Hóa đơn nhiều dòng có hai trang. Biến thể SHA-1 chỉ dành cho ca kiểm tra tương thích. Hóa đơn có dòng chiết khấu `TChat=3` được đánh dấu `MANUAL_ENTRY` theo R2 của PRD, trong khi số liệu giả lập vẫn dùng được để chấm OCR.

Lần đầu chạy tạo khóa CA và khóa người bán giả lập tại `.pki/`. Để tái tạo cùng byte, dùng cùng spec, seed, font, phiên bản thư viện, chế độ scan và thư mục khóa. Có thể dùng `--pki-dir` để tái sử dụng khóa khi đổi thư mục đầu ra. Dùng `generated/trusted-ca.pem` làm CA tin cậy riêng cho lab và lấy MST bên mua từ `company_tax_code` trong manifest. Khóa riêng và toàn bộ kết quả sinh được Git bỏ qua theo đường dẫn mặc định.

## Thử nhận XML qua API

Cấu hình bên dưới dùng dữ liệu từ spec mặc định. Khi chạy API trong Docker, mount tệp CA công khai và dùng đường dẫn của tệp trong container.

```dotenv
COMPANY_TAX_CODE=0000000002
EINVOICE_TRUSTED_CA_PEM=evals/einvoice/generated/trusted-ca.pem
EINVOICE_ALLOW_SHA1=false
```

Gửi multipart field `file` với MIME `application/xml` hoặc `text/xml` tới `POST /api/v1/ai-extraction/invoices`. Thêm `?auto_submit=true` để gửi hóa đơn đã qua kiểm tra sang Finance AP. Mỗi lần gửi XML đều kiểm lại chữ ký và CA đang cấu hình trước khi tái sử dụng kết quả lưu.

Bộ nhận hiện hỗ trợ `HDon/DLHDon` và chữ ký người bán tại `DSCKS/NBan`, tham chiếu nội bộ tới `DLHDon@Id`. MST người bán nằm trong thuộc tính `serialNumber` của chứng thư lab. Bộ kiểm tra dùng lxml cho parse/canonicalization và Cryptography cho xác minh chữ ký RSA và chuỗi tin cậy. SHA-1 cần bật cấu hình riêng. Mẫu XML thực tế và các thuộc tính định danh khác của chứng thư nhà cung cấp vẫn cần đối chiếu.
