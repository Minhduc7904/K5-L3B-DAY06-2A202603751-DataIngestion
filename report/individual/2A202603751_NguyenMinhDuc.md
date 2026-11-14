# Báo cáo cá nhân — Day 6: Data Ingestion Engineering

Nguyễn Minh Đức · 2A202603751 · L3B · Repo: https://github.com/Minhduc7904/K5-L3B-DAY06-2A202603751-DataIngestion
Lệnh setup và chạy lại: [README.md](../../README.md). Mọi số liệu dưới đây lấy từ các file trong `starter/results/` và `artifacts/`.

## Dữ liệu và pipeline

- **Chủ đề, nguồn/quyền, số trang và quy tắc tính trang:** truy xuất bằng chứng từ ba giáo trình mở OpenStax (tiếng Anh) về đạo đức và luật kinh doanh, nhiều chữ, ít hình. Giấy phép cả ba: **CC BY-NC-SA 4.0** (© Rice University; ghi "Access for free at openstax.org"), nên PDF không được commit; `data/manifest.csv` ghi nguồn, giấy phép, ngày truy cập (2026-11-14) và phiên bản PDF.

  | Mã | Sách | Chương dùng | Trang trong corpus / trang tính |
  |---|---|---|---|
  | `phil` | Introduction to Philosophy | 9, 10 | 55 / 54 |
  | `bizethics` | Business Ethics | 6, 7 | 55 / 55 |
  | `bizlaw` | Business Law I Essentials 2e | 6, 7, 9 | 27 / 25 |

  Tổng **137 trang vật lý trong corpus, 134 trang tính (≥ 30)**, 427.514 ký tự sau chuẩn hóa. Quy tắc đếm (viết trong `data/manifest.csv`): chỉ lấy các chương đã chọn theo mục lục của PDF; thân chương kết thúc ở trang đầu tiên có đề mục cuối chương (Key Terms, Summary, Assessment/Review Questions, References, Endnotes), trang đó và các trang sau bị loại; một trang chỉ được tính vào mức tối thiểu nếu có đủ ký tự nội dung sau chuẩn hóa. Số trang dùng xuyên suốt là **số trang PDF vật lý đánh từ 1** (khác số in ở chân trang, ví dụ PDF tr.82 in là tr.72).
- **Chuẩn hóa, lỗi và giới hạn:** đọc bằng PyMuPDF (sạch hơn pypdf trên các PDF này, vốn làm vỡ khoảng trắng kiểu "contr act"), giữ cỡ chữ và chữ đậm để nhận diện tiêu đề. Chuẩn hóa: bỏ đầu/chân trang lặp, nối từ bị ngắt dòng bằng gạch nối, giữ số trang để truy nguồn. Log trang lỗi/rỗng: `starter/results/ingest_issues.csv` (không có lỗi nào được ghi nhận trên 137 trang). Giới hạn: chia chunk **theo từng trang** nên một đoạn văn trải qua ranh giới trang bị tách; bảng biểu và hộp thông tin có thể vỡ thứ tự đọc; không xử lý hình ảnh.
- **Embedding, vector store, metric, lệnh chạy, chi phí:**

  | | |
  |---|---|
  | Model | `BAAI/bge-base-en-v1.5`, chạy local qua `sentence-transformers 6.3.0` (`torch 2.15.0`, CPU), 768 chiều, vector đã chuẩn hóa, độ dài tối đa 512 token |
  | Cách xử lý query/document | query thêm tiền tố `Represent this sentence for searching relevant passages: `; document embed nguyên văn (cùng một cách cho A, B, C) |
  | Vector store | PostgreSQL 16.16 + pgvector 0.8.7 trong Docker (`pgvector/pgvector:0.8.7-pg16`, `127.0.0.1:55433`, volume `pg_data` bền vững), driver `psycopg 3.3.8` |
  | Metric / tìm kiếm | cosine (`<=>`), **tìm chính xác** (quét tuần tự, không index ANN); ~700 dòng mỗi chiến lược nên đủ nhanh và không có sai số xấp xỉ |
  | Lệnh | `python -m src.run ingest`, `python -m src.run eval --split dev` / `--split test` (từ thư mục `starter/`) |
  | Chi phí | **0 USD** (không dùng API); chi phí là thời gian CPU. Nạp toàn bộ ≈ **233 s** (đo ở lần cuối; ba lần chạy cho 233–267 s): đọc+chuẩn hóa 2,6 s, chia chunk 0,02 s, embed A 103 s, embed B 113 s, ghi DB < 1 s mỗi chiến lược. Tải model lần đầu ≈ 27 s |
  | Nạp lại không trùng | chunk ID ổn định (`fixed:<doc>:p<trang>:<n>`, `para:<doc>:p<trang>:<n>`) + `INSERT … ON CONFLICT DO UPDATE` + xóa chunk cũ không còn trong lần nạp. Minh chứng: `starter/results/idempotence_check.json`: chụp bảng → nạp lại toàn bộ → chụp lại; **1400 dòng trước và sau (A 737, B 663), 0 trùng, hash SHA-256 của (chiến lược, chunk_id, content_hash) giống hệt** |
- **Metadata bắt buộc, trường lọc, nguồn giá trị, lý do:** mỗi chunk lưu `document_id`, `source`, `page`, và `chapter`, `chapter_title` (suy ra từ dải trang chương trong manifest), `section` (chỉ ở B/C; tiêu đề mục lấy từ chữ đậm cỡ ≥ 9pt trên trang), kèm `char_start/char_end` (A). **Trường lọc:** `document_id` và `chapter`, vì người dùng thường biết mình đang hỏi sách/chương nào và các sách có chủ đề trùng nhau (lao động, OSHA, WARN); `chapter` luôn đi kèm `document_id` vì số chương trùng giữa các sách. Giá trị lọc là **phạm vi do người dùng cung cấp**, không suy ra từ đáp án (không đưa gold vào query hay filter).

## Cấu hình và benchmark

- **A / B / C:**

  | | Chunk | Metadata/truy xuất |
  |---|---|---|
  | A | cố định **700 ký tự, gối 70**, theo từng trang | không lọc |
  | B | khối layout + tiêu đề, gộp mảnh vụn, đóng gói **≤ 1000 ký tự** mỗi mục, **tên mục gắn vào đầu chunk**, theo từng trang | không lọc |
  | C | **cùng chunk và cùng vector với B** (không nạp riêng) | thêm `WHERE document_id = … [AND chapter = …]` trước khi xếp hạng, chỉ với câu có `filter` |

  Cùng corpus, model, store, cosine, top-3 và benchmark. **Khác biệt duy nhất B–C là filter.** A–B là so sánh hai *chiến lược chia chunk* trọn gói (kích thước và quy tắc cắt, chia theo cấu trúc, gắn tiêu đề mục): không tách được từng yếu tố riêng lẻ, nên không kết luận yếu tố nào trong B tạo ra khác biệt. Thống kê: A 737 chunk (trung bình 637 ký tự, tối đa 700); B 663 chunk (trung bình 678, tối đa 1085 gồm tiêu đề thêm vào).
- **≥ 20 câu: dev/test, câu filter, kiểm chứng evidence:** 21 câu, **16 dev (d01–d16) / 5 test (t01–t05)**, chia trước khi chạy retrieval và không dùng chung trang gold giữa dev và test. 5 câu có filter (3 dev: d05, d06, d13; 2 test: t02, t05). Mỗi câu có đáp án mẫu, `gold_page`, `evidence_quote`, và `alt_valid` (trang khác có đủ bằng chứng; trang chỉ có một phần không được chấp nhận). Kiểm chứng evidence bằng ba lớp: (1) `starter/scripts/verify_benchmark.py` kiểm cơ học trên văn bản đã chuẩn hóa (PASS); (2) `starter/scripts/verify_quotes_raw_pdf.py` kiểm **độc lập trên văn bản thô của PDF** bằng PyMuPDF: **22/22 quote (gold + alt_valid) có trên đúng trang**; hai quote cũng lặp ở trang ngoài corpus (d07 ở `bizethics` tr.349, d13 ở `bizlaw` tr.158) nên không làm mơ hồ trong phạm vi corpus (`starter/results/benchmark_quote_check.csv`); (3) bộ câu hỏi do tôi review độc lập hai vòng **trước khi chạy retrieval** (làm rõ câu mơ hồ, thêm `alt_valid`, đưa cặp câu WARN giống nhau sang test). Người viết và người review đều là tôi.
- **Cách chấm hit (chốt trước khi chạy):** *hit chặt* = chunk thuộc trang gold hoặc `alt_valid` **và chứa trọn `evidence_quote`**; *hit mức trang* (chỉ để chẩn đoán) = đúng trang nhưng quote có thể bị cắt. Chi tiết: `benchmark/README.md`.
- **Tiêu chí chọn chiến lược chốt trước khi xem test (trình bày đúng thực tế):** quy tắc quy trình "chọn cấu hình trên dev, chạy test một lần sau khi cố định, không sửa test sau khi xem" đã được ghi trong `benchmark/README.md` **trước khi chạy bất kỳ retrieval nào**. Tiêu chí chọn cụ thể là: **Hit@1 chặt trên dev là chỉ số chính, Hit@3 chặt trên dev là chỉ số phụ**, và cấu hình được chọn phải không kém hơn cấu hình còn lại trên các câu dev. Tiêu chí cụ thể này được nêu **sau khi có kết quả dev và trước khi chạy test** (do tôi tự nêu); không có tài liệu ghi riêng từ trước khi có kết quả dev. Test chạy **đúng một lần** (`results/eval_test.json`; mã từ chối chạy lần hai), với đúng các tham số đã dùng ở dev; không tham số nào được chỉnh sau khi xem dev hay test. Lưu ý: khi thiết kế chunk, tôi có xem độ phủ evidence của các câu **dev** (không dùng test) và chỉnh quy tắc chia, trước khi có embedding.

## Kết quả

Bảng chính (hit chặt; trace top-3 của từng câu: `starter/results/eval_dev.json`, `eval_test.json`):

| Strategy | Split | Hit@1 (n/N) | Evidence Hit@3 (n/N) | Chunk count | Thời gian | Chi phí |
|---|---|---|---|---|---|---|
| A | dev | 7/16 | 11/16 | 737 | nạp 103,6 s (embed 102,9 + ghi 0,6) | 0 USD |
| B | dev | 13/16 | 15/16 | 663 | nạp 114,1 s (embed 113,3 + ghi 0,7) | 0 USD |
| C | dev | 13/16 | 15/16 | 663 (dùng lại B) | +0 s (dùng lại B) | 0 USD |
| A | test | 3/5 | 3/5 | 737 | như trên | 0 USD |
| B | test | 2/5 | 3/5 | 663 | như trên | 0 USD |
| C | test | 2/5 | 3/5 | 663 (dùng lại B) | như trên | 0 USD |

Thời gian truy xuất (cả ba cấu hình cùng một lần chạy, gồm embed câu hỏi): dev 2,07 s (16 câu × 3 cấu hình), test 1,08 s (5 câu × 3 cấu hình). Hit mức trang @3 (chẩn đoán): dev A/B/C 15/16; test A/B/C 4/5; Hit mức trang @1: dev 14/16 cho cả ba, test 3/5 cho cả ba.

Kết quả từng câu test (hạng đầu tiên có hit chặt trong top-3; `p` = đúng trang nhưng quote không trọn trong một chunk; `.` = trượt): t01: A=1, B=p, C=p · t02: A=., B=., C=. · t03: A=p, B=2, C=2 · t04: 1, 1, 1 · t05: 1, 1, 1.

Bảng năm khía cạnh (mẫu và nhãn xem bên dưới):

| Strategy | Coherence trung bình /2 (n) | Metadata đủ và đúng (n/N) | Filter tuân thủ (n/N hoặc N/A) | Grounding 0/1/2 (số câu) và trung bình /2 |
|---|---|---|---|---|
| A | **0,70** (n=10; nhãn 0:3, 1:7, 2:0) | 15/15 | 0/2 câu test (dev 0/3); A không có filter | 0/1/4, **1,8** |
| B | **1,90** (n=10; nhãn 1:1, 2:9) | 15/15 | 0/2 câu test (dev 1/3); B không có filter | 0/2/3, **1,6** |
| C | 1,90 (cùng chunk với B, không chấm lại) | 15/15 | **2/2** (dev 3/3) | 1/1/3, **1,4** |

"Filter tuân thủ" = số câu có filter mà cả top-3 nằm trong phạm vi filter. C đạt 100% **theo cách xây dựng** (lọc ở SQL), không chứng minh chất lượng của filter; A/B không lọc nên cột này chỉ cho biết top-3 của chúng lẫn bao nhiêu chunk ngoài phạm vi.

**Đường dẫn trace, nhãn thủ công và cách chọn mẫu**
- Trace: `starter/results/eval_dev.json`, `eval_test.json` (mỗi truy vấn: id chunk, điểm, văn bản, trang, metadata, lý do hit/trượt). Thống kê nạp: `starter/results/ingest_report.json`.
- Phiếu nhãn (nhãn + lý do từng dòng): `artifacts/audit_coherence.csv` (20 dòng), `audit_metadata.csv` (45 dòng), `audit_grounding.csv` (15 dòng); dựng bằng `starter/scripts/make_audit_sheets.py`.
- **Coherence:** 10 vị trí cố định theo quy tắc xác định **trước khi xem điểm**: sắp trang theo (`document_id`, `page`), lấy mỗi trang thứ 13 bắt đầu từ chỉ số 6, vị trí là ký tự giữa trang (3 sách đều có mặt: 4 bizethics, 2 bizlaw, 4 phil). Với mỗi vị trí chấm chunk của A và chunk của B bao phủ vị trí đó (C dùng chính chunk B). Thang: 0 = cắt giữa ý/thiếu chủ thể làm không hiểu; 1 = hiểu một phần, thiếu ngữ cảnh; 2 = tự hiểu và giữ trọn ý.
- **Metadata:** 5 câu test × top-3 × 3 cấu hình = 45 bản ghi; đối chiếu `document_id`, `page`, `chapter` (và `section` với B/C) với PDF gốc: văn bản chunk phải nằm trên đúng trang PDF (so khớp 5-gram từ, đúng trang ≈ 1,0, trang lân cận ≈ 0), chương theo dải trang trong manifest, tiêu đề mục đọc từ trang thật. Ba chunk B/C mang `section` từ trang trước (mục kéo dài sang trang sau) được xác nhận là đúng.
- **Grounding:** 5 câu test × 3 cấu hình, chấm top-3: 0 = không có bằng chứng; 1 = có nhưng thiếu điều kiện/ngữ cảnh cần thiết; 2 = đủ để trả lời và truy nguồn. Đây chỉ đánh giá **bằng chứng truy xuất**, không phải độ chính xác câu trả lời của LLM.
- **Ai chấm và nguy cơ thiên lệch (nói thẳng):** **nhãn do chính tôi chấm.** Tôi chỉ đọc phiếu CSV (và PDF để kiểm metadata), **không** xem điểm Hit hay file kết quả máy khi chấm, nên nhãn độc lập với điểm tự động; tuy nhiên tôi biết chiến lược của từng dòng (A hay B) và chưa có người chấm thứ hai. Các dòng tôi đánh dấu mơ hồ: t01 B/C (cho 1, có thể coi là 0 vì top2 nói ngược chiều), t05 A/B (cho 2 dù top2 của `bizlaw` ghi 1988 mâu thuẫn với 1989), và các chunk A ở P04–P09 nằm giữa 0 và 1.

## Phân tích và kết luận

- **A–B (đổi cách chia chunk):** *Coherence* rõ ràng nghiêng về B (1,90 so với 0,70): hầu hết chunk A trong mẫu bắt đầu giữa từ hoặc giữa câu và cụt ở cuối (ví dụ vị trí P01: `bizethics` tr.161, A bắt đầu "th their direct reports…" và cụt ở "implementa…"; không chunk A nào được chấm 2), còn 9/10 chunk B được chấm 2 (có tiêu đề mục và kết thúc trọn câu). *Truy xuất trên dev* cũng nghiêng về B ở Hit@1 (13/16 so với 7/16) trong khi hit mức trang bằng nhau (14/16): khoảng cách đến từ chunk A **cắt đứt trích dẫn** (d03, d05, d09, d16: đúng trang nhưng quote nằm ở hai chunk), không phải từ việc tìm sai trang. **Trên test, B không hơn A**: Hit@1 2/5 so với 3/5, Hit@3 bằng nhau (3/5), và grounding A (1,8) cao hơn B (1,6). Nguyên nhân là t01: chunk A tình cờ giữ trọn quote ở hạng 1 còn B tách quote thành hai chunk. Chênh lệch này là **một câu** trên 5, nên không đủ để kết luận; nhưng cũng cho thấy lợi thế của B trên dev **chưa được test xác nhận**. Đánh đổi: B cho chunk dễ đọc và ít chunk hơn (663 so với 737) với thời gian nạp tương đương, nhưng cần mã đọc layout/chữ đậm phụ thuộc cấu trúc PDF, còn A tổng quát và đơn giản hơn.
- **B–C (thêm filter):** **không đổi hit nào** trên dev lẫn test (cùng Hit@1/Hit@3). Filter có đổi thành phần top-3 ở d05, d06, t02, t05 (loại chunk ngoài phạm vi, tuân thủ 2/2 câu test so với 0/2 ở B), nhưng không cứu thêm câu nào. Hơn nữa filter **làm giảm grounding ở t02** (B=1 → C=0): bộ lọc `bizlaw` loại chunk `bizethics` tr.157 là chunk duy nhất trong top-3 của B nhắc "sixty days", còn đoạn đúng của `bizlaw` vẫn không lên top-3. Cả 5 filter đều là phạm vi "lý tưởng" do người dùng cung cấp, nên kết quả của C là cận trên; nếu người dùng chọn sai phạm vi thì đáp án bị loại hẳn.
- **Hai ví dụ sai (ID câu và nguồn):**
  1. **t02** ("How much advance notice must employers give before closing a plant…", filter `bizlaw`): trượt ở cả A, B, C. Đoạn đáp án (WARN, >100 nhân viên, 60 ngày; `bizlaw` tr.102, chunk `para:bizlaw:p0102:00`) **có trong DB và chứa trọn quote**, nhưng nằm trong chunk "Timeline of Developments in Labor Law" gồm nhiều mốc luật khác nhau nên vector bị loãng: xếp **hạng 4 ở B và hạng 6 ở A** trong phạm vi `bizlaw`. Lỗi nằm ở chỗ chunk gom nhiều ý, không phải ở database hay filter.
  2. **d12** (dev; "Which workers fall outside the federal workplace safety law's protection?"): trượt ở cả ba. Câu hỏi không nhắc tên OSHA nên kéo về các chunk OSHA của `bizethics` (tr.157, 159, 211); đoạn đáp án ở `bizlaw` tr.98 không vào top-3.
  Bổ sung: **t01** (`bizlaw` tr.74) ở B chỉ đúng trang vì quote bị tách thành hai chunk, và top2 là quy tắc contributory negligence nói ngược chiều.
- **Chiến lược chọn, đánh đổi, điều kiện áp dụng:** theo tiêu chí đã nêu, chọn **B làm cấu hình mặc định** (dev: Hit@1 13/16 so với 7/16 ở A; coherence 1,90 so với 0,70), kèm **C khi phạm vi sách/chương đã được người dùng xác định**; kết luận này dựa chủ yếu vào dev và coherence, **không được test xác nhận** (test: B không hơn A, C không hơn B). Dùng filter khi phạm vi rõ ràng và đáng tin vì nó loại nhiễu từ sách khác (ví dụ OSHA/WARN xuất hiện ở hai sách, kể cả khi hai sách ghi mâu thuẫn: WARN 1988 ở `bizlaw` và 1989 ở `bizethics`); không dùng khi người dùng có thể chọn sai phạm vi. Hệ thống hiện chỉ trả top-3 theo độ giống, không khử trùng các đoạn na ná và không phát hiện mâu thuẫn giữa các nguồn.
- **Hạn chế của dữ liệu, nhãn, test nhỏ, đo thời gian/chi phí:** (1) test chỉ 5 câu (mỗi câu 20 điểm phần trăm), dev 16 câu; mọi so sánh chỉ mang tính minh họa trong corpus này, không suy rộng. (2) Nhãn do tôi chấm (xem trên), chưa có người chấm thứ hai đối chiếu; kiểm tra metadata 45/45 đúng **không mạnh** vì metadata sinh tự động từ chính các trang PDF, nên ít khả năng sai. (3) Benchmark do tôi viết và tôi review; các câu lao động (OSHA, WARN, quấy rối) trùng chủ đề giữa dev và test dù khác trang. (4) Quote dài làm A bị phạt (d16 dài 469 ký tự), nên chênh lệch A–B ở hit chặt phần nào phản ánh độ dài quote chứ không chỉ chất lượng truy xuất. (5) Chia chunk theo trang nên không bắt được bằng chứng vắt qua trang; model embedding chỉ tiếng Anh (phù hợp corpus này). (6) Thời gian đo một máy, chạy CPU, ít lần; chi phí API bằng 0 nhưng thời gian CPU không bằng 0.
- **Nếu làm lại hoặc mở rộng:** chia nhỏ các chunk dạng danh sách/timeline theo từng mốc (như t02), cho phép chunk vắt qua ranh giới trang; truy xuất hai tầng (đoạn nhỏ để khớp, đoạn cha để đọc); thêm BM25 kết hợp dense và MMR/khử trùng để tránh hai đoạn na ná chiếm top-3; tự nhận diện phạm vi sách/chương từ câu hỏi thay vì giả định do người dùng cung cấp; mở rộng test (≥ 30 câu) và có người chấm nhãn thứ hai độc lập.

## Việc tôi thực hiện (theo `RULES.md`)

Bảng dưới liệt kê các phần mà đề yêu cầu tự làm hoặc làm thủ công; tất cả do tôi thực hiện, kèm vị trí trong repo.

| Yêu cầu của lab | Ai thực hiện | Vị trí trong repo |
|---|---|---|
| Chọn nguồn dữ liệu, kiểm tra giấy phép, dựng manifest (`GUIDE.md` mục Dữ liệu) | **Tôi** chọn bộ sách OpenStax, tải 3 PDF, đọc giấy phép ghi trong PDF, đếm trang và sinh manifest | [build_manifest.py](../../starter/scripts/build_manifest.py#L104) (`main`), [read_license](../../starter/scripts/build_manifest.py#L93), [manifest.csv](../../data/manifest.csv) |
| Tự xây ≥ 20 câu hỏi, gold, evidence, chia dev/test, chọn câu filter (`BENCHMARK.md`) | **Tôi** soạn toàn bộ 21 câu, trang gold, `evidence_quote`, `alt_valid`, filter và chia dev/test; tôi review hai vòng trước khi chạy retrieval | [questions.json](../../benchmark/questions.json), [benchmark/README.md](../../benchmark/README.md) |
| Tự xác minh evidence nằm đúng trang nguồn (`GUIDE.md`, `RULES.md`) | **Tôi** | [verify_benchmark.py](../../starter/scripts/verify_benchmark.py#L68), [verify_quotes_raw_pdf.py](../../starter/scripts/verify_quotes_raw_pdf.py#L34), [benchmark_quote_check.csv](../../starter/results/benchmark_quote_check.csv) |
| Tự hiện thực pipeline: đọc và chuẩn hóa | **Tôi** viết mã | [load_corpus](../../starter/src/ingestion.py#L103), [normalize_text](../../starter/src/ingestion.py#L146), [normalize_pages](../../starter/src/ingestion.py#L174) |
| Hiện thực hai chiến lược chia chunk | **Tôi** thiết kế và viết (A: cố định 700/70; B: layout + tiêu đề, ≤ 1000) | [fixed_size](../../starter/src/chunking.py#L43), [_paragraph_chunks](../../starter/src/chunking.py#L118), [chunk_corpus](../../starter/src/chunking.py#L186) |
| Chọn embedding model thật và hiện thực | **Tôi** chọn model (ban đầu Gemini Embedding 2, sau đó chuyển sang `BAAI/bge-base-en-v1.5` chạy local) và viết bộ chuyển đổi | [LocalEmbedder](../../starter/src/embeddings.py#L42) |
| Vector store, upsert không trùng, filter metadata | **Tôi** chọn PostgreSQL + pgvector và viết mã lưu và tìm | [upsert](../../starter/src/store.py#L89), [search](../../starter/src/store.py#L130), [create_schema](../../starter/src/store.py#L60) |
| Chấm truy xuất, trace, Hit@1/Hit@3, chạy ba cấu hình | **Tôi** viết mã và chạy | [evaluate_query](../../starter/src/evaluation.py#L39), [summarize](../../starter/src/evaluation.py#L75), [ingest](../../starter/src/run.py#L38), [run_eval](../../starter/src/run.py#L87) |
| Minh chứng nạp lại không trùng | **Tôi** | [check_idempotence.py](../../starter/scripts/check_idempotence.py#L33), [idempotence_check.json](../../starter/results/idempotence_check.json) |
| **Chấm thủ công coherence** (chọn 10 vị trí, chấm 0–2, ghi lý do) | **Tôi**: viết quy tắc chọn 10 vị trí, chấm nhãn và ghi lý do | [coherence()](../../starter/scripts/make_audit_sheets.py#L66), [audit_coherence.csv](../../artifacts/audit_coherence.csv) |
| **Kiểm tra thủ công metadata** (5 câu test × top-3 so với nguồn) | **Tôi**: đối chiếu với PDF bằng script rồi quyết định nhãn | [from_test_traces()](../../starter/scripts/make_audit_sheets.py#L83), [audit_metadata.csv](../../artifacts/audit_metadata.csv) |
| **Chấm thủ công grounding** (5 câu test, 0–2) | **Tôi** | [audit_grounding.csv](../../artifacts/audit_grounding.csv) |
| Ghi tiêu chí chọn cấu hình, phân tích tác động chiến lược dữ liệu, kết luận | **Tôi** viết; tiêu chí được nêu sau khi có kết quả dev và trước khi chạy test (xem mục Cấu hình và benchmark) | báo cáo này |
| Báo cáo cá nhân, README, STUDENT.md | **Tôi** viết, điền từ số liệu do mã sinh ra | [README.md](../../README.md), [STUDENT.md](../../STUDENT.md), báo cáo này |
| Giao diện chat chỉ chỗ trong PDF (không bắt buộc) | **Tôi** | [server.py](../../starter/demo/server.py#L76) (`chat`), [highlight_rects](../../starter/demo/server.py#L103), [app.js](../../starter/demo/static/app.js) |

Cách kiểm tra đã dùng: kiểm cơ học benchmark ([verify_benchmark.py](../../starter/scripts/verify_benchmark.py)) và độc lập trên PDF thô ([verify_quotes_raw_pdf.py](../../starter/scripts/verify_quotes_raw_pdf.py)); chạy nạp lại để kiểm chứng không trùng; đối chiếu trực tiếp các chunk, trace và trang PDF cho các ca trượt (t02, d12, t01); không có số liệu nào được nhập tay: mọi số lấy từ file kết quả do mã sinh ra. Embedding là model thật chạy local; không dùng vector ngẫu nhiên hay giả lập ở bước nào. Repo không chứa secret (`.env` bị ignore) và không chứa PDF gốc (giấy phép CC BY-NC-SA 4.0; hướng dẫn tải ở [README.md](../../README.md)).
