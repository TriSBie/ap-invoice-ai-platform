# Report backlog & review free-tier — finance-ai-lab

- **Ngày lập:** 2026-12-12
- **Phạm vi:** toàn bộ backlog còn mở của repo (PRD-001, PRD-002, ADR-002/003, known-gaps trong code/docs), kèm review chi phí/quota theo nguyên tắc **free-first**: không dùng tính năng/provider bắt trả phí; provider nào tốn tiền phải có chốt chặn tường minh.
- **Trạng thái repo tại thời điểm lập:** nhánh `main` tại `d19b5ed` (đã đồng bộ `origin/main`); working tree còn cụm WIP einvoice chưa commit (mục 2).
- **Loại bằng chứng:** `static-source` (đọc code/docs/migrations) và `runtime`/`test` từ các phiên chạy thật 2026-12-12 (ghi rõ từng mục). Chưa có mục nào trong report này được coi là production-verified.

---

## 0. Tóm tắt điều hành

1. Lõi M1–M5 đã xong và xanh: 4 cổng chất lượng pass (**175 passed, 15 skipped** — 15 skip đều thuộc cụm einvoice, nguyên nhân đã xác định, xem mục 2), stack Docker `--profile full` và n8n webhook chạy end-to-end thật.
2. Backlog còn mở gom thành 4 cụm:
   - **A. PRD-002 (einvoice XML / OCR / email):** T-201–T-204 đã có code nhưng nằm ở working tree chưa commit; T-205–T-211 chưa làm.
   - **B. Portal BFF (ADR-003):** đã implement trên nhánh `feat/portal-bff` (có cả remote), chưa merge vào `main`; cần chốt chính thức ADR-002 vs ADR-003 rồi mới merge.
   - **C. Hardening nhỏ đã ghi nhận trong code/docs:** vài known-gap được chấp nhận rủi ro có chủ ý.
   - **D. Chờ bên ngoài / hoãn:** file XML thật, Gemini API key, ảnh chụp điện thoại, tích hợp Odoo, và nhóm việc production dài hạn.
3. Về chi phí: phần lớn plan là **$0 thật** (local provider, XML/OCR self-host, GreenMail/Redis/n8n self-host). Ba điểm cần khóa chặn trước khi triển khai tiếp: (i) model lạ chưa có bảng giá đang bị báo cáo chi phí **$0.000000** trong khi có thể là endpoint trả phí thật; (ii) Gemini free tier có quota và điều khoản dùng dữ liệu, bật billing nhầm sẽ thành trả phí; (iii) các alias gateway “free” thực chất ăn quota tài khoản upstream và lúc thông lúc chặn — plan không được phụ thuộc vào một alias cụ thể.

---

## 1. Hiện trạng chung (nền để đối chiếu backlog)

- Kiến trúc Modular Monolith 4 lớp (`router → schemas → service → repository`), tiền `Decimal`, fail-closed 2 API key — đã khóa bằng `tests/unit/test_architecture_boundaries.py` và 4 cổng `scripts/check.ps1` (ruff, ruff format, mypy strict, pytest).
- Runtime đã kiểm chứng 2026-12-12: `docker compose --profile full` (postgres/migrate/api/erp-worker) healthy; n8n `n8n-lab` (3.4.5) nhận webhook intake thật đủ 3 nhánh (submitted, deduplicated, manual-entry); live LLM extraction qua gateway cho kết quả `EXTRACTED` khi model thông.
- `AI_MODEL_NAME` đã chuyển từ hardcode trong compose sang lấy từ `.env` (commit `d19b5ed`) — mỗi môi trường tự chọn alias gateway; chỉ `AI_BASE_URL` còn được compose dịch sang `host.docker.internal` vì lý do networking của container.

---

## 2. Cụm A — PRD-002: XML hóa đơn điện tử, OCR, email intake

Nguồn: `docs/prd/002-einvoice-xml-ocr-eval-email-intake.md`. Status của PRD (dòng 4): *“Đang triển khai. T-201–T-204 đã có code. Luồng XML đã kiểm thử với bộ chứng từ ký số giả lập. Đo OCR và nhận email còn mở.”*

### 2.1. Trạng thái từng task (PRD-002 mục 7, dòng 251–263)

| Task | Nội dung | Trạng thái | Bằng chứng / ghi chú |
|---|---|---|---|
| T-201 | Đổi model Gemini mặc định; model không có giá thì cảnh báo thay vì im lặng $0 | 🟡 Có code, chưa commit | `providers.py:118-123` đã log warning khi thiếu giá, nhưng metrics vẫn trả $0 — xem đề xuất P1 |
| T-202 | Chuẩn hóa `invoice_no` + migration `009` + regression chống trùng XML↔OCR | 🟡 Có code | Migration `009` đã có trong repo; cần regression test chạy hết khi dataset khả dụng |
| T-203 | Bộ sinh dữ liệu giả lập G1–G5 (XML ký CA giả, PDF có dấu, 3 mức scan, manifest) | 🟡 Code + dữ liệu đã sinh locally, chưa commit | `evals/einvoice/` đã có `spec.json`, `generated/{xml,pdf,scans,manifest.json,trusted-ca.pem}`, `.pki/` — toàn bộ untracked |
| T-204 | `XmlEInvoiceExtractor` X1–X7 (parse an toàn, verify chữ ký, map, định tuyến) | 🟡 Có code, chưa commit | `src/finance_ai_lab/modules/ai_extraction/einvoice_xml.py` (untracked); 1 dòng sửa mypy `no-any-return` đã áp tại thời điểm lập report này |
| T-205 | Provider `ocr_gemini` (pypdfium2 → Tesseract → Gemini) + Tesseract cho Dockerfile/CI | ⬜ Chưa làm | Cần cài Tesseract (máy dev + image + CI) |
| T-206 | Eval runner theo từng trường O4–O7 (cache, giãn cách, dừng khi 429, chặn manifest không synthetic) | ⬜ Chưa làm | Bổ sung ngân sách call — đề xuất P3 |
| T-207 | Chạy eval 3 nhánh × 3 mức scan, viết báo cáo, sửa gate nếu `false_accept_count > 0` | ⬜ Chưa làm | Gate cứng: `false_accept_count = 0` mọi nhánh |
| T-208 | 3–5 ảnh chụp điện thoại từ bản in giả lập | ⬜ Chưa làm | **Việc tay của người dùng**, làm song song được |
| T-209 | GreenMail trong compose (profile `mail`) + script gửi 5 kịch bản mail | ⬜ Chưa làm | |
| T-210 | Workflow n8n email intake E1–E2 + test cấu trúc + runbook | ⬜ Chưa làm | Dùng lại webhook intake hiện có, không nhân bản logic |
| T-211 | Cập nhật README, system-context, PRD-001, `docs/study/` | ⬜ Chưa làm | Gồm sửa lệch tài liệu: README còn ghi migrations `001..008`, thực tế đã tới `010` |

### 2.2. Vì sao 15 test einvoice đang skip (đã truy nguyên nhân)

- Fixture trong `tests/integration/test_einvoice_xml_api.py:25-29` dùng `pytest.importorskip` cho `reportlab`, `pypdfium2`, `PIL`; unit test dataset cũng skip tương tự (`tests/unit/test_einvoice_dataset.py:11-15`).
- `.venv` hiện chỉ cài `.[dev]`; các gói trên thuộc extra `[eval]` trong `pyproject.toml` nên chưa cài → toàn bộ cụm einvoice skip, **không phải** lỗi logic hay thiếu dataset (dataset đã sinh sẵn).
- Hệ quả: T-203/T-204 chưa được cổng chất lượng bảo vệ cho tới khi cài `.[eval]` và chạy lại. Đây là việc pending đầu tiên nên xử lý (đề xuất P4).

### 2.3. Ngoài phạm vi đã ghi backlog từ đầu (PRD-002 dòng 50–57)

Hóa đơn điều chỉnh/thay thế; hóa đơn nhiều mức thuế suất (đổi model sang thuế theo dòng — rủi ro R3); hóa đơn bán hàng/phiếu xuất kho; tra cứu cổng `hoadondientu.gdt.gov.vn`; VLM local/VietOCR/PP-StructureV3; đọc chứng từ viết tay; production mail server (TLS, OAuth2 Gmail/M365). Các mục này không thuộc đợt triển khai tới.

### 2.4. Việc cần người dùng duyệt/hỗ trợ (PRD-002 dòng 265–271)

Tạo Gemini API key bản miễn phí; cài Tesseract trên máy dev; chạy migration `009` trên DB dev (đã up-to-date ở môi trường hiện tại); duyệt sửa `docker-compose.yml`/`Dockerfile`; import workflow vào n8n; chụp ảnh T-208.

---

## 3. Cụm B — Portal BFF (ADR-003): code xong, chờ chốt & merge

### 3.1. Hiện trạng

- Nhánh `feat/portal-bff` tồn tại cả local lẫn `origin/feat/portal-bff` (worktree `finance-ai-lab-portal/`), gồm `apps/portal-bff` (NestJS 12 + Redis: login/scrypt, session `httpOnly; SameSite=Strict`, CSRF hai lớp, proxy allowlist header, fail-closed khi Redis down) và `apps/hitl-react`. ADR-003 (`docs/adr/003-portal-bff.md` ở nhánh đó) ghi status *“Implemented trên nhánh `feat/portal-bff`”*.
- Trên `main`, `/hitl` vanilla vẫn là portal chính; README tự ghi hạn chế danh tính tự khai và “hướng React + NestJS BFF + Redis (ADR-003 trên `feat/portal-bff`) đang chờ tích hợp” (`README.md:72`); PRD-001 mục “Kế tiếp” cũng liệt kê đây là việc tiếp theo (`docs/prd/001-ap-invoice-automation.md:30`).
- Các nhánh phụ `feat/portal-ui`, `feat/portal-ui-erp`, `feat/portal-ui-extraction`, `feat/portal-ui-invoices`, `feat/portal-ui-session` tồn tại dạng worktree local — là các vòng lặp UI trước đó; cần quyết định khi merge portal (archive hay xóa) để tránh nhiễu.

### 3.2. Điểm còn treo trước khi merge

1. **Chốt quyết định kiến trúc:** ADR-003 bản ở nhánh ghi “cạnh tranh với ADR-002, cần chốt một trước khi merge”, trong khi bản ADR-002 trên `main` đã đánh dấu *Superseded (2026-12-12) bởi ADR-003* — hai nhánh đang lệch tài liệu; cần một quyết định chính thức ghi lại rồi đồng bộ khi merge (nếu chọn ADR-003 thì ADR-002 chuyển Rejected như ADR-003 mục 4 đã phác).
2. **Hạ tầng đi kèm khi merge:** thêm service `redis` và `portal-bff` vào compose của `main` (container `finance-ai-lab-redis` :6380 đang chạy orphan hiện nay chính là tàn dư của nhánh portal dùng chung project name), biến `SESSION_SECRET` vào `.env`/`.env.example`, gỡ trang `/hitl` cũ, link cảnh báo n8n trỏ sang `PORTAL_BASE_URL`.
3. **Giới hạn còn lại của BFF** (ADR-003 mục 3, README của `apps/portal-bff` mục “Giới hạn”):
   - Danh tính lấy từ file user lab `config/dev-users.json`; production thay `UserDirectory` bằng OIDC.
   - Chưa có rate-limit cho login, chưa có hạn tuyệt đối cho phiên (chỉ idle timeout trượt 30 phút).
   - FastAPI vẫn publish cổng 8000 (cho n8n gọi qua host); production chỉ mở cổng BFF, n8n gọi FastAPI qua mạng nội bộ.
4. **Bước tăng cứng sau merge** (ghi trong ADR-003 mục 4): FastAPI chỉ nhận portal key từ mạng nội bộ (hoặc mTLS) thay vì dựa vào việc giữ bí mật key.

### 3.3. Giá trị nếu merge

SoD/RBAC có hiệu lực thật (danh tính từ phiên phía server, trình duyệt không giữ secret) — đây là hạn chế bảo mật lớn nhất còn tồn tại trên `main` hiện nay: ai có `PORTAL_API_KEY` đều tự xưng được `CHECKER`/`ADMIN`.

---

## 4. Cụm C — Hardening nhỏ đã ghi nhận, chưa xử lý

| # | Nội dung | Nguồn bằng chứng | Đánh giá |
|---|---|---|---|
| C1 | Lookup nghi trùng hóa đơn không được serialize giữa các invoice khác PO/không PO gửi song song: hai request cùng MST+số, một bên thiếu ký hiệu, có thể cùng lọt `AUTO_VALIDATED` | `src/finance_ai_lab/modules/finance_ap/repository.py:635` (comment “Known gap”); `docs/study/02-finance-ap.md:242` | Rủi ro được chấp nhận có chủ ý vì hiếm; trùng chính xác vẫn bị unique index chặn. Xử lý khi bề mặt tấn công lớn hơn |
| C2 | Chưa có test bắt riêng điều kiện optimistic-lock `version` độc lập với `status IN (...)` | `docs/study/02-finance-ap.md:390` | Chưa phải lỗi: hiện chưa có thao tác tăng `version` mà vẫn giữ trạng thái chờ duyệt |
| C3 | `AI_MIN_CONFIDENCE=0` làm vô hiệu confidence gate (kể cả khi deterministic check fail) | Đã ghi trong `docs/study/03-ai-extraction.md` | Edge cấu hình: cân nhắc chặn `0` ở validator khi provider không phải `local`, hoặc ghi rõ cảnh báo trong `.env.example` |
| C4 | Tài liệu lệch: README ghi migrations `001..008`, thực tế đã có `009`, `010` | `README.md` mục cấu trúc thư mục; thư mục `migrations/` | Việc nhỏ thuộc T-211 |
| C5 | Instance n8n lab: cảnh báo deprecation của n8n 3.4.5 (`WEBHOOK_URL` → `N8N_WEBHOOK_URL`, `N8N_RUNNERS_ENABLED` hết dùng, thiếu Python task runner); `OPS_ALERT_WEBHOOK_URL` đang trống; error-workflow phải chọn lại qua UI trên instance dựng mới | Log khởi động n8n-lab; `workflows/n8n/README.md:57,114` | Chỉ ảnh hưởng lab; alert trống chấp nhận được vì node `continueOnFail` |

---

## 5. Cụm D — Đang chờ bên ngoài hoặc hoãn dài hạn

| # | Việc | Đang chờ gì | Ghi chú |
|---|---|---|---|
| D1 | Đối chiếu định dạng XML mới (30/5/2025) và chốt mapping dòng chiết khấu `TChat=3` (R1/R2) | **Một file XML thật** — chỉ đối chiếu cấu trúc trên máy local, không commit, không gửi lên dịch vụ ngoài | Chưa có thì tạm `MANUAL_ENTRY` khi gặp `TChat=3` (.đã chốt tạm thời trong PRD) |
| D2 | Eval nhánh VLM (T-207 nhánh B) | Gemini API key bản miễn phí do người dùng tự tạo; hạn mức quota chưa biết và có thể đổi (R4) | Chỉ chạy với dữ liệu giả lập (D1/O6) |
| D3 | Chạy OCR nhánh A (T-205) trên máy dev | Cài Tesseract 5 + `vie` trên Windows (bản UB Mannheim) hoặc trong Docker | Docker/CI cài qua apt không tốn phí |
| D4 | Ảnh chụp điện thoại bản in giả lập (T-208) | Người làm thủ công, ~30 phút | Làm song song với T-207 |
| D5 | Tích hợp Odoo | Quyết định ERP — **đang hoãn** | PRD-001 dòng 30 ghi “đang hoãn”; ERP hiện tại là client mô phỏng qua outbox |
| D6 | Nhóm production dài hạn | OIDC/SSO thật, rate-limit login, header auth cho webhook n8n↔n8n (R8), mail thật TLS/OAuth2, CA thật cho verify XML (R6), hóa đơn nhiều thuế suất (R3) | Đều đã ghi backlog trong PRD/ADR; không thuộc đợt triển khai tới |

---

## 6. Review free-tier: cái gì $0 thật, cái gì “free” có điều kiện, cái gì dễ thành trả phí

Nguyên tắc áp dụng cho toàn bộ đề xuất ở mục 7: **mặc định $0; tính năng/provider tốn tiền chỉ bật khi chủ động cấu hình và có trần kiểm soát; chi phí “chưa biết” không được hiển thị thành $0.**

### 6.1. $0 thật (self-host / local / OSS)

- Provider `local` (mặc định, `core/config.py:45`): trích xuất luật xác định offline, chi phí biên bằng 0 (`providers.py:26`).
- XML extractor: `lxml` (BSD) + `cryptography` (Apache-2.0) — đã chốt trong stack PRD-002 mục 6; không cần `signxml` thương mại nào.
- OCR nhánh A: Tesseract 5 + `pytesseract` + `pypdfium2` (Apache/BSD) chạy CPU local.
- Bộ sinh dữ liệu/eval: `reportlab`, `augraphy`, `rapidfuzz` (MIT/BSD) — riêng `augraphy` kéo OpenCV/numpy nặng nên nằm ở extra `[eval]`/`[eval-augmentation]`, không vào Docker image runtime.
- Hạ tầng: PostgreSQL, Redis, GreenMail (Docker local), n8n self-host cho dùng nội bộ theo Sustainable Use License (miễn phí nội bộ; không nhúng/resell), NestJS BFF.
- CI: unit/integration mock hoàn toàn, không gọi mạng (yêu cầu phi chức năng PRD-002 mục 4.5); GitHub Actions trên repo public không tốn phí phút.

### 6.2. Free nhưng có quota/điều khoản (không phải vô hạn)

- **Gemini free tier:** $0 tiền mặt khi còn trong hạn mức AI Studio, nhưng (a) hạn mức RPM/RPD thay đổi theo thời gian (R4), (b) điều khoản bản miễn phí cho phép Google dùng dữ liệu đầu vào để cải thiện sản phẩm — plan đã cấm chứng từ thật (D1/O6). Nếu project bật billing, phần vượt free quota sẽ tính tiền thật; bảng giá tại `providers.py:19-22` cho thấy mức nhỏ nhưng khác 0 (ví dụ `gemini-2.5-flash` $0.30/$2.50 mỗi 1M token in/out).
- **Gateway alias (9router và tương tự):** các alias `oc/*-free` là free đúng nghĩa; các alias `cx/*`, `ag/*`, combo… ăn quota tài khoản upstream (ChatGPT/Codex/Antigravity…) — $0 tiền mặt cho người đã có thuê bao nhưng hữu hạn và lúc gián đoạn (đã ghi nhận thực tế: alias `Claude`/`ag/claude-sonnet-5-5-low` bị upstream 403 với thời gian reset; `cx/gpt-6-luna` thông nhưng hiển thị chi phí $0 trong khi vẫn đốt quota). Vì vậy plan không được phụ thuộc vào một alias cụ thể; cấu hình qua `.env` (commit `d19b5ed`) là đúng hướng.
- **Webhook.site / dịch vụ alert ngoài:** free tier giới hạn, không cần thiết cho lab — để trống `OPS_ALERT_WEBHOOK_URL` là chấp nhận được.

### 6.3. Rủi ro trả phí ngầm — phát hiện chính

**F1. Model lạ chưa có bảng giá bị báo cáo $0.** `estimate_cost_usd` (`providers.py:118-127`): không tìm thấy model trong `MODEL_PRICING_PER_MILLION` (dòng 18–27) thì log warning phía server rồi trả `Decimal("0.000000")`. Hệ quả: nếu cấu hình `AI_BASE_URL` trỏ tới endpoint trả tiền thật (OpenAI/OpenRouter tính theo token) với tên model không có trong bảng, dashboard FinOps vẫn hiển thị $0 trong khi hóa đơn thật phát sinh. Ngược lại, với alias gateway free/quota thì $0 tiền mặt là đúng nhưng che mất việc tiêu thụ quota. — Đây là phần T-201 còn thiếu: PRD yêu cầu “ghi warning thay vì im lặng trả 0”, hiện mới dừng ở log server, chưa lên metrics/record.

**F2. Bảng giá hiện tại chứa giá trả phí cho model Gemini/Claude** (`providers.py:19-25`). Bản thân bảng giá không tốn tiền, nhưng nó là bằng chứng hệ thống sẵn sàng gọi các model trả phí khi được cấu hình — cần chốt chặn cấu hình (mục 7, P2) chứ không chỉ dựa vào thói quen vận hành.

**F3. Eval quy mô lớn dễ đốt quota/billing nếu không có trần.** T-207 chạy 3 nhánh × 3 mức scan × nhiều ca + retry: không cache/giãn cách sẽ lặp call thừa; gặp 429 mà retry mù sẽ vừa tốn quota vừa nhiễu kết quả. PRD đã thiết kế đúng (O5: cache theo `(case, nhánh, model, prompt_version)`, giãn cách, dừng khi 429) — cần bổ sung trần call cứng (P3).

**F4. Email thật là ranh giới đỏ.** Khi bật luồng email (T-210) với Gemini key free, chỉ được nối GreenMail local; nối hộp thư thật vừa lộ chứng từ lên dịch vụ free (vi phạm điều khoản dữ liệu) vừa phát sinh tính năng production trả phí (TLS/OAuth2) ngoài phạm vi. Quy tắc này đã ghi ở PRD-002 mục 4.5, cần giữ nguyên khi triển khai.

---

## 7. Đề xuất (đưa vào backlog triển khai)

### P1 — FinOps trung thực cho model chưa có bảng giá (hoàn thiện T-201)

- **Thay đổi:** `estimate_cost_usd` trả kết quả “unknown” thay vì $0 khi model ngoài bảng; metrics tách `unknown_cost_count` (và token của các model đó); warning được surface ra ngoài log (ví dụ ghi chú trong extraction record/metrics) để người vận hành thấy ngay.
- **Tiêu chí nghiệm thu:** unit test cho model lạ (cost = unknown, không phải 0); model `local-rule-v1` và alias free tường minh vẫn $0; các model đã có giá giữ nguyên số học `Decimal` hiện tại.

### P2 — Free-by-default có chốt chặn cấu hình

- **Thay đổi:** giữ mặc định `AI_PROVIDER=local`; ghi rõ trong `.env.example` rằng `gemini`/`openai_compatible` là chế độ chủ động bật, model/alias do từng gateway định nghĩa, và “chi phí hiển thị $0 với model lạ không đồng nghĩa miễn phí”; cân nhắc chặn `AI_MIN_CONFIDENCE=0` ngoài môi trường test (C3).
- **Tiêu chí nghiệm thu:** khởi động thiếu key của provider đã chọn vẫn fail-closed như hiện tại (`core/config.py:59-70`); tài liệu không còn mệnh đề tĩnh kiểu “alias X đang trả 200”.

### P3 — Trần ngân sách cho eval OCR (T-206/T-207)

- **Thay đổi:** eval runner có dry-run in số call dự kiến trước khi chạy; cache thô theo `(case, nhánh, model, prompt_version)` vào thư mục gitignore; giãn cách cấu hình được; dừng gọn khi HTTP 429 và chạy tiếp từ cache; thêm env trần cứng (ví dụ `AI_EVAL_MAX_CALLS`) với mặc định thận trọng; giữ guard O6 (từ chối chạy nếu manifest không `synthetic: true`); chạy nhánh $0 (A: OCR local, C: text layer) trước, nhánh B (VLM) chỉ khi có Gemini key free.
- **Tiêu chí nghiệm thu:** báo cáo đủ bảng (a)–(e) của O4; `false_accept_count = 0` mọi nhánh; chạy lại eval không phát sinh call mới khi cache đủ; không chứng từ thật nào lọt vào bất kỳ call nào.

### P4 — Chốt cụm einvoice WIP (T-201–T-204) thành commit riêng

- **Thay đổi:** cài extra `[eval]` trong `.venv` (reportlab/pypdfium2/Pillow) để 15 test einvoice hết skip; chạy lại `scripts/generate_einvoice_dataset.py` kiểm chứng tính lặp lại (G5: cùng seed → cùng manifest); chạy full gates; commit riêng `feat(einvoice): …` gồm đúng các file T-201–T-204 (kèm crop/điều chỉnh nếu `augraphy` quá nặng cho CI thì giữ nó ở extra tùy chọn, không bắt buộc).
- **Tiêu chí nghiệm thu:** `scripts/check.ps1` xanh với test einvoice được chạy thật (skip chỉ còn với lý do thiếu binary Tesseract nếu có, ghi rõ); 8 golden case cũ không đổi kết quả; không đưa secret/ca thật vào git (`.pki` sinh locally phải được gitignore/không commit key riêng).

### P5 — Chốt ADR và merge Portal BFF

- **Thay đổi:** ghi quyết định chính thức ADR-002 vs ADR-003 (khuyến nghị theo ADR-003 như `main` đã đánh dấu Superseded); merge `feat/portal-bff` vào `main`; thêm `redis` + `portal-bff` vào compose kèm profile; `SESSION_SECRET` vào mẫu `.env`; gỡ `/hitl` vanilla; link n8n dùng `PORTAL_BASE_URL`; quyết định số phận các nhánh `feat/portal-ui-*`.
- **Tiêu chí nghiệm thu:** `npm run check` phía BFF và `scripts/check.ps1` phía Python cùng xanh; smoke SoD qua BFF: maker tạo hóa đơn rồi tự duyệt bị chặn, checker khác duyệt được, header `X-Actor-*` tự khai từ trình duyệt bị bỏ qua; đường n8n `svc-n8n` không đổi hành vi (regression test hiện có vẫn xanh).

### P6 — Triển khai OCR/email theo đúng thứ tự PRD-002 (T-205 → T-210)

- **Thay đổi:** T-205 (provider `ocr_gemini` + Tesseract trong Dockerfile/CI) → T-206/T-207 (theo P3) → T-209 (GreenMail profile `mail` + script 5 kịch bản) → T-210 (workflow email dùng lại webhook intake, IMAP chỉ trong n8n Credentials).
- **Tiêu chí nghiệm thu:** T-207 đạt gate ở P3; 5 kịch bản email ra đúng trạng thái, gửi lại email cũ trả `deduplicated: true` không tạo hóa đơn mới; test cấu trúc workflow mới + test “không secret trong JSON” pass; GreenMail là mail server duy nhất được nối khi dùng Gemini key free.

### P7 — Dọn nợ lab & tài liệu (T-211 + C3–C5)

- **Thay đổi:** cập nhật README (migrations tới `010`), `system-context.md`, PRD-001 và study notes; sửa env deprecation của n8n-lab (`N8N_WEBHOOK_URL` thay `WEBHOOK_URL`, bỏ `N8N_RUNNERS_ENABLED`); cân nhắc cảnh báo/chặn `AI_MIN_CONFIDENCE=0`; xử lý C1/C2 khi có dịp đụng vào transaction tương ứng (không phát sinh đợt riêng nếu rủi ro còn thấp).
- **Tiêu chí nghiệm thu:** đọc README triển khai được từ đầu tới cuối không gặp số liệu lệch; n8n-lab khởi động không còn cảnh báo deprecation thuộc diện sửa được tại lab.

---

## 8. Thứ tự thực hiện đề xuất

1. **P4 trước** — chốt einvoice WIP có sẵn code: rẻ nhất, biến 15 test skip thành bằng chứng thật.
2. **P1 + P2** — sửa FinOps và tài liệu cấu hình: nhỏ, chặn rủi ro trả phí ngầm cho mọi đợt sau.
3. **P5** — merge Portal BFF: đóng hạn chế bảo mật lớn nhất còn lại của `main`.
4. **P6 (T-205→T-210)** — chỉ bắt đầu khi thỏa điều kiện chờ ở mục 5 (Tesseract, Gemini key free, quyết định R2 nếu muốn xử lý ca chiết khấu XML); T-208 làm song song bất cứ lúc nào có điều kiện chụp.
5. **P7** — tài liệu và bảo trì lab đi kèm từng đợt ở trên, không dồn cuối.

---

## 9. Câu hỏi mở cần người dùng quyết sẽ

1. Chốt chính thức ADR-003 thay ADR-002 (để merge Portal BFF ở P5) — hay giữ phương án session trong FastAPI?
2. Có cung cấp được một file XML hóa đơn thật (chỉ đối chiếu cấu trúc local, không commit/gửi đi) để xử lý R1/R2 không? Nếu không, giữ nguyên phương án tạm `MANUAL_ENTRY` cho dòng `TChat=3`.
3. Gemini API key bản miễn phí cho eval nhánh B do người dùng tự tạo — xác nhận chủ trương này (đề xuất P3/P6 phụ thuộc).
4. `augraphy` cho bộ sinh dữ liệu scan: giữ trong `[eval]` mặc định hay tách extra riêng để máy dev/CI nhẹ hơn?
5. Odoo: tiếp tục hoãn vô thời hạn, hay chuyển thành backlog có mốc khi chốt ERP?

---

## Phụ lục — Chỉ mục bằng chứng

- Task & trạng thái PRD-002: `docs/prd/002-einvoice-xml-ocr-eval-email-intake.md:4`, bảng task dòng 251–263, ngoài phạm vi dòng 50–57, rủi ro R1–R8 dòng 286–293, việc cần người dùng dòng 265–271.
- Kế tiếp của PRD-001: `docs/prd/001-ap-invoice-automation.md:30` (Portal BFF, XML/OCR/email, Odoo hoãn).
- ADR-002 (superseded trên `main`): `docs/adr/002-portal-session-auth.md:4`. ADR-003 (nhánh portal): `docs/adr/003-portal-bff.md:4,44-61`.
- Giới hạn portal hiện tại: `README.md:72`.
- Known-gap đồng thời: `src/finance_ai_lab/modules/finance_ap/repository.py:635`; `docs/study/02-finance-ap.md:242,390`.
- Skip einvoice: `tests/integration/test_einvoice_xml_api.py:25-29`, `tests/unit/test_einvoice_dataset.py:11-15`.
- Pricing/FinOps: `src/finance_ai_lab/modules/ai_extraction/providers.py:18-27,118-127`; mặc định provider/model: `src/finance_ai_lab/core/config.py:10,45-46`; fail-closed theo provider: `core/config.py:59-70`.
- Model lấy từ `.env`: `docker-compose.yml` (service `api`, khối `environment`) và `.env.example` (mục AI_MODEL_NAME) sau commit `d19b5ed`.
- Error-workflow n8n phải set qua UI trên instance mới: `workflows/n8n/README.md:57,114`.

---

## 10. Nhật ký triển khai (bắt đầu 2026-12-12, theo thứ tự mục 8)

- **P4 — DONE (commit `f20f116`, đã push):** cài extra `[eval]` vào `.venv`; 15 test einvoice hết skip và pass (nguyên nhân skip là thiếu `reportlab/pypdfium2/PIL`, dataset đã sinh sẵn); sinh lại dataset bằng backend pillow cho kết quả định xác (manifest hash giống hệt qua 2 lần chạy, 11 XML byte-identical, 21 scan + 6 PDF); full gates **190 passed, 0 skipped**. Cụm T-201–T-204 đóng thành một commit `feat(einvoice)` riêng; `generated/` và `.pki/` giữ gitignore.
- **P1 — DONE (commit kèm mục nhật ký này):** model ngoài `MODEL_PRICING_PER_MILLION` trả cost **unknown** thay vì $0 — `estimate_cost_usd` trả `None`, cột `estimated_cost_usd` bỏ NOT NULL bằng migration `011`, DTO/record dùng `Decimal | None`, metrics thêm `unknown_cost_count`. Verify runtime: extraction live bằng `cx/gpt-6-luna` cho `estimated_cost_usd = null` và metrics `unknown_cost_count = 1` (các dòng lịch sử ghi $0 vẫn giữ nguyên, việc đếm unknown áp dụng từ nay về sau). Unit test model lạ cập nhật theo hợp đồng mới; gates **192 passed** (thêm 2 test validator ở P2).
- **P2 — DONE (cùng commit trên):** validator chặn `AI_MIN_CONFIDENCE=0` với provider ngoài `local` (local vẫn được phép cho offline deterministic/test); `.env.example` ghi rõ provider ngoài local có thể tốn quota/chi phí, model lạ báo cost unknown, Gemini free tier chỉ dùng dữ liệu giả lập.
- **P5 — DONE (merge `18afd27` + fix `8393280`, đã push cùng đợt):** merge `feat/portal-bff` vào `main` (4 commit nhánh + merge commit); xung đột chỉ ở `.env.example` và `workflows/n8n/README.md`, đã xử lý bằng cách giữ cả biến einvoice của main lẫn `SESSION_SECRET` của portal, và giữ rule hóa đơn đã chốt (4 nhánh) của main kết hợp link `portal_url`. ADR-003 chuyển Accepted, ADR-002 giữ Superseded. Sau merge: `/hitl` trả 404, portal React+BFF phục vụ tại `:3000` kèm `redis` thành service chính thức trong compose. Phát hiện và sửa một lỗi tích hợp: BFF làm rơi header `Idempotency-Key` khiến tạo invoice qua portal luôn 422 — đã sửa allowlist + unit test (`8393280`). Verify runtime end-to-end qua BFF: header `X-Actor-*` giả mạo bị lột (invoice tạo bởi `maker.an` đúng phiên), checker tự duyệt invoice của mình bị `403 SOD_VIOLATION`, checker thứ hai duyệt thành công, maker duyệt bị `403 FORBIDDEN_ROLE`; webhook n8n dedup không đổi hành vi. Gates sau merge: Python 188 passed, BFF `npm run check` xanh (21 tests), React `npm run check` xanh. Giới hạn còn lại như mục 3.2 (OIDC, rate-limit login, publish cổng 8000) giữ nguyên backlog.
- **T-205 — DONE (commit `5c89830`):** nhánh `ocr_gemini` — `OcrGeminiInvoiceExtractor` render PDF ở `OCR_DPI` (mặc định 300) hoặc OCR ảnh trực tiếp bằng Tesseract `vie+eng` (local, $0), rồi gửi text cho Gemini; OCR lỗi/rỗng rơi `MANUAL_ENTRY` không 500. Runtime thêm `Pillow`/`pypdfium2`/`pytesseract`, Dockerfile và CI cài `tesseract-ocr-vie`. Verify runtime trong container api: Tesseract 5.5.0 đọc scan sạch tiếng Việt đúng mẫu số/ký hiệu/MST/số tiền. Kèm tái sinh OpenAPI snapshot + React types bị lệch từ thay đổi DTO ở P1.
- **T-206 — DONE (commit `d432e99`, sửa ở `4123bcd` + `0e9b5ac`):** eval runner đa nhánh (`xml`, `textlayer`, `ocr-<level>`) chấm theo từng trường + dòng hàng, guard synthetic, cache theo `(case, nhánh, model, prompt_version, fingerprint của nội dung prompt)`, trần `max_calls`, dừng nhánh khi gặp 429; CLI `scripts/run_ocr_eval.py` ghi báo cáo MD/JSON. `false_accept` được định nghĩa lại cho đúng nghĩa “chấp nhận trích xuất sai”: ca chiết khấu expected MANUAL theo policy XML R2 nhưng trích đúng toàn bộ trường qua OCR không tính là false accept.
- **T-207 — DONE (báo cáo kèm commit này):** chạy thật cả 3 nhánh trên dataset giả lập (seed 42, backend pillow, trong container api có Tesseract; inner provider thực tế là gateway OpenAI-compatible vì lab không có Gemini key — lệch thiết kế PRD ghi nhận tại đây, chi phí tiền mặt $0, 24 ca unknown-cost do model ngoài bảng giá). Kết quả: **false_accept = 0 ở mọi nhánh**; doc-exact: xml 5/6 (ca chiết khấu MANUAL đúng policy R2) + variants 5/5, textlayer 6/6, ocr-clean 6/6, ocr-noisy 5/6, ocr-bad 5/6 (false-reject fail-safe ca non-taxable ở noisy/bad khi OCR nhiễu). Lỗi prompt `vat_rate` trả phần trăm thay vì phân số (gốc rễ của loạt reject lượt đầu) đã sửa ở `4123bcd`. Báo cáo: `evals/reports/ocr-eval-20261212.md` + `.json`.
- **T-209 — DONE:** service `greenmail/standalone:2.1.0` dưới compose profile `mail` (SMTP 3025/IMAP 3143/API 8080, chỉ dữ liệu giả lập) + `scripts/send_test_emails.py` (stdlib) gửi 5 kịch bản; verify IMAP đọc lại đủ 5 mail đúng đính kèm.
- **T-210 — DONE:** workflow `ap-invoice-email-intake` (IMAP UNSEEN → tách đính kèm/lọc logo <10KB → rẽ ZIP qua Compression → gom theo `messageId` ưu tiên XML → POST webhook intake hiện có), credential IMAP chỉ nằm trong n8n Credentials (file GitOps giữ placeholder), runbook trong `workflows/n8n/README.md`, test cấu trúc trong `tests/unit/test_n8n_workflows.py`. Verify runtime trên lab: tạo credential bằng CLI import, import + publish workflow, poll IMAP xử lý đợt mail mới và tạo extraction thật ở FastAPI cho cả nhánh XML trực tiếp, XML trong ZIP và PDF. Hai lỗi tích hợp đã sửa trong quá trình verify: tên type đúng là `n8n-nodes-base.emailReadImap` và `customEmailConfig` phải là JSON (`["UNSEEN"]`); Code node dùng `$input.all()`.
- **T-211 — DONE:** README cập nhật (Switch 4 nhánh, ma trận xác thực qua BFF, stack full gồm redis/portal), status PRD-001/PRD-002 theo thực tế, nhật ký study 03/05/06 thêm dòng cho các commit trên; env lab n8n bỏ `N8N_RUNNERS_ENABLED` và đổi `WEBHOOK_URL` → `N8N_WEBHOOK_URL` theo deprecation của n8n 3.4.5 (restart + regression webhook đạt).
- **K0/E2E phục hồi mail — DONE (verify runtime cô lập):** workflow email không còn bỏ tệp theo cùng tên/chưa nội dung và không lọc XML nhỏ theo kích thước (logo nhỏ theo tên tường minh mới bị loại, còn lại chuyển tiếp kèm cờ soát). Harness đóng gói `tests/e2e/mail_recovery/` chạy stack GreenMail→n8n→FastAPI(local)→Postgres tách biệt hoàn toàn (network/volume/secret riêng, DB `*_test`, không dùng `.env` dev). Kết quả lần chạy đạt: hai mail trùng subject/tên tệp tạo 2 execution lỗi thật khi API down; binary còn nguyên sau restart n8n; cả hai khôi phục bằng **n8n execution retry từ binary gốc**; replay bằng retry lại execution lỗi gốc không tạo thêm extraction/invoice (SHA dedup); cặp rendition XML+PDF vẫn đúng một khoản phải trả cho invoice 101. Giới hạn ghi nhận: mark-unseen thư gốc không kích hoạt lại (trigger theo dõi UID cuối), execution đã success không retry được (409); những đường này không dùng để kết luận phục hồi. Bằng chứng chi tiết ở `tests/e2e/mail_recovery/runs/<run-id>/` (gitignore).
- **K1 — DONE (diễn tập, bằng chứng runtime):** dump PostgreSQL dev bằng `pg_dump` trong container, restore vào container Postgres tạm riêng (`tests/e2e/mail_recovery/restore_drill.py`, DB đích `finance_ai_lab_restore_test`, mật khẩu ephemeral, đã xóa container sau diễn tập). Migration runner trên DB restore báo “Up to date” (11 bản, tới `011`). Snapshot đối soát khớp tuyệt đối nguồn↔đích: 5 invoices (VND 972.000; USD 4.320), 9 `approval_logs`, outbox `SENT`=2, 16 extractions, approved-no-outbox = 0, sent-not-posted = 0. Chưa bật worker/API nào trỏ vào DB restore; dump giữ ở `runs/restore-<id>/` (gitignore). Giới hạn: diễn tập cùng máy dev (chứng minh restore được, chưa chứng minh mất máy), và outbox “outcome unknown” phía ERP thật vẫn cần đối chiếu theo idempotency key trước khi dispatch lại sau mọi restore (mục 4).
- **K2 — DONE (kind local, manifest trong commit này):** `deploy/k8s/base` (namespace, ConfigMap, PostgreSQL StatefulSet+PVC, Redis, migrate Job, API, ERP worker, Portal BFF) + `overlays/local` (image local) và `scripts/kind-up.ps1` dựng theo thứ tự DB → migration Job → workloads, secret tạo từ `.env` local/khớp cluster cũ và không bao giờ in giá trị. Hai sửa nền tảng đi kèm ở commit `b07a514`: `/ready` kiểm DB thật và advisory lock cho migration runner. Verify runtime: cluster kind `finance-ai-lab` lên đủ pod, Job áp đủ 11 migrations vào DB mới, API `/ready` 200, portal login `maker.an` + proxy invoices qua BFF đều 200 (DB mới chưa có invoice), worker chạy image dùng chung. Giới hạn: kind một node chỉ chứng minh rollout/restart/migration theo thứ tự, không chứng minh HA; Job bị cluster dọn ngay sau khi hoàn tất nên script chờ theo phase của pod thay vì Job condition; truy cập chỉ qua `kubectl port-forward` loopback.
- **K1 đối soát cùng snapshot — DONE:** drill dùng chung một exported snapshot cho truy vấn đếm và `pg_dump --snapshot`; regression ghi đồng thời trên hai DB tạm đạt (giao dịch commit sau snapshot chỉ xuất hiện ở nguồn đang chạy, không ở bản restore) và drill chính chạy lại bằng đường mới vẫn khớp tuyệt đối. Giới hạn ERP/mất máy như trên không đổi.
- **K2 bootstrap cluster trống — DONE:** sửa thứ tự trong `kind-up.ps1` (áp ConfigMap cùng pha DB trước migration Job). Kiểm chứng trên cluster tạm riêng với kubeconfig riêng: migration cố ý lỗi (exit 17) thì chỉ Redis được deploy, API/worker/portal không rollout; chạy lại đúng thì đủ pod, migration đủ 11 bản và `/ready` 200; cluster tạm đã xóa, cluster đang dùng giữ nguyên.
- **Worker/outbox P0–P3 — DONE (code + smoke 2 process, chưa scale thật trên Compose/kind):** migration `012` thêm trigger `pg_notify('erp_outbox_pending')` khi `erp_outbox` thành `PENDING` (notify chỉ phát sau commit, rollback không mất việc vì poll fallback); worker nghe LISTEN trên kết nối autocommit riêng ngoài pool, `_wait_for_notification` drain backlog trước khi `select` và drain ngay không chờ khi batch vừa claim đầy để xử lý phần backlog còn lại; lỗi listener thì đóng, kết nối lại sau một khoảng poll, vòng dispatch không chết. `dispatch_pending_batch` có knob `concurrency` (mặc định 1 = hành vi cũ, chỉ worker truyền từ `--concurrency`/`ERP_DISPATCH_CONCURRENCY`, endpoint API vẫn tuần tự), kết quả giữ thứ tự claim, một dòng lỗi không hủy các dòng còn lại. Gỡ `container_name` cố định của `erp-worker` trong `docker-compose.yml` để `--scale` được, và patch `replicas: 2` ở overlay kind local (ngân sách pool mặc định: 1 API + 2 worker ≈ 60/100 connection). Số đo P0 offline (fake ERP chậm ~50–75ms/call, 20 dòng): tuần tự 1,25s, 3 luồng 0,43s, 5 luồng 0,25s, không gửi trùng. Smoke runtime thật: 2 tiến trình worker song song trên DB `*_test`, `--batch-size 2 --interval 30`, 5 dòng `PENDING` trong một commit → cả 5 `SENT` trong 0,61s (trước khi có drain-batch-đầy thì dòng thứ 5 kẹt tới chu kỳ poll), đúng 5 `POSTED_TO_ERP` logs. Không bật concurrency mặc định: lease 300 giây và pool HTTP 20 connection vẫn là giới hạn; ERP thật phải tôn trọng `Idempotency-Key` khi một batch vượt lease.
- **Còn lại:** T-208 (ảnh chụp điện thoại — việc tay, chờ người thực hiện) và nhóm backlog dài hạn mục 5 (D1–D6).
