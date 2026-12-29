# Lớp thu thập BCTC số liệu (`collect.py`)

`collect(ticker, out_dir, refresh=False) -> dict` ghi `out_dir/data.json`,
cache thô `out_dir/raw/`. Đây là **bộ BCTC số liệu** trong quy trình hai bộ
(báo cáo phân tích + báo cáo tài chính); bộ báo cáo phân tích/BCTC gốc PDF
nằm ở `reports.py` (README-reports.md), manifest thống nhất ghi cả hai.

Chạy tay: `python3 pipeline/collect.py MWG output/MWG [--refresh]`.
Không `--refresh` thì dùng cache `raw/`, không cào lại. Chỉ thư viện chuẩn
(openpyxl chỉ cần nếu nhập tay bằng .xlsx).

## Nguồn đã thử thật (21/12/2026 BSR, kiểm chứng lại 29/12/2026 sáu mã bán lẻ)

| Nguồn | Trạng thái | Dùng cho |
|---|---|---|
| Vietcap IQ `iq.vietcap.com.vn/api/iq-insight-service/v1/company/{mã}` (+`/financial-statement?section=`, `/shareholder`) | sống | hồ sơ, BCTC 3 báo cáo quý/năm, cổ đông |
| CafeF `apiweb.cafef.vn/api/v1/BCTC/GetReportSummary`, Ajax CompanyIntro/CungNganh | sống | BCTC tóm tắt có nhãn (đối chiếu + kỳ cũ), website, doanh nghiệp cùng ngành (DGW/PNJ không trả peers) |
| Yahoo chart API | sống | giá + adj_close + cổ tức/chia tách |
| VNDIRECT dchart | sống | VN-Index/lịch phiên, giá dự phòng |
| VNDIRECT finfo-api | đóng kết nối | không dùng |
| SSI/TCBS | 403 | không lách |
| Vietcap subsidiary/affiliate/event/officer, CafeF Events | 404 | công ty con/lịch sử/công bố: lớp nghiên cứu/trình duyệt |

Chạy thật 29/12/2026: MWG 16 năm/35 quý, FRT 9/35, MSN 18/35, DGW 12/35,
PNJ 20/35, PET 19/35 (năm KQKD-cân đối/quý đủ ba báo cáo), output ở
`sector-reports/ban-le-2027/crawl-29-12/{MÃ}/`.

BCTC Vietcap là mã trường không nhãn; ánh xạ kiểm chứng bằng đồng nhất
thức + nhãn CafeF (chi tiết docstring `collect.py`, gồm sửa nhãn nợ vay
bsa56/bsa57 sau đối chiếu BCTC gốc BSR). Quý là quý đơn. Mẫu ngân
hàng/chứng khoán/bảo hiểm chưa ánh xạ. **Số liệu API không thay BCTC gốc
PDF/thuyết minh** — manifest `reports.py` phải ghi cả hai và trạng thái
từng bộ.

## Dùng cho ngành

Chạy `collect.py` cho từng doanh nghiệp tiêu biểu của ngành, rồi nạp
`local_path: .../{MÃ}/data.json` (kind `financial_statement`) vào discovery
JSON của manifest ngành cùng research ngành. Ví dụ đã chạy:
`sector-reports/ban-le-2027/crawl-29-12/nganh-ban-le/` (6 mã bán lẻ).

## Nhập tay

Thả vào `out_dir/manual/` file `income|balance|cashflow` +
`annual|quarterly` (.csv/.xlsx), cột `period` (2024 hoặc 2025Q3) + trường
chuẩn, tỷ đồng. Kỳ trùng ghi đè nguồn tự động.
