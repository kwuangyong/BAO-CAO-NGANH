# Lớp nguồn báo cáo (`reports.py`) — doanh nghiệp + ngành

Mục đích: lấy **cả hai bộ** cho phân tích doanh nghiệp và phân tích ngành,
ở mức trung thực về độ phủ:

- **Doanh nghiệp:** báo cáo phân tích CTCK toàn văn + BCTC gốc PDF/BCTN +
  BCTC số liệu Vietcap IQ/CafeF đối chiếu (`collect.py`, xem README-collect.md).
- **Ngành:** research ngành + BCTC các doanh nghiệp tiêu biểu của ngành
  (mỗi mã một `data.json` từ `collect.py`, nạp vào manifest ngành).

Trạng thái dưới đây kiểm chứng thật 29/12/2026 với MWG (bổ sung lần chạy
BSR 21/12/2026), không phải suy đoán.

## Nguồn nào mở, nguồn nào hay khóa (29/12/2026)

| Nguồn | Lấy tự động được | Không lấy được / cần agent-trình duyệt |
|---|---|---|
| Vietstock | PDF phân tích công khai theo ID: `GET /downloadedoc/{id}`, không đăng nhập. HEAD 404 nên luôn GET. Đã tải thật 4 PDF MWG, text trích được. | Tìm kiếm theo mã/ngành: endpoint `POST /View/ChannelEDocumentPage` trả **rỗng** (`ok=false, status=empty`) dù giao diện có 257 báo cáo MWG. Agent/trình duyệt phát hiện ID từ href `/bao-cao-phan-tich/{id}/...` rồi nạp JSON/CLI. Link BCTC gốc `/downloadfile/...` thử bằng script trả 404. |
| CafeF | Metadata trang report: tiêu đề, CTCK, ngày, tóm tắt công khai; PDF mediacdn tải được **nếu** có URL thật (bản MWG 3Q26 trùng KIS 23228, nhận ra bằng sha256). | HTML trang report **không chứa** URL PDF mediacdn (nút tải sinh qua giao diện) — script trích được thì tải, không thì ghi tóm tắt công khai/chưa lấy được, không đoán URL. Link "xem tất cả" `/du-lieu/bao-cao-phan-tich/{mã}.chn` 404. Link BCTC gốc mediacdn thử tải trả 404. |
| Vietcap | BCTC số liệu qua Vietcap IQ API (`collect.py`). Bài phân tích công khai trên trình duyệt (trading.vietcap.com.vn/iq). | PDF proxy `vietcap.com.vn/api/cms/proxy/downloadReport?...` tải bằng script trả 63.581 byte HTML vỏ ứng dụng, không phải PDF. Script ghi "cần trình duyệt/phiên đăng nhập hợp lệ", không lách. Một số cột coverage khóa đăng nhập. |
| VCBS | Báo cáo VCBS xuất hiện trên Vietstock. | VCBS khác Vietcap, không gộp tên. |
| Website doanh nghiệp | Trang công bố Liferay liệt kê tài liệu UUID, PDF tải thẳng (BSR ~200 tài liệu). | Cấu trúc không tổng quát; URL danh sách là đầu vào. BCTC thường là bản quét. |

Ràng buộc: giãn request ≥1,5 giây/host, tôn trọng 401/403/429 (dừng
nguồn/host đó trong lần chạy, ghi `locked`), không vòng qua đăng
nhập/paywall, không đổi User-Agent để qua mặt. SSI/TCBS từng 403 ở lớp
thu thập, không lách.

## Quy trình chuẩn

1. **Phát hiện (agent/trình duyệt):** tìm ID/URL thật trên giao diện
   Vietstock/CafeF/Vietcap/trang tài liệu doanh nghiệp. Không đoán URL.
2. **Nạp discovery JSON:** mỗi dòng một báo cáo — `source`, `kind`
   (`company_analysis|sector_analysis|financial_statement|annual_report|other`),
   `ticker` hoặc `sector`, `broker`, `date` (**ngày gốc**, không phải ngày
   đăng lại), `title`, `url`, `id` (Vietstock), `pdf_url` (nếu thấy),
   `local_path` (BCTC số liệu `data.json` từ collect.py).
3. **Chạy bundle:** script tải PDF, trích `.txt`, tính sha256, khử trùng
   nội dung, ghi `manifest.json` thống nhất.
4. **Đọc đối chiếu (agent):** BCTC quét render `pdftoppm` đọc hình, đối
   chiếu thuyết minh với `data.json`, tóm tắt luận điểm CTCK bằng lời của
   mình; không chép nguyên văn, chỉ trích số kèm nguồn/ngày.

Manifest mỗi entry: nguồn, loại, mã/ngành, CTCK, ngày gốc, tiêu đề, URL,
đường dẫn file + text, số trang, `text_chars`, `scanned`, `sha256`,
`duplicate_of`, mức truy cập (`full_text` toàn văn / `public_summary` tóm
tắt công khai / `seen_not_retrieved` thấy nhưng chưa lấy được / `locked`
khóa) và ghi chú đường thay thế. Summary đếm theo mức truy cập và theo
loại (`by_kind`, `by_kind_full_text`) để thấy rõ đủ hai bộ chưa.

## Cách chạy

```bash
# Doanh nghiệp: BCTC số liệu trước, rồi bộ báo cáo
python3 pipeline/collect.py MWG output/MWG
python3 pipeline/reports.py bundle --ticker MWG \
  --input output/MWG/discovery-input.json --out output/MWG
# hoặc nạp nhanh qua CLI
python3 pipeline/reports.py bundle --ticker MWG \
  --vietstock 23328 23228 --cafef "https://cafef.vn/du-lieu/report/...chn" \
  --out output/MWG

# Ngành: tạo khung discovery, nạp research ngành + BCTC mã tiêu biểu
python3 pipeline/reports.py template --sector "bán lẻ" \
  --out output/nganh-ban-le/discovery-input.json
python3 pipeline/reports.py bundle --sector "bán lẻ" \
  --input output/nganh-ban-le/discovery-input.json --out output/nganh-ban-le

# Lệnh lẻ cũ vẫn chạy
python3 pipeline/reports.py vietstock 23328 --out output/MWG/source-pdfs
python3 pipeline/reports.py cafef "https://cafef.vn/du-lieu/report/...chn"
python3 pipeline/reports.py pdf "<url>" --out output/MWG/source-pdfs --name BCTC-Q3.pdf
python3 pipeline/reports.py info output/MWG/source-pdfs/*.pdf
python3 pipeline/reports.py search-vietstock MWG  # endpoint rỗng: ok=false/status=empty
```

Nạp thêm báo cáo ngành/doanh nghiệp chỉ cần thêm dòng vào discovery JSON
rồi chạy lại bundle; PDF đã có được tái dùng (`cached=true`), không cào lại.

## Chạy thử MWG + ngành bán lẻ 29/12/2026

`sector-reports/ban-le-2027/crawl-29-12/MWG/manifest.json`: 9 mục —
phân tích doanh nghiệp 6 (4 toàn văn duy nhất Vietstock VikkiBankS/KIS/
BVS/ABS + 1 CafeF trùng sha256 bản KIS + 1 Vietcap chưa lấy được vì proxy
trả HTML), BCTC 3 (số liệu Vietcap/CafeF toàn văn; PDF gốc Q3/2026 qua
Vietstock và CafeF đều 404 bằng script, ghi rõ đường thay thế: trình duyệt
mở trang tài liệu phát hiện URL thật rồi nạp lại JSON).
`crawl-29-12/nganh-ban-le/manifest.json`: BCTC số liệu 6 mã tiêu biểu
MWG/FRT/MSN/DGW/PNJ/PET đã nạp; research ngành chờ ID/URL từ trình duyệt
nạp vào `discovery-input.json` cùng thư mục, không sửa code.

## Bẫy đã gặp

- **Trùng bản giữa nguồn:** cùng một báo cáo KIS xuất hiện ở Vietstock và
  CafeF; khử trùng bằng sha256, không đếm hai lần thành hai bằng chứng.
- **Ngày gốc khác ngày đăng lại:** xếp độ mới giá mục tiêu theo ngày gốc
  (Vietcap BSR gốc 28/09, CafeF ghi 15/10).
- **ID Vietstock không đơn điệu theo ngày** (23516 ngày 17/11, 23328 ngày
  02/12): sắp xếp theo ngày gốc trong manifest, không theo ID.
- **BCTC số liệu không thay BCTC gốc:** nhãn nợ vay API từng sai (BSR:
  nợ vay thật 13.525 tỷ, API hiện 4 tỷ); thuyết minh chỉ có ở PDF gốc.
- **Chia cổ phiếu / kỳ không trọn năm / trình bày lại đầu năm:** xem
  ghi chú BSR trong lịch sử pipeline; EPS giữa CTCK lệch cơ sở bình quân.
- **PDF quét:** `scanned=true` khi <300 ký tự/trang; cần đọc hình/OCR.
