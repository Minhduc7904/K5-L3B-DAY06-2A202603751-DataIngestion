# Benchmark

Bộ câu hỏi đánh giá truy xuất cho corpus OpenStax (`phil` ch.9-10, `bizethics` ch.6-7, `bizlaw` ch.6/7/9; xem `../data/manifest.csv`).

- File: [questions.json](questions.json) - 21 câu: **16 dev (d01-d16) / 5 test (t01-t05)**; 5 câu có filter (3 dev: d05, d06, d13; 2 test: t02, t05).
- Kiểm tra cơ học: `python starter/scripts/verify_benchmark.py` (evidence nằm đúng trang gold, evidence của `alt_valid`, đếm split/filter, trang trùng, rò rỉ từ vựng). `--show <source_id> <page>` in text chuẩn hóa của một trang.

## Trường dữ liệu

`id, split, type, question, expected_answer, gold_source_id, gold_page, gold_chapter, evidence_quote, filter, alt_valid, notes`

- `gold_page` = số trang PDF vật lý (1-based). `type` ∈ direct / paraphrase / conditional.
- `filter` = `null`, hoặc `{"document_id": ...}` / `{"document_id": ..., "chapter": ...}`. Đây là **input giả định do người dùng cung cấp trước** (người dùng đang làm việc trong một giáo trình/chương), không suy ra từ gold. Số chương trùng giữa các sách nên filter chương luôn đi kèm `document_id`.
- `alt_valid` = các trang khác chứa bằng chứng **đủ** để trả lời; được chấp nhận là hit. Trang chỉ chứa một phần (ghi trong `notes`, ví dụ phil p329 cho d01, bizethics p194 cho d08) **không** được chấp nhận.
- Cấu hình C chạy **không filter** với câu có `filter = null`.

## Quy tắc chia dev/test (chốt trước khi chạy retrieval)

1. Không dùng chung trang gold giữa dev và test.
2. Test phủ cả 3 sách, có 2 câu filter (t02, t05), 2 câu paraphrase ngữ nghĩa (t01, t03), 1 câu điều kiện (t04) và có evidence dài (t01 311, t04 290, t05 284 ký tự).
3. Cặp "gương" WARN (t02 và t05; cùng chủ đề, khác sách) đều nằm trong **test** để phân tích lỗi trên dev không làm lộ đáp án test.
4. Chọn cấu hình trên dev; chạy test một lần sau khi cố định cấu hình. Không sửa test sau khi xem kết quả.
5. Bộ test chỉ có 5 câu nên mỗi câu = 20 điểm phần trăm; chỉ dùng để minh họa, không tuyên bố chiến lược tốt nhất tổng quát.

Lịch sử: bản đầu được review độc lập hai vòng bởi tôi (vòng 1: làm rõ câu mơ hồ, thêm `alt_valid`, thêm câu filter phân biệt được; vòng 2: tách cặp WARN sang test, mở rộng `alt_valid` của d05, sửa nhãn). Mọi sửa đổi đều thực hiện **trước khi chạy bất kỳ retrieval nào**, nên test chưa từng được dùng để tinh chỉnh. Người viết và người review đều là tôi.

## Chính sách chấm hit (nêu trước khi chạy)

- **Hit chặt (số liệu chính):** chunk thuộc trang gold hoặc `alt_valid` và chứa trọn `evidence_quote`.
- **Hit tương đương (số liệu phụ):** người chấm xác nhận chunk có đủ bằng chứng dù cắt khác quote (kể cả bằng chứng nằm vào nhiều chunk); báo riêng, không thay số liệu chính.
- 12/21 quote dài >= 200 ký tự, 5 quote >= 300 (d10 366, d13 316, d14 315, d16 469, t01 311). Với chunk cố định nhỏ (ví dụ 500 ký tự, overlap 50), xác suất một chunk chứa trọn quote 469 ký tự rất thấp, nên điểm cấu hình A phản ánh cả độ dài quote chứ không chỉ chất lượng truy xuất. Phải nêu điều này khi so sánh A-B.

## Nguy cơ rò rỉ / giới hạn (ghi vào báo cáo)

- **Filter có thể không tạo khác biệt B-C.** Cả 5 filter đều bằng chính sách gốc (d06 thêm chương), nên tuân thủ filter của C là 100% theo cách xây dựng (cận trên "oracle scope", không chứng minh được gì về chất lượng filter). Thử nghiệm sơ bộ bằng BM25 (không phải embedding thật) cho thấy gold đã đứng đầu ở d05, d06, d13 khi không filter; chỉ t02 (và có thể t05) có decoy ngoài phạm vi chen trước. **Việc cần làm trước khi chốt:** chạy dry-run B có/không filter trên d05, d06, d13 (dev) bằng embedding thật; nếu không có khác biệt, ghi trung thực "filter không cải thiện trên các câu này" thay vì suy diễn.
- t05 (cấu hình A/B, không filter): câu hỏi mơ hồ giữa 1988 (bizlaw p102) và 1989 (bizethics p157); miss của A/B ở đó là mơ hồ phạm vi, không phải lỗi truy xuất.
- Chủ đề lao động (OSHA, WARN, quấy rối, whistleblowing/pay secrecy) xuất hiện ở nhiều câu; các câu dev và test khác nhau về trang/sự kiện nhưng không hoàn toàn độc lập về chủ đề.
- Hai sách mâu thuẫn ở vài chi tiết (WARN 1988 vs 1989; OSHA 1970 vs "created in 1971" ở `phil` p340). Đáp án luôn định nghĩa theo sách trong phạm vi filter / trang gold.
- Ranh giới trang/chunk: d08 (câu "therefore" nối từ trang trước, ~129 ký tự sau đầu trang), d10 và d11 nằm sát đầu trang; t02 cách đầu trang ~16% và sau đó là một mảnh bảng bị vỡ, sẽ làm nhiễu chunk theo đoạn. Chưa có câu nào có evidence ở cuối trang.
- Độ khó từ vựng: d01, d02, d14, t04 có coverage thấp (<= 0.25); d04, d11, d16 khá cao (>= 0.55). Trung bình dev và test xấp xỉ nhau (~0.36). Kiểm tra bằng BM25 cho thấy gold thường đã nằm top-2 ở mức trang, nên Hit@3 có thể gần trần; khác biệt A-B chủ yếu đến từ ranh giới chunk và quy tắc hit chặt.
- Evidence của t01 nằm cùng trang với quy tắc contributory negligence (ngược nghĩa): decoy cùng trang có chủ ý.
