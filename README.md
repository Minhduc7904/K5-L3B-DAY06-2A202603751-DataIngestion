# Day 06 · Data Ingestion Engineering — bài cá nhân

Pipeline nạp tài liệu → chia chunk → embedding → pgvector → truy xuất top-3, so sánh **ba cấu hình** trên benchmark tự viết.
Đề bài gốc: [GUIDE.md](GUIDE.md), [BENCHMARK.md](BENCHMARK.md), [RUBRIC.md](RUBRIC.md), [RULES.md](RULES.md). Thông tin học viên: [STUDENT.md](STUDENT.md).
Báo cáo: [report/individual/2A202603751_NguyenMinhDuc.md](report/individual/2A202603751_NguyenMinhDuc.md).
| | |
|---|---|
| Corpus | 3 giáo trình OpenStax (tiếng Anh), 137 trang vật lý trong corpus, 134 trang tính |
| Embedding | `BAAI/bge-base-en-v1.5` chạy local (Sentence Transformers), 768 chiều, cosine |
| Vector store | PostgreSQL 16 + pgvector 0.8.7 (Docker), tìm chính xác (không index xấp xỉ) |
| Benchmark | 21 câu: 16 dev (d01–d16) + 5 test (t01–t05), 5 câu có metadata filter |
| Cấu hình | **A** chunk cố định 700/70 · **B** chunk theo tiêu đề/đoạn ≤ 1000 · **C** = B + filter metadata |

## Cấu trúc thư mục

```text
STUDENT.md                      thông tin học viên
README.md                       file này
data/manifest.csv               nguồn, giấy phép, trang, quy tắc đếm trang (3 sách)
data/manifest_pages.csv         từng trang: chương, trạng thái, số ký tự
data/*.pdf                      3 PDF gốc — KHÔNG commit (xem mục "Dữ liệu")
benchmark/questions.json        21 câu + gold page + evidence_quote + filter + alt_valid
benchmark/README.md             quy tắc dev/test, chính sách chấm hit, nguy cơ rò rỉ
artifacts/experiment_log.csv    cấu hình, giả thuyết và kết quả A/B/C
artifacts/audit_*.csv           ba phiếu chấm: coherence, metadata, grounding (nhãn + lý do)
starter/src/                    code pipeline (ingestion, chunking, embeddings, store, evaluation, run)
starter/scripts/                build_manifest, verify_benchmark, verify_quotes_raw_pdf, make_audit_sheets, check_idempotence
starter/demo/                   giao diện chat chỉ đúng chỗ trong PDF (tùy chọn)
starter/results/                eval_dev.json, eval_test.json (trace top-3), ingest_report.json, idempotence_check.json, ...
report/individual/              báo cáo cá nhân
```

## Setup (Windows PowerShell; macOS/Linux tương tự)

Cần: Docker Desktop, Python 3.11–3.14 (đã chạy với **3.12.6**), kết nối mạng lần đầu (tải model ~440 MB từ Hugging Face).

```powershell
python -m venv .venv ; .\.venv\Scripts\Activate.ps1      # hoặc dùng venv sẵn có
cd starter
python -m pip install -r requirements.txt                 # cài bản torch CPU kèm sentence-transformers
Copy-Item .env.example .env                               # không commit .env
docker compose -p day6_student_starter up -d --wait       # PostgreSQL + pgvector tại 127.0.0.1:55433
python scripts/check_setup.py                             # kỳ vọng: "Setup OK"
```

Phiên bản đã dùng: `psycopg 3.3.8`, `sentence-transformers 6.3.0`, `torch 2.15.0` (CPU), `pymupdf 2.1`, `fastapi 0.162.2`, `uvicorn 0.54.0`, PostgreSQL 16.16, pgvector 0.8.7.

## Dữ liệu (PDF không nằm trong repo)

Ba sách OpenStax, giấy phép **CC BY-NC-SA 4.0** (© Rice University; "Access for free at openstax.org"). Vì giấy phép và dung lượng (~112 MB), repo **không chứa PDF**. Tải bản PDF miễn phí ở trang từng sách (mục *Download a PDF*) và đặt vào `data/` đúng tên file trong `data/manifest.csv`:

| `source_id` | Sách | Trang sách | Tên file |
|---|---|---|---|
| `phil` | Introduction to Philosophy | https://openstax.org/books/introduction-philosophy | `Introduction_to_Philosophy-WEB.pdf` |
| `bizethics` | Business Ethics | https://openstax.org/books/business-ethics | `business-ethics_-_WEB.pdf` |
| `bizlaw` | Business Law I Essentials 2e | https://openstax.org/books/business-law-i-essentials-2e | `Business_Law_I_Essentials_2e_-_WEB.pdf` |

Số trang trong benchmark và metadata là **số trang PDF vật lý, đánh từ 1** (khác số in ở chân trang sách; ví dụ PDF tr.82 in là tr.72). Bản PDF đã dùng có ngày tạo ghi trong cột `snapshot_version` của manifest; nếu tải bản mới hơn, trang có thể lệch, hãy chạy lại `python scripts/build_manifest.py` và `python scripts/verify_quotes_raw_pdf.py` để kiểm tra.

## Chạy lại (từ thư mục `starter/`)

```powershell
python scripts/build_manifest.py          # (tùy chọn) dựng lại manifest từ PDF
python scripts/verify_benchmark.py        # kiểm tra cơ học benchmark (PASS: 21 câu, dev=16, test=5)
python scripts/verify_quotes_raw_pdf.py   # kiểm tra độc lập evidence_quote trên văn bản thô của PDF
python -m src.run ingest                  # đọc → chuẩn hóa → chia A,B → embedding → lưu (≈4 phút trên CPU)
python -m src.run eval --split dev        # top-3 cho A,B,C trên 16 câu dev  -> results/eval_dev.json
python -m src.run eval --split test       # CHỈ MỘT LẦN sau khi chốt cấu hình -> results/eval_test.json
python scripts/check_idempotence.py       # minh chứng nạp lại không nhân đôi -> results/idempotence_check.json
python scripts/make_audit_sheets.py       # dựng lại ba phiếu chấm TRỐNG (không ghi đè phiếu đã có nhãn, trừ khi thêm --force)
python demo/server.py                     # giao diện chat: http://127.0.0.1:8765
```

Mã không dùng seed ngẫu nhiên: chunk theo quy tắc tất định, embedding và tìm kiếm tất định (CPU, tìm chính xác). Lệnh `eval --split test` từ chối chạy lần hai trừ khi có `--rerun-test`.

## Ba cấu hình

| | Chunk | Metadata lưu | Khi truy xuất |
|---|---|---|---|
| A | Cố định 700 ký tự, gối 70, theo từng trang | `document_id, source, page, chapter, chunk offsets` | không lọc |
| B | Theo khối layout + tiêu đề (chữ đậm), gộp mảnh, đóng gói ≤ 1000 ký tự/mục, gắn tên mục vào đầu chunk | A + `section` | không lọc |
| C | **Cùng chunk và vector với B** | như B | thêm `WHERE document_id = … [AND chapter = …]` **trước khi xếp hạng**, chỉ với câu có `filter` |

Cả ba dùng cùng corpus, model, store, cosine, top-3 và benchmark. Khác biệt duy nhất A→B là cách chia chunk; B→C là filter.

## Kết quả (strict Hit; chi tiết và phân tích trong báo cáo)

| | Dev (n=16) Hit@1 / Hit@3 | Test (n=5) Hit@1 / Hit@3 |
|---|---|---|
| A | 7/16 · 11/16 | 3/5 · 3/5 |
| B | 13/16 · 15/16 | 2/5 · 3/5 |
| C | 13/16 · 15/16 | 2/5 · 3/5 |

Test chỉ có 5 câu nên chỉ mang tính minh họa. Quy tắc tính hit: chunk thuộc trang gold (hoặc `alt_valid`) và chứa trọn `evidence_quote`.

## Bảo mật và giấy phép

- Không có API key trong repo; `.env` bị ignore. Model embedding chạy local, không cần key. Mật khẩu Docker `day6_local_only` chỉ dùng cho database local.
- `starter/results/*.json` có chứa các đoạn trích ngắn từ sách (CC BY-NC-SA 4.0, "Access for free at openstax.org") làm trace. Không commit PDF hay `pages_*.jsonl`.
