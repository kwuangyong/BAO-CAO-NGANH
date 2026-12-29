# Môi trường cào báo cáo phân tích và báo cáo tài chính

Cập nhật kiểm chứng thật ngày 29/12/2026. Dùng chung cho phân tích doanh nghiệp
theo mã và phân tích ngành theo từ khóa ngành, trên CafeF, Vietcap và Vietstock.
Mỗi bộ đầu ra gồm đủ hai lớp: báo cáo phân tích của công ty chứng khoán và
báo cáo tài chính (số liệu chuẩn hóa đối chiếu chéo, BCTC gốc PDF và báo cáo
thường niên khi lấy được công khai).

- `collect.py` + `README-collect.md`: lớp số liệu. Vietcap IQ lấy hồ sơ, báo
  cáo tài chính quý/năm ba báo cáo và cổ đông; CafeF lấy báo cáo tài chính tóm
  tắt có nhãn để đối chiếu, giới thiệu và doanh nghiệp cùng ngành.
- `reports.py` + `README-reports.md`: lớp tài liệu. Nhận mã hoặc ngành, nạp
  danh sách ID/URL do agent hoặc trình duyệt phát hiện, tải PDF công khai,
  trích text, khử trùng lặp theo hash nội dung và lập manifest thống nhất ghi
  rõ nguồn, loại báo cáo, ngày gốc và mức truy cập.

Nguyên tắc truy cập: chỉ lấy nội dung công khai, giãn request theo host, dừng
nguồn khi bị chặn 401/403/429, không vòng qua đăng nhập hay paywall. Báo cáo
chưa lấy được ghi trạng thái rõ trong manifest, không giả vờ đầy đủ. Không đưa
PDF hay số liệu cào được vào repo; repo chỉ giữ code và tài liệu phương pháp.
