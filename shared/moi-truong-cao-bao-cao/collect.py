"""Lớp thu thập + kiểm chứng: mã cổ phiếu VN -> data.json theo hợp đồng pipeline.

Nguồn sống đã thử thật từ máy này ngày 21/12/2026 (xem README-collect.md):
  - Yahoo Finance chart API: giá OHLCV + adjclose + cổ tức/chia tách (mã .VN)
  - VNDIRECT dchart: VN-Index (lịch phiên chuẩn) + dự phòng giá
  - Vietcap IQ (iq.vietcap.com.vn): hồ sơ công ty, BCTC quý/năm 3 báo cáo, cổ đông
  - CafeF apiweb/Ajax: BCTC tóm tắt có nhãn tiếng Việt (đối chiếu + kỳ cũ), giới thiệu, cùng ngành
Nguồn chết/bị chặn, KHÔNG lách: VNDIRECT finfo (đóng kết nối), SSI/TCBS 403.
Không khóa, không đăng nhập, nghỉ giữa request, dừng ngay khi 429, cache thô ở raw/.
Số không lấy được để null/rỗng + ghi gaps; không bịa, không nội suy.

BCTC Vietcap trả mã trường (isa*/bsa*/cfa*) không nhãn. Bảng ánh xạ dưới đây suy từ
thứ tự mẫu BCTC VN và ĐÃ kiểm chứng bằng đồng nhất thức kế toán (tổng tài sản, lợi
nhuận, lưu chuyển tiền khớp từng đồng) + đối chiếu nhãn CafeF trên FPT/BSR. Riêng
Ánh xạ nợ vay đã SỬA ngày 21/12/2026 sau đối chiếu BCTC gốc: bsa56 = vay và nợ thuê
tài chính ngắn hạn, bsa57 = phải trả người bán ngắn hạn, bsa167 = doanh thu chưa thực
hiện ngắn hạn, bsa71 = vay dài hạn. Xác nhận ở BSR ba kỳ (2018/2025/Q3/2026, BCTC gốc)
và kiểm tra chéo mẫu chung trên FPT (bsa56 14.316 tỷ + bsa71 2.280 tỷ tại 30/09/2026 khớp
dư nợ vay ngắn/dài hạn công bố độc lập). Dòng tiền vay gross (cfa29/cfa30) bị API suy diễn
quý thành số âm vô nghĩa nên KHÔNG ánh xạ nữa — chúng ở lại raw_fields, mô hình lấy dư nợ
từ bảng cân đối.
Mẫu ngân hàng/chứng khoán/bảo hiểm khác mẫu doanh nghiệp: chỉ giữ raw_fields + CafeF.

ACV (22/12/2026) dạy thêm bốn điểm tổng quát: lãi liên kết có thể nằm ở isa102
khi isa15 bằng 0; XDCB dở dang là bsa163 và quỹ đầu tư phát triển là bsa86;
sàn UPCoM phải chuẩn hóa từ mã chỉ số của API; và isa21/isa22 không mặc định là
thiểu số/mẹ khi doanh nghiệp có phân bổ lợi nhuận cho Nhà nước (khu bay/an ninh
của ACV). Phân bổ lợi nhuận chỉ được chốt nhãn bằng override có nguồn trong
financial_statements_check.json (`profit_allocation`), hoặc bị gắn cờ chưa kiểm
chứng khi isa21 quá lớn so với lợi ích cổ đông không kiểm soát trên cân đối.
"""
from __future__ import annotations
import csv, json, re, time, urllib.error, urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

VN = timezone(timedelta(hours=7))
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
      "Accept": "application/json,text/plain,*/*"}
PAUSE = 0.7
HISTORY_START = "2010-01-01"

# Ánh xạ Vietcap (mẫu doanh nghiệp CT), đơn vị nguồn = đồng; xuất ra tỷ đồng.
INCOME_MAP = {  # trường chuẩn -> (mã, dấu: nguồn để chi phí âm, xuất dương cho dễ mô hình)
    "revenue_gross": ("isa1", 1), "revenue": ("isa3", 1), "cogs": ("isa4", -1),
    "gross_profit": ("isa5", 1), "financial_income": ("isa6", 1),
    "financial_expense": ("isa7", -1), "interest_expense": ("isa8", -1),
    "selling_expense": ("isa9", -1), "admin_expense": ("isa10", -1),
    "operating_profit": ("isa11", 1), "other_profit": ("isa14", 1),
    # isa15 là dòng chuẩn ở nhiều mẫu; ACV để lãi liên kết ở isa102. Giữ cả
    # hai mã rồi chọn ở _map_stmt, ghi lại mã nguồn đã dùng.
    "share_of_associates_isa15": ("isa15", 1),
    "share_of_associates_isa102": ("isa102", 1),
    "profit_before_tax": ("isa16", 1),
    "tax_expense": ("isa19", -1), "net_profit": ("isa20", 1),
    # Chưa gán nhãn thiểu số/mẹ ở tầng ánh xạ: _classify_profit_allocation()
    # chốt nhãn theo override có nguồn hoặc gắn cờ chưa kiểm chứng.
    "profit_allocation_isa21": ("isa21", 1),
    "profit_allocation_isa22": ("isa22", 1)}
BALANCE_MAP = {
    "current_assets": ("bsa1", 1), "cash": ("bsa2", 1), "short_term_investments": ("bsa5", 1),
    "receivables": ("bsa8", 1), "trade_receivables": ("bsa9", 1), "inventory": ("bsa15", 1),
    "other_current_assets": ("bsa18", 1), "long_term_assets": ("bsa23", 1),
    "fixed_assets": ("bsa29", 1),
    # bsa163 = chi phí XDCB dở dang (ACV 47.376 tỷ tại 30/9/2026, chủ yếu
    # Long Thành); không gộp vào fixed_assets vì chưa khấu hao/chưa sinh
    # doanh thu, nhưng mô hình hạ tầng phải nhìn thấy nó.
    "construction_in_progress": ("bsa163", 1),
    "long_term_investments": ("bsa43", 1),
    "total_assets": ("bsa53", 1), "total_liabilities": ("bsa54", 1),
    "current_liabilities": ("bsa55", 1), "short_term_debt": ("bsa56", 1),
    "trade_payables": ("bsa57", 1), "deferred_revenue_st": ("bsa167", 1), "long_term_liabilities": ("bsa67", 1),
    "long_term_debt": ("bsa71", 1), "equity": ("bsa78", 1),
    "charter_capital": ("bsa80", 1), "share_premium": ("bsa81", 1),
    # bsa83 thường là cổ phiếu quỹ (số âm trong vốn chủ); giữ dấu nguyên trạng.
    "treasury_shares_cost": ("bsa83", 1),
    # bsa86 = quỹ đầu tư phát triển (ACV 19.432 tỷ tại 30/9/2026).
    "development_investment_fund": ("bsa86", 1),
    "retained_earnings": ("bsa90", 1),
    "minority_interest": ("bsa210", 1)}
CASHFLOW_MAP = {
    "profit_before_tax": ("cfa1", 1), "depreciation": ("cfa2", 1),
    "cfo": ("cfa18", 1), "capex": ("cfa19", -1), "cfi": ("cfa26", 1),
    "dividends_paid": ("cfa32", -1), "cff": ("cfa34", 1),
    "net_cash_flow": ("cfa35", 1), "cash_end": ("cfa38", 1)}
# CafeF tóm tắt (có nhãn) -> trường chuẩn
CAFEF_MAP = {"KQKD": {"KQKD_2": "revenue", "KQKD_3": "cogs", "KQKD_4": "gross_profit",
                      "KQKD_9": "operating_profit", "KQKD_12": "profit_before_tax",
                      "KQKD_13": "net_profit"},
             "CDKT": {"CDKT_17": "current_assets", "CDKT_18": "cash", "CDKT_19": "short_term_investments",
                      "CDKT_20": "receivables", "CDKT_21": "inventory", "CDKT_23": "long_term_assets",
                      "CDKT_24": "fixed_assets", "CDKT_27": "total_assets", "CDKT_28": "total_liabilities",
                      "CDKT_29": "current_liabilities", "CDKT_30": "long_term_liabilities",
                      "CDKT_31": "equity", "CDKT_32": "charter_capital", "CDKT_34": "retained_earnings"}}

class RateLimited(Exception):
    pass

def _now():
    return datetime.now(VN).isoformat(timespec="seconds")

def fetch_json(url, cache: Path, refresh=False):
    """Như hedge-fund-ai/ingest.py: cache thô, thử lại 2 lần, 403/404 bỏ, 429 dừng hẳn."""
    if cache.exists() and not refresh:
        return json.loads(cache.read_text(encoding="utf-8"))
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                data = json.load(r)
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            time.sleep(PAUSE)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 429:
                raise RateLimited(f"429 từ {url.split('/')[2]} — dừng thu thập nguồn này")
            last = e
            if e.code in (400, 403, 404, 406):
                break
            time.sleep(2 * (attempt + 1))
        except Exception as e:
            last = e; time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"{type(last).__name__}: {last}")

# ---------- giá (tái dùng ingest.py của hedge-fund-ai) ----------
def _clean(o, h, l):
    if any(v is not None and v <= 0 for v in (o, h, l)) or (h is not None and l is not None and h < l):
        return None, None, None
    return o, h, l

def parse_yahoo(data, today):
    res = (data.get("chart", {}).get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        return [], [], {}
    q = res["indicators"]["quote"][0]
    adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or [None] * len(res["timestamp"])
    rows = []
    for i, ts in enumerate(res["timestamp"]):
        d = datetime.fromtimestamp(int(ts), VN).date().isoformat()
        if d >= today or q["close"][i] is None:
            continue
        o, h, l = _clean(q["open"][i], q["high"][i], q["low"][i])
        rows.append({"date": d, "open": o, "high": h, "low": l, "close": q["close"][i],
                     "volume": q["volume"][i], "adj_close": adj[i] if adj[i] and adj[i] > 0 else None})
    events = []
    ev = res.get("events") or {}
    for e in (ev.get("dividends") or {}).values():
        events.append({"date": datetime.fromtimestamp(int(e["date"]), VN).date().isoformat(),
                       "type": "dividend", "amount": e.get("amount"), "ratio": None, "source": "Yahoo Finance"})
    for e in (ev.get("splits") or {}).values():
        events.append({"date": datetime.fromtimestamp(int(e["date"]), VN).date().isoformat(),
                       "type": "split", "amount": None,
                       "ratio": f"{e.get('numerator')}:{e.get('denominator')}", "source": "Yahoo Finance"})
    return rows, sorted(events, key=lambda x: x["date"]), res.get("meta", {})

def parse_vndirect(data, today, is_index=False):
    if data.get("s") != "ok":
        return []
    k = 1 if is_index else 1000
    rows = []
    for i, ts in enumerate(data["t"]):
        d = datetime.fromtimestamp(int(ts), timezone.utc).date().isoformat()
        if d >= today or data["c"][i] is None:
            continue
        o, h, l = _clean(data["o"][i] * k, data["h"][i] * k, data["l"][i] * k)
        rows.append({"date": d, "open": o, "high": h, "low": l, "close": data["c"][i] * k,
                     "volume": int(data["v"][i] or 0), "adj_close": None})
    return rows

# ---------- BCTC ----------
def _period(year, length):
    if length == 5:
        return str(year), f"{year}-12-31"
    end = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}[length]
    return f"{year}Q{length}", f"{year}-{end}"

def _map_stmt(rows, mapping, is_company, extra_eps=False):
    out = []
    for r in rows or []:
        period, pend = _period(r["yearReport"], r["lengthReport"])
        d = {"period": period, "period_end": pend,
             "published_date": (r.get("publicDate") or "")[:10] or None, "source": "Vietcap IQ"}
        used = set()
        if is_company:
            for field, (code, sign) in mapping.items():
                v = r.get(code)
                d[field] = round(sign * v / 1e9, 3) if v is not None else None
                used.add(code)
            if extra_eps:
                d["eps"] = r.get("isa23") or None  # đồng/cp, không đổi đơn vị
                used.add("isa23")
            if "share_of_associates_isa15" in d or "share_of_associates_isa102" in d:
                a15 = d.get("share_of_associates_isa15")
                a102 = d.get("share_of_associates_isa102")
                if a15 not in (None, 0):
                    d["share_of_associates"] = a15
                    d["share_of_associates_source_code"] = "isa15"
                    if a102 not in (None, 0) and abs(a102 - a15) > 0.001:
                        d["share_of_associates_conflict_ty"] = round(a102 - a15, 3)
                elif a102 is not None:
                    d["share_of_associates"] = a102
                    d["share_of_associates_source_code"] = "isa102"
                else:
                    d["share_of_associates"] = None
                    d["share_of_associates_source_code"] = None
        d["raw_fields"] = {k: v for k, v in r.items()
                           if re.match(r"^(isa|bsa|cfa|isb|iss|isi|bsb|cfb)", k) and v and k not in used}
        out.append(d)
    return sorted(out, key=lambda x: x["period_end"])

def _cafef_annual(ticker, raw, refresh, sources, gaps):
    """BCTC tóm tắt năm có nhãn; trả {period: {stmt: fields}} đơn vị tỷ đồng."""
    result = {}
    for code, stmt in (("KQKD", "income"), ("CDKT", "balance")):
        url = (f"https://apiweb.cafef.vn/api/v1/BCTC/GetReportSummary?symbol={ticker}"
               f"&pageIndex=1&pageSize=30&reportType={code}&TypeTime=1")
        try:
            d = fetch_json(url, raw / f"cafef_{code}.json", refresh)["value"]
        except Exception as e:
            gaps.append(f"CafeF BCTC {code} lỗi ({e})"); continue
        if not d.get("data"):
            gaps.append(f"CafeF BCTC {code}: không có dữ liệu cho {ticker}"); continue
        sources.append({"name": f"CafeF BCTC tóm tắt {code}", "url": url, "fetched_at": _now(),
                        "covers": f"{stmt} năm, trường có nhãn tiếng Việt (đối chiếu + kỳ cũ)"})
        for per in d["data"][0]["data"]:
            if per.get("quater"):
                continue
            fields = {CAFEF_MAP[code][x["code"]]: round(x["value"] / 1e9, 3)
                      for x in per["data"] if x["code"] in CAFEF_MAP[code] and x["value"] is not None}
            result.setdefault(str(per["year"]), {})[stmt] = {
                **fields, "_audit": per.get("content")}
    return result

def _manual(out_dir, gaps, sources):
    """Đường nhập tay: manual/*.csv|*.xlsx, cột period + tên trường chuẩn (tỷ đồng),
    tên file chứa income|balance|cashflow và annual|quarterly. Ghi đè kỳ trùng."""
    found = {}
    mdir = out_dir / "manual"
    if not mdir.exists():
        return found
    for f in sorted(mdir.iterdir()):
        stmt = next((s for s in ("income", "balance", "cashflow") if s in f.name.lower()), None)
        freq = "quarterly" if "quarter" in f.name.lower() else "annual"
        if not stmt or f.suffix.lower() not in (".csv", ".xlsx"):
            continue
        try:
            if f.suffix.lower() == ".csv":
                rows = list(csv.DictReader(f.open(encoding="utf-8-sig")))
            else:
                import openpyxl
                ws = openpyxl.load_workbook(f, data_only=True).active
                it = ws.iter_rows(values_only=True); head = [str(h) for h in next(it)]
                rows = [dict(zip(head, r)) for r in it]
        except Exception as e:
            gaps.append(f"manual/{f.name} không đọc được ({e})"); continue
        clean = []
        for r in rows:
            if not r.get("period"):
                continue
            d = {"period": str(r["period"]).strip(), "source": f"manual/{f.name}"}
            m = re.match(r"(\d{4})(?:Q([1-4]))?", d["period"])
            d["period_end"] = _period(int(m[1]), int(m[2]) if m[2] else 5)[1] if m else None
            for k, v in r.items():
                if k not in ("period", "period_end") and v not in (None, ""):
                    try: d[k] = float(str(v).replace(",", ""))
                    except ValueError: d[k] = v
            clean.append(d)
        found.setdefault(freq, {})[stmt] = clean
        sources.append({"name": f"Nhập tay {f.name}", "url": None, "fetched_at": _now(),
                        "covers": f"{stmt} {freq}, {len(clean)} kỳ (ghi đè nguồn tự động khi trùng kỳ)"})
    return found

def normalize_exchange(raw):
    """Chuẩn hóa mã sàn từ API: Vietcap trả tên chỉ số (VNINDEX/UpcomIndex),
    không phải tên sàn. Giữ mã gốc ở exchange_raw để truy vết."""
    key = re.sub(r"[^A-Z0-9]", "", str(raw or "").upper())
    return {"VNINDEX": "HOSE", "HSX": "HOSE", "HOSE": "HOSE",
            "HOSEINDEX": "HOSE", "HNX": "HNX", "HNXINDEX": "HNX",
            "UPCOM": "UPCoM", "UPCOMINDEX": "UPCoM", "UPC": "UPCoM"}.get(key, raw)


def _allocation_suspicion(data):
    """isa21 có thể không phải lợi ích thiểu số: ACV ghi phần hạ tầng Nhà nước
    + an ninh + thiểu số vào isa21 (1.650 tỷ năm 2025) trong khi lợi ích CĐTS
    trên cân đối chỉ 56 tỷ. Cờ này chỉ nói 'phải kiểm chứng', không tự kết luận."""
    hits = []
    for freq in ("annual", "quarterly"):
        bal = {r.get("period"): r for r in data["financials"][freq]["balance"]}
        for r in data["financials"][freq]["income"]:
            isa21 = r.get("profit_allocation_isa21")
            if isa21 is None:
                continue
            minority_interest = (bal.get(r.get("period")) or {}).get("minority_interest")
            threshold = max(100.0, 3.0 * abs(minority_interest or 0),
                            0.05 * abs(r.get("net_profit") or 0))
            if abs(isa21) > threshold:
                hits.append({"freq": freq, "period": r.get("period"),
                             "isa21_ty": isa21,
                             "minority_interest_ty": minority_interest,
                             "net_profit_ty": r.get("net_profit")})
    return hits


def classify_profit_allocation(data, override, gaps, checks):
    """Chốt nhãn isa21/isa22.

    - Có override có nguồn trong financial_statements_check.json
      (`profit_allocation.type` = standard | state_infrastructure_security):
      dùng đúng cơ chế đó.
    - Không override mà isa21 bất thường so với lợi ích CĐTS: không gọi isa21
      là thiểu số nữa (minority_profit=None), isa22 giữ làm LNST thuộc cổ đông
      tạm thời kèm cờ chưa kiểm chứng.
    - Còn lại: mẫu chuẩn thiểu số/mẹ như trước (BSR không đổi)."""
    override = override if isinstance(override, dict) else None
    if override and not (override.get("source") or override.get("url")):
        gaps.append("profit_allocation override thiếu source/url — bỏ qua, không chốt nhãn isa21/isa22 bằng khẳng định không nguồn")
        override = None
    otype = str((override or {}).get("type") or "").strip().lower()
    if override and otype not in ("standard", "state_infrastructure_security",
                                   "state_allocation"):
        gaps.append(f"profit_allocation.type={otype!r} không nhận diện được — bỏ qua override")
        override, otype = None, ""
    hits = _allocation_suspicion(data)
    suspicious = bool(hits) and not override
    minority_by_period = (override or {}).get("minority_profit_ty_by_period") or {}
    for freq in ("annual", "quarterly"):
        for r in data["financials"][freq]["income"]:
            isa21 = r.get("profit_allocation_isa21")
            isa22 = r.get("profit_allocation_isa22")
            if isa21 is None and isa22 is None:
                continue  # dòng nhập tay đã tự khai nhãn, tôn trọng nguyên trạng
            if otype in ("state_infrastructure_security", "state_allocation"):
                minority = minority_by_period.get(r.get("period"))
                r["profit_allocation_status"] = "state_allocation_sourced"
                r["net_profit_company_portion"] = isa22
                r["net_profit_parent"] = isa22  # phần thuộc cổ đông, loại phần Nhà nước
                r["net_profit_state_security_and_minority"] = isa21
                r["minority_profit"] = minority
                r["net_profit_state_portion"] = (
                    round(isa21 - minority, 3)
                    if isa21 is not None and minority is not None else None)
                r["net_profit_parent_incl_state_security"] = (
                    round(r["net_profit"] - minority, 3)
                    if r.get("net_profit") is not None and minority is not None else None)
            elif suspicious:
                r["profit_allocation_status"] = "unverified_suspicious_isa21"
                r["net_profit_company_portion"] = isa22
                r["net_profit_parent"] = isa22
                r["net_profit_state_security_and_minority"] = isa21
                r["minority_profit"] = None
                r["net_profit_state_portion"] = None
                r["net_profit_parent_incl_state_security"] = None
            else:
                r["profit_allocation_status"] = (
                    "standard_sourced" if override else "standard_assumed")
                r["minority_profit"] = isa21
                r["net_profit_parent"] = isa22
                r["net_profit_company_portion"] = isa22
    summary = {"status": ("state_allocation_sourced" if otype.startswith("state")
                          else "unverified_suspicious_isa21" if suspicious
                          else "standard_sourced" if override else "standard_assumed"),
               "override": override, "suspicion_hits": hits[:12]}
    data["profit_allocation"] = summary
    if suspicious:
        worst = max(hits, key=lambda h: abs(h["isa21_ty"] or 0))
        msg = (f"isa21 bất thường ({worst['period']}: {worst['isa21_ty']:,.1f} tỷ so lợi ích "
               f"CĐTS {worst['minority_interest_ty']} tỷ) — có thể gồm phân bổ Nhà nước/an ninh, "
               "không mặc định là lợi ích thiểu số. minority_profit để trống; cần override "
               "profit_allocation có nguồn trong financial_statements_check.json")
        gaps.append(msg)
        checks.append({"item": "Phân bổ lợi nhuận isa21/isa22", "source_a": "Vietcap IQ",
                       "value_a": worst["isa21_ty"], "source_b": "Lợi ích CĐTS cân đối",
                       "value_b": worst["minority_interest_ty"], "diff_pct": None,
                       "note": msg})
    return summary


# ---------- chính ----------
def collect(ticker: str, out_dir: Path, refresh=False) -> dict:
    ticker = ticker.strip().upper()
    out_dir = Path(out_dir); raw = out_dir / "raw"; raw.mkdir(parents=True, exist_ok=True)
    sources, gaps, checks = [], [], []
    today = datetime.now(VN).date().isoformat()
    p1 = int(datetime.fromisoformat(HISTORY_START).replace(tzinfo=timezone.utc).timestamp()); p2 = int(time.time())
    data = {"ticker": ticker, "collected_at": _now(), "company": {}, "prices": [], "index_prices": [],
            "corporate_actions": [], "financials": {"unit": "ty_dong",
            "annual": {"income": [], "balance": [], "cashflow": []},
            "quarterly": {"income": [], "balance": [], "cashflow": []}},
            "shareholders": [], "subsidiaries": [], "history": [], "peers": [], "disclosures": [],
            "sources": sources, "gaps": gaps, "cross_checks": checks}

    # VN-Index trước: lịch phiên chuẩn để lọc nến ngày nghỉ của Yahoo
    url = f"https://dchart-api.vndirect.com.vn/dchart/history?symbol=VNINDEX&resolution=D&from={p1}&to={p2}"
    try:
        idx = parse_vndirect(fetch_json(url, raw / "vndirect_VNINDEX.json", refresh), today, True)
        data["index_prices"] = [{"date": r["date"], "close": r["close"], "volume": r["volume"]} for r in idx]
        sources.append({"name": "VNDIRECT dchart VN-Index", "url": url, "fetched_at": _now(),
                        "covers": f"VN-Index {idx[0]['date']}..{idx[-1]['date']}, lịch phiên chuẩn"})
    except Exception as e:
        idx = []; gaps.append(f"VN-Index VNDIRECT lỗi ({e}) — không lọc được lịch phiên")
    calendar = {r["date"] for r in idx}

    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}.VN"
           f"?period1={p1}&period2={p2}&interval=1d&events=div%2Csplit")
    rows, meta = [], {}
    try:
        rows, data["corporate_actions"], meta = parse_yahoo(
            fetch_json(url, raw / f"yahoo_{ticker}.json", refresh), today)
        if rows:
            sources.append({"name": "Yahoo Finance chart API", "url": url, "fetched_at": _now(),
                            "covers": "OHLCV + adj_close + cổ tức/chia tách, giá VND"})
    except Exception as e:
        gaps.append(f"Yahoo {ticker}.VN lỗi ({e}) — thử VNDIRECT")
    if True:  # luôn thử VNDIRECT: Yahoo thường chỉ từ ngày lên HOSE, VNDIRECT có cả UPCOM
        u2 = f"https://dchart-api.vndirect.com.vn/dchart/history?symbol={ticker}&resolution=D&from={p1}&to={p2}"
        try:
            vrows = parse_vndirect(fetch_json(u2, raw / f"vndirect_{ticker}.json", refresh), today)
            earlier = [r for r in vrows if not rows or r["date"] < rows[0]["date"]]
            if len(rows) < 60 and len(vrows) > len(rows):
                rows = vrows
                gaps.append("Giá dùng VNDIRECT chưa điều chỉnh (adj_close=null): Yahoo thiếu/ngắn")
            elif earlier:
                rows = earlier + rows
                gaps.append(f"Giá trước {earlier[-1]['date']} lấy VNDIRECT chưa điều chỉnh (adj_close=null, "
                            "thường là giai đoạn UPCOM/HNX); điểm nối với Yahoo có thể gãy do điều chỉnh cổ tức/chia tách")
                if vrows: sources.append({"name": "VNDIRECT dchart", "url": u2, "fetched_at": _now(),
                                "covers": "OHLCV chưa điều chỉnh (dự phòng + giai đoạn trước HOSE)"})
        except Exception as e:
            gaps.append(f"VNDIRECT giá lỗi ({e})")
    if calendar and rows:
        kept = [r for r in rows if r["date"] in calendar]
        if kept:  # mã UPCOM/HNX vẫn chung lịch; chỉ áp khi còn dữ liệu
            rows = kept
    data["prices"] = rows
    if not rows:
        gaps.append(f"Không lấy được giá {ticker} từ Yahoo lẫn VNDIRECT")
    if not data["corporate_actions"]:
        gaps.append("Cổ tức/chia tách: Yahoo không có sự kiện (có thể thiếu, nhất là giai đoạn UPCOM) — rà công bố")

    # Hồ sơ + cổ đông Vietcap
    base = f"https://iq.vietcap.com.vn/api/iq-insight-service/v1/company/{ticker}"
    prof = {}
    try:
        prof = fetch_json(base, raw / "vietcap_company.json", refresh).get("data") or {}
        sources.append({"name": "Vietcap IQ hồ sơ công ty", "url": base, "fetched_at": _now(),
                        "covers": "tên, ngành ICB, mô tả, ngày niêm yết, số cổ phiếu, free float"})
    except Exception as e:
        gaps.append(f"Vietcap hồ sơ lỗi ({e})")
    strip = lambda s: re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip() or None
    exchange_raw = prof.get("comGroupCode") or meta.get("fullExchangeName")
    shares_issued = prof.get("issueShare")
    # numberOfSharesMktCap là cổ phiếu đang lưu hành (đã loại cổ phiếu quỹ):
    # ACV 3.582.324.023 so phát hành 3.582.847.523, chênh 523.500 cổ phiếu quỹ.
    shares_outstanding = prof.get("numberOfSharesMktCap") or shares_issued
    treasury_shares = None
    if shares_issued and shares_outstanding and shares_issued >= shares_outstanding:
        treasury_shares = int(round(shares_issued - shares_outstanding))
    data["company"] = {
        "name": prof.get("viOrganName"), "name_en": prof.get("enOrganName"),
        "exchange": normalize_exchange(exchange_raw), "exchange_raw": exchange_raw,
        "sector": prof.get("sectorVn"), "industry": None,
        "icb_code_lv2": prof.get("icbCodeLv2"), "icb_code_lv4": prof.get("icbCodeLv4"),
        "company_type": prof.get("comTypeCode"), "profile": strip(prof.get("profile")),
        "listed_date": (prof.get("listingDate") or "")[:10] or None,
        "shares_issued": shares_issued,
        "shares_outstanding": int(round(shares_outstanding)) if shares_outstanding else None,
        "treasury_shares": treasury_shares,
        "free_float": prof.get("freeFloat"),
        "free_float_shares": prof.get("freeFloat"),
        "free_float_pct": prof.get("freeFloatPercentage"),
        "charter_capital": None, "website": None, "state_pct": prof.get("statePercentage"),
        "foreign_pct": prof.get("foreignerPercentage"), "foreign_limit": prof.get("maximumForeignPercentage")}
    try:
        u = f"https://cafef.vn/du-lieu/Ajax/PageNew/CompanyIntro.ashx?Symbol={ticker.lower()}"
        intro = (fetch_json(u, raw / "cafef_intro.json", refresh).get("Data") or {})
        data["company"]["website"] = intro.get("Web") or None
        data["company"]["profile_cafef"] = intro.get("Intro") or None
        data["company"]["name"] = data["company"]["name"] or intro.get("Name")
        sources.append({"name": "CafeF CompanyIntro", "url": u, "fetched_at": _now(), "covers": "website, giới thiệu ngắn"})
    except Exception as e:
        gaps.append(f"CafeF giới thiệu lỗi ({e})")
    try:
        holders = fetch_json(f"{base}/shareholder", raw / "vietcap_shareholder.json", refresh).get("data") or []
        data["shareholders"] = sorted(
            [{"name": h.get("ownerName"), "pct": round(h["percentage"] * 100, 3) if h.get("percentage") is not None else None,
              "shares": h.get("quantity"), "as_of": h.get("publicDate"), "type": h.get("ownerType"),
              "position": h.get("positionName")} for h in holders if h.get("quantity")],
            key=lambda x: -(x["shares"] or 0))
        sources.append({"name": "Vietcap IQ cổ đông", "url": f"{base}/shareholder", "fetched_at": _now(),
                        "covers": "cổ đông lớn/lãnh đạo; pct theo ngày công bố từng dòng, có thể lệch số CP hiện tại"})
    except Exception as e:
        gaps.append(f"Vietcap cổ đông lỗi ({e})")
    gaps.append("Công ty con/liên kết và lịch sử hình thành: Vietcap/CafeF không có endpoint công khai "
                "(đã thử subsidiary/affiliate/officer/event -> 404) — cần BCTN/công bố, lớp nghiên cứu bổ sung")
    gaps.append("Công bố/sự kiện gần đây: không có API công khai sống (VNDIRECT finfo đóng kết nối, "
                "CafeF Events 404, HOSE là SPA) — lớp nghiên cứu lấy từ công bố gốc")

    # BCTC Vietcap
    is_company = (prof.get("comTypeCode") or "CT") == "CT"
    if not is_company:
        gaps.append(f"Mẫu BCTC {prof.get('comTypeCode')} (ngân hàng/CK/bảo hiểm) khác mẫu doanh nghiệp: "
                    "Vietcap chỉ giữ raw_fields, trường chuẩn lấy từ CafeF/nhập tay")
    for section, stmt, mapping, eps in (("INCOME_STATEMENT", "income", INCOME_MAP, True),
                                        ("BALANCE_SHEET", "balance", BALANCE_MAP, False),
                                        ("CASH_FLOW", "cashflow", CASHFLOW_MAP, False)):
        url = f"{base}/financial-statement?section={section}"
        try:
            d = fetch_json(url, raw / f"vietcap_{section}.json", refresh).get("data") or {}
        except Exception as e:
            gaps.append(f"Vietcap BCTC {section} lỗi ({e})"); continue
        data["financials"]["annual"][stmt] = _map_stmt(d.get("years"), mapping, is_company, eps)
        data["financials"]["quarterly"][stmt] = _map_stmt(d.get("quarters"), mapping, is_company, eps)
        sources.append({"name": f"Vietcap IQ BCTC {section}", "url": url, "fetched_at": _now(),
                        "covers": f"{stmt}: {len(d.get('years') or [])} kỳ năm + {len(d.get('quarters') or [])} quý "
                                  "(quý là quý đơn, không lũy kế — đã kiểm tra cfa1 khớp KQKD quý)"})
    gaps.append("Dòng tiền vay gross của API (cfa29/cfa30) không dùng được: quý suy diễn từ lũy kế ra số âm "
                "vô nghĩa, nên pipeline không ánh xạ; dư nợ lấy từ bảng cân đối (bsa56/bsa71, đã xác nhận bằng "
                "BCTC gốc BSR và kiểm tra chéo FPT), dòng tiền vay ròng cần BCTC gốc khi thật sự cần")

    # CafeF: đối chiếu + bổ sung kỳ năm cũ Vietcap không có
    cafef = _cafef_annual(ticker, raw, refresh, sources, gaps)
    for stmt in ("income", "balance"):
        have = {r["period"]: r for r in data["financials"]["annual"][stmt]}
        for period, stmts in cafef.items():
            if stmt not in stmts:
                continue
            f = {k: v for k, v in stmts[stmt].items() if not k.startswith("_")}
            if period in have:
                for k, v in f.items():
                    a = have[period].get(k)
                    if a is not None and v and abs(a - v) / max(abs(v), 1e-9) > 0.001:
                        checks.append({"item": f"{stmt}.{k} {period}", "source_a": "Vietcap IQ", "value_a": a,
                                       "source_b": "CafeF", "value_b": v,
                                       "diff_pct": round(100 * (a - v) / abs(v), 3),
                                       "note": "lệch >0,1% — giữ Vietcap, rà BCTC gốc"})
            else:
                have[period] = {"period": period, "period_end": f"{period}-12-31",
                                "source": f"CafeF tóm tắt ({stmts[stmt].get('_audit') or '?'})", **f}
        data["financials"]["annual"][stmt] = sorted(have.values(), key=lambda x: x["period_end"])
    if cafef:
        checks.append({"item": "BCTC năm Vietcap vs CafeF (trường trùng)", "source_a": "Vietcap IQ",
                       "value_a": None, "source_b": "CafeF", "value_b": None, "diff_pct": None,
                       "note": "chỉ liệt kê riêng các trường lệch >0,1% ở trên; không có dòng lệch nghĩa là khớp"})
    bal = data["financials"]["annual"]["balance"] or data["financials"]["quarterly"]["balance"]
    if bal and bal[-1].get("charter_capital"):
        data["company"]["charter_capital"] = bal[-1]["charter_capital"]  # tỷ đồng, kỳ gần nhất
        data["company"]["charter_capital_period"] = bal[-1]["period"]

    # Cùng ngành CafeF
    try:
        u = f"https://cafef.vn/du-lieu/Ajax/CungNganh/AjaxSameCategory.ashx?symbol={ticker.lower()}&pageIndex=1"
        items = ((fetch_json(u, raw / "cafef_peers.json", refresh).get("Data") or {}).get("Items") or [])
        data["peers"] = [{"ticker": i["Symbol"], "name": i.get("Name"), "exchange": i.get("Center"),
                          "sector": data["company"]["sector"], "source": "CafeF cùng ngành"}
                         for i in items if i.get("Symbol") != ticker]
        sources.append({"name": "CafeF cùng ngành", "url": u, "fetched_at": _now(),
                        "covers": "mã cùng phân ngành CafeF (rộng, cần lọc tay theo chuỗi giá trị)"})
        if not data["peers"]:
            gaps.append("CafeF cùng ngành không trả mã nào khác (ngành hẹp/độc quyền niêm yết) — peers phải chọn tay, "
                        "lưu ý đối thủ lớn chưa niêm yết sẽ không xuất hiện")
    except Exception as e:
        gaps.append(f"CafeF cùng ngành lỗi ({e})")

    # Nhập tay ghi đè cuối cùng
    for freq, stmts in _manual(out_dir, gaps, sources).items():
        for stmt, rows in stmts.items():
            have = {r["period"]: r for r in data["financials"][freq][stmt]}
            have.update({r["period"]: r for r in rows})
            data["financials"][freq][stmt] = sorted(have.values(), key=lambda x: x.get("period_end") or "")

    # Kỳ bất thường + điều chỉnh có nguồn từ đối chiếu BCTC gốc (nếu đã có):
    # cơ chế dùng chung cho mọi mã, file check khai period_notes/
    # valuation_adjustments/profit_allocation/treasury_shares.
    chk = out_dir / "financial_statements_check.json"
    check_payload = {}
    if chk.exists():
        try:
            check_payload = json.loads(chk.read_text(encoding="utf-8"))
            data["period_notes"] = check_payload.get("period_notes") or []
            data["valuation_adjustments"] = check_payload.get("valuation_adjustments") or []
            for n in data["period_notes"]:
                for freq in ("annual", "quarterly"):
                    for stmt in data["financials"][freq].values():
                        for r in stmt:
                            if r.get("period") == n.get("period"):
                                r["period_note"] = n.get("note")
            treasury_override = check_payload.get("treasury_shares")
            if isinstance(treasury_override, dict) and treasury_override.get("value") is not None:
                if not (treasury_override.get("source") or treasury_override.get("url")):
                    gaps.append("treasury_shares override thiếu source/url — bỏ qua")
                elif data["company"].get("shares_issued"):
                    treasury = int(treasury_override["value"])
                    data["company"]["treasury_shares"] = treasury
                    data["company"]["shares_outstanding"] = (
                        int(data["company"]["shares_issued"]) - treasury)
                    data["company"]["treasury_shares_source"] = (
                        treasury_override.get("source") or treasury_override.get("url"))
        except Exception as e:
            gaps.append(f"financial_statements_check.json không đọc được ({e})")
    classify_profit_allocation(data, check_payload.get("profit_allocation"),
                               gaps, checks)
    (out_dir / "data.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data

if __name__ == "__main__":
    import sys
    t = sys.argv[1]; out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(f"output/{t.upper()}")
    d = collect(t, out, refresh="--refresh" in sys.argv)
    f = d["financials"]
    print(t.upper(), d["company"]["name"], "| giá", len(d["prices"]),
          "| BCTC năm", {k: len(v) for k, v in f["annual"].items()},
          "| quý", {k: len(v) for k, v in f["quarterly"].items()},
          "| cổ đông", len(d["shareholders"]), "| peers", len(d["peers"]), "| gaps", len(d["gaps"]))
