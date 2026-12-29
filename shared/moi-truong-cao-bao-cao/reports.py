#!/usr/bin/env python3
"""Lớp nguồn báo cáo: báo cáo phân tích CTCK + BCTC gốc, cho doanh nghiệp và ngành.

Trạng thái kiểm chứng thật 29/12/2026 (chi tiết README-reports.md):
  - Vietstock: GET /downloadedoc/{id} trả PDF công khai, không cần đăng nhập
    (HEAD trả 404 nên luôn GET). Endpoint tìm kiếm POST
    /View/ChannelEDocumentPage trả rỗng (ok nhưng ids=[]) dù giao diện có
    257 báo cáo MWG: ID phải do agent/trình duyệt phát hiện từ href
    /bao-cao-phan-tich/{id}/... rồi nạp vào qua file JSON hoặc CLI.
  - CafeF: trang /du-lieu/report/...chn có metadata/tóm tắt; HTML có thể
    chứa URL PDF mediacdn (nút tải) — trích được thì tải, không thì ghi
    metadata + trạng thái chưa lấy được. Không đoán URL. Link "xem tất cả"
    /du-lieu/bao-cao-phan-tich/{mã}.chn trả 404.
  - Vietcap: bài trên trading.vietcap.com.vn/iq/report-detail/... công khai
    trên trình duyệt, nhưng PDF proxy tải bằng script trả HTML vỏ ứng dụng
    (không phải PDF). Script nhận diện và ghi "cần trình duyệt/phiên hợp lệ",
    không lách khóa, không giả vờ tải được.
  - Website doanh nghiệp kiểu Liferay: liệt kê tài liệu UUID trong HTML.
  - Trích text bằng pdftotext; PDF quét gắn cờ scanned (<300 ký tự/trang).

Quy trình chuẩn (doanh nghiệp lẫn ngành):
  agent/trình duyệt phát hiện ID/URL -> ghi file discovery JSON ->
  `reports.py bundle --ticker MWG|--sector "bán lẻ" --input discovery.json
  --out <thư mục>` -> script tải/trích text/khử trùng hash/manifest.json ->
  agent đọc đối chiếu. Nạp thêm báo cáo ngành chỉ cần thêm dòng vào JSON,
  không sửa code.

Ràng buộc truy cập: giãn request >=1,5 giây/host, tôn trọng 401/403/429
(dừng nguồn/host đó, không lách), không vòng qua paywall/đăng nhập, không
đổi User-Agent để qua mặt.
"""
import argparse, hashlib, html, json, os, re, shutil, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta

UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 "
      "Safari/537.36 ticker-to-report/1.0")
_last = {}
VN = timezone(timedelta(hours=7))

KINDS = {
    "company_analysis": "phân tích doanh nghiệp",
    "sector_analysis": "phân tích ngành",
    "financial_statement": "BCTC gốc",
    "annual_report": "báo cáo thường niên",
    "other": "khác",
}
ACCESS = {
    "full_text": "toàn văn",
    "public_summary": "tóm tắt công khai",
    "seen_not_retrieved": "thấy nhưng chưa lấy được",
    "locked": "khóa",
}


class Blocked(Exception):
    """Nguồn trả 401/403/429: dừng nguồn này, không thử đường khác để lách."""


class NotPdf(Exception):
    """Phản hồi không phải PDF (thường là HTML vỏ ứng dụng/khóa đăng nhập)."""
    def __init__(self, url, nbytes, content_type=None):
        self.url, self.nbytes, self.content_type = url, nbytes, content_type
        super().__init__(f"{url} không trả PDF ({nbytes} byte"
                         + (f", {content_type}" if content_type else "") + ")")


def fetch(url, timeout=30, data=None, headers=None, polite_delay=1.5):
    host = urllib.parse.urlparse(url).netloc
    wait = polite_delay - (time.time() - _last.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    req = urllib.request.Request(url, data=data,
                                 headers={"User-Agent": UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return r.status, dict(r.headers), body
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            raise Blocked(f"{url} trả {e.code}; tôn trọng chặn, không lách") from e
        raise
    finally:
        _last[host] = time.time()


def strip_html(raw):
    s = raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else raw
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s, flags=re.S | re.I)
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s))).strip()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def pdf_info(path):
    info = {"pages": None, "scanned": None, "text_chars": None,
            "sha256": sha256_file(path), "bytes": os.path.getsize(path)}
    if shutil.which("pdfinfo"):
        out = subprocess.run(["pdfinfo", path], capture_output=True, text=True).stdout
        m = re.search(r"^Pages:\s*(\d+)", out, re.M)
        info["pages"] = int(m.group(1)) if m else None
    if shutil.which("pdftotext"):
        out = subprocess.run(["pdftotext", "-layout", path, "-"],
                             capture_output=True).stdout.decode("utf-8", "ignore")
        info["text_chars"] = len(out.strip())
        pages = info["pages"] or 1
        info["scanned"] = info["text_chars"] / pages < 300
        if info["scanned"]:
            info["note"] = ("PDF quét: cần agent render trang (pdftoppm) và đọc hình, "
                            "hoặc OCR nếu máy có.")
    return info


def extract_text(path, out=None):
    if not shutil.which("pdftotext"):
        raise RuntimeError("Máy không có pdftotext")
    out = out or re.sub(r"\.pdf$", ".txt", path, flags=re.I)
    subprocess.run(["pdftotext", "-layout", path, out], check=True)
    return out


def _save_pdf(body, outdir, name, url):
    if not body.startswith(b"%PDF"):
        raise NotPdf(url, len(body))
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, name)
    open(path, "wb").write(body)
    return path


def vietstock_id(value):
    """Nhận ID trần hoặc URL Vietstock, trả ID số."""
    m = re.search(r"(?:downloadedoc|bao-cao-phan-tich)/(\d+)", str(value))
    if m:
        return m.group(1)
    if str(value).isdigit():
        return str(value)
    raise ValueError(f"Không rút được ID Vietstock từ {value!r}")


def download_vietstock(value, outdir, name=None, reuse=True):
    rid = vietstock_id(value)
    url = f"https://finance.vietstock.vn/downloadedoc/{rid}"
    path = os.path.join(outdir, name or f"vietstock-{rid}.pdf")
    if reuse and os.path.exists(path) and open(path, "rb").read(4) == b"%PDF":
        return {"source": "Vietstock", "id": rid, "url": url, "path": path,
                "cached": True, **pdf_info(path)}
    _, headers, body = fetch(url)
    if not body.startswith(b"%PDF"):
        raise NotPdf(url, len(body), headers.get("Content-Type"))
    path = _save_pdf(body, outdir, name or f"vietstock-{rid}.pdf", url)
    return {"source": "Vietstock", "id": rid, "url": url, "path": path,
            "cached": False, **pdf_info(path)}


def search_vietstock(keyword, page=1, page_size=20, report_type_id=58,
                     fromdate="", todate="", retries=2, timeout=20):
    """Thử endpoint tìm kiếm công khai của Vietstock.

    Thật 29/12/2026: endpoint trả 200 nhưng rỗng (ids=[]) cho MWG dù giao
    diện có 257 báo cáo. Trả ok=false/status=empty trung thực, không ok giả.
    Đường đáng tin cậy: agent/trình duyệt phát hiện ID từ href giao diện.
    """
    base = "https://finance.vietstock.vn/bao-cao-phan-tich"
    _, _, page_html = fetch(base, timeout=timeout)
    m = re.search(rb'name="__RequestVerificationToken"[^>]*value="([^"]+)"', page_html)
    token = m.group(1).decode() if m else ""
    payload = urllib.parse.urlencode({
        "keyword": keyword, "fromdate": fromdate, "todate": todate,
        "page": page, "pageSize": page_size, "reportTypeID": report_type_id,
        "__RequestVerificationToken": token}).encode()
    last = None
    for attempt in range(retries):
        try:
            _, _, body = fetch("https://finance.vietstock.vn/View/ChannelEDocumentPage",
                               timeout=timeout, data=payload,
                               headers={"X-Requested-With": "XMLHttpRequest",
                                        "Referer": base})
            ids = sorted(set(re.findall(r"/bao-cao-phan-tich/(\d+)/",
                                        body.decode("utf-8", "ignore"))))
            if not ids:
                return {"ok": False, "status": "empty", "ids": [],
                        "attempt": attempt + 1,
                        "note": ("Endpoint tìm kiếm Vietstock trả rỗng (kiểm chứng "
                                 "29/12/2026); hãy nạp ID/URL do agent/trình duyệt "
                                 "phát hiện qua --input hoặc --vietstock.")}
            return {"ok": True, "status": "found", "ids": ids, "attempt": attempt + 1}
        except Blocked:
            raise
        except Exception as e:
            last = e
            time.sleep(3 * (attempt + 1))
    return {"ok": False, "status": "error", "ids": [],
            "error": f"{type(last).__name__}: {last}",
            "note": "Tìm kiếm Vietstock không ổn định; hãy truyền ID/URL đã biết."}


def cafef_pdf_urls(raw_html):
    """URL PDF mediacdn thật nằm trong HTML trang report CafeF (không đoán)."""
    s = html.unescape(raw_html.decode("utf-8", "ignore")
                      if isinstance(raw_html, bytes) else raw_html)
    urls = re.findall(r'https?://[^\s"\'<>]+?\.pdf(?:\?[^\s"\'<>]*)?', s, re.I)
    seen, out = set(), []
    for u in urls:
        u = u.rstrip(").,;")
        if u not in seen:
            seen.add(u); out.append(u)
    # Ưu tiên PDF báo cáo phân tích trên mediacdn
    out.sort(key=lambda u: (0 if "mediacdn" in u and "PhanTichBaoCao" in u
                            else 1 if "mediacdn" in u else 2))
    return out


def cafef_report(url):
    """Metadata + tóm tắt + URL PDF (nếu HTML chứa) từ trang báo cáo CafeF."""
    _, _, body = fetch(url)
    txt = strip_html(body)
    def grab(pat):
        m = re.search(pat, txt)
        return m.group(1).strip() if m else None
    summary = None
    m = re.search(r"Tóm tắt AI\s+(.*?)\s+Khuyến cáo:", txt)
    if m:
        summary = m.group(1).strip()
    s = body.decode("utf-8", "ignore")
    title = None
    m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]+)"', s, re.I)
    if m:
        title = html.unescape(m.group(1)).strip()
    pdfs = cafef_pdf_urls(body)
    return {"source": "CafeF", "url": url, "title": title,
            "ticker": grab(r"Mã CK:\s*([A-Z0-9]+)"),
            "broker": grab(r"Nguồn báo cáo:\s*(.*?)\s+Loại báo cáo:"),
            "report_type": grab(r"Loại báo cáo:\s*(.*?)\s+Ngày phát hành:"),
            "date": grab(r"Ngày phát hành:\s*(\d{2}/\d{2}/\d{4})"),
            "public_summary": summary,
            "pdf_url": pdfs[0] if pdfs else None,
            "pdf_urls_found": pdfs,
            "note": (None if pdfs else
                     "HTML CafeF không chứa URL PDF; chỉ có metadata/tóm tắt.")}


def list_company_documents(listing_url):
    """Liệt kê tài liệu Liferay (UUID + tiêu đề gần nhất) từ trang công bố."""
    _, _, body = fetch(listing_url)
    s = body.decode("utf-8", "ignore")
    origin = "{0.scheme}://{0.netloc}".format(urllib.parse.urlparse(listing_url))
    docs, seen = [], set()
    for m in re.finditer(r'href="([^"]*document_library/get_file\?uuid=([0-9a-f-]+)[^"]*)"',
                         s, re.I):
        uuid = m.group(2)
        if uuid in seen:
            continue
        seen.add(uuid)
        url = html.unescape(m.group(1))
        if url.startswith("/"):
            url = origin + url
        context = strip_html(s[max(0, m.start() - 600):m.start()])[-200:]
        docs.append({"uuid": uuid, "url": url, "context": context})
    return docs


def download_pdf(url, outdir, name, reuse=True):
    path = os.path.join(outdir, name)
    if reuse and os.path.exists(path) and open(path, "rb").read(4) == b"%PDF":
        return {"url": url, "path": path, "cached": True, **pdf_info(path)}
    _, headers, body = fetch(url, timeout=60)
    if not body.startswith(b"%PDF"):
        raise NotPdf(url, len(body), headers.get("Content-Type"))
    path = _save_pdf(body, outdir, name, url)
    return {"url": url, "path": path, "cached": False, **pdf_info(path)}


def catalog(outdir, entries, name="danh-muc.json"):
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, name)
    json.dump(entries, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return path


# ---------- Bộ báo cáo thống nhất: doanh nghiệp + ngành ----------

def _slug(text, fallback="bao-cao"):
    s = re.sub(r"[^A-Za-z0-9]+", "-", str(text or "")).strip("-")
    return s[:80] or fallback


def normalize_item(raw, subject):
    """Chuẩn hóa một dòng discovery JSON về schema manifest."""
    kind = raw.get("kind") or ("sector_analysis" if subject["type"] == "sector"
                               else "company_analysis")
    if kind not in KINDS:
        raise ValueError(f"kind không hợp lệ: {kind!r} (chọn trong {list(KINDS)})")
    return {
        "source": raw.get("source"),
        "kind": kind, "kind_label": KINDS[kind],
        "ticker": raw.get("ticker") or (subject["value"] if subject["type"] == "ticker" else None),
        "sector": raw.get("sector") or (subject["value"] if subject["type"] == "sector" else None),
        "broker": raw.get("broker"),
        "date": raw.get("date"),          # ngày gốc của báo cáo, không phải ngày đăng lại
        "title": raw.get("title"),
        "url": raw.get("url"),
        "id": str(raw["id"]) if raw.get("id") is not None else None,
        "pdf_url": raw.get("pdf_url"),
        "name": raw.get("name"),
        "local_path": raw.get("local_path"),
        "path": None, "text_path": None,
        "pages": None, "text_chars": None, "scanned": None,
        "sha256": None, "bytes": None, "cached": None,
        "access_level": "seen_not_retrieved",
        "access_label": ACCESS["seen_not_retrieved"],
        "duplicate_of": None, "note": raw.get("note"),
    }


def _set_access(entry, level, note=None):
    entry["access_level"] = level
    entry["access_label"] = ACCESS[level]
    if note:
        entry["note"] = note


def _attach_pdf(entry, got, pdf_dir):
    entry.update({k: got.get(k) for k in
                  ("path", "pages", "text_chars", "scanned", "sha256", "bytes", "cached")})
    if got.get("url") and not entry.get("pdf_url"):
        entry["pdf_url"] = got["url"]
    try:
        entry["text_path"] = extract_text(entry["path"])
    except Exception as e:
        entry["note"] = f"Đã tải PDF nhưng trích text lỗi: {e}"
    _set_access(entry, "full_text",
                "PDF quét: cần đọc hình/OCR." if entry.get("scanned") else entry.get("note"))


def process_item(entry, pdf_dir, blocked_hosts):
    """Tải một báo cáo theo nguồn; lỗi ghi vào entry, không làm sập cả bộ."""
    url = entry.get("pdf_url") or entry.get("url") or ""
    host = urllib.parse.urlparse(url).netloc
    if host and host in blocked_hosts:
        _set_access(entry, "locked",
                    f"Host {host} đã trả 401/403/429 trong lần chạy này; dừng nguồn, không lách.")
        return entry
    try:
        src = (entry.get("source") or "").lower()
        if entry.get("local_path"):
            lp = entry["local_path"]
            if lp.lower().endswith(".pdf"):
                got = {"path": lp, "cached": True, **pdf_info(lp)}
                _attach_pdf(entry, got, pdf_dir)
            else:  # BCTC số liệu đã chuẩn hóa (data.json từ collect.py)
                entry["path"] = lp
                entry["bytes"] = os.path.getsize(lp)
                entry["sha256"] = sha256_file(lp)
                entry["cached"] = True
                _set_access(entry, "full_text",
                            entry.get("note") or
                            "BCTC số liệu Vietcap IQ + CafeF đối chiếu (collect.py), "
                            "không thay BCTC gốc PDF/thuyết minh.")
        elif src == "vietstock" or "vietstock.vn" in url or (entry.get("id") and not url):
            entry["source"] = entry.get("source") or "Vietstock"
            if entry.get("pdf_url") and "downloadedoc" not in entry["pdf_url"]:
                # PDF tài liệu/BCTC gốc dạng /downloadfile/... không có ID báo cáo
                name = entry.get("name") or _slug(entry.get("title")) + ".pdf"
                _attach_pdf(entry, download_pdf(entry["pdf_url"], pdf_dir, name), pdf_dir)
            else:
                got = download_vietstock(entry.get("id") or url, pdf_dir,
                                         name=entry.get("name"))
                entry["id"] = got["id"]
                _attach_pdf(entry, got, pdf_dir)
        elif src == "cafef" or "cafef.vn" in url:
            entry["source"] = entry.get("source") or "CafeF"
            if entry.get("pdf_url"):
                name = entry.get("name") or _slug(entry.get("title")) + ".pdf"
                _attach_pdf(entry, download_pdf(entry["pdf_url"], pdf_dir, name), pdf_dir)
            else:
                meta = cafef_report(entry["url"])
                for k in ("title", "broker", "date", "ticker"):
                    entry[k] = entry.get(k) or meta.get(k)
                entry["public_summary"] = meta.get("public_summary")
                entry["pdf_url"] = meta.get("pdf_url")
                if meta.get("pdf_url"):
                    name = entry.get("name") or _slug(entry.get("title")) + ".pdf"
                    _attach_pdf(entry, download_pdf(meta["pdf_url"], pdf_dir, name), pdf_dir)
                elif meta.get("public_summary"):
                    _set_access(entry, "public_summary", meta.get("note"))
                else:
                    _set_access(entry, "seen_not_retrieved", meta.get("note"))
        elif src == "vietcap" or "vietcap.com.vn" in url:
            entry["source"] = entry.get("source") or "Vietcap"
            target = entry.get("pdf_url") or entry.get("url")
            name = entry.get("name") or _slug(entry.get("title"), "vietcap") + ".pdf"
            try:
                _attach_pdf(entry, download_pdf(target, pdf_dir, name), pdf_dir)
            except NotPdf as e:
                _set_access(entry, "seen_not_retrieved",
                            f"Script tải về {e.nbytes} byte không phải PDF (vỏ ứng dụng/"
                            "phiên trình duyệt). Cần mở bằng trình duyệt hoặc phiên "
                            "đăng nhập hợp lệ; không lách khóa.")
        elif url:
            name = entry.get("name") or _slug(entry.get("title")) + ".pdf"
            _attach_pdf(entry, download_pdf(url, pdf_dir, name), pdf_dir)
        else:
            _set_access(entry, "seen_not_retrieved",
                        "Thiếu id/url/pdf_url/local_path trong discovery JSON.")
    except Blocked as e:
        if host:
            blocked_hosts.add(host)
        _set_access(entry, "locked", str(e))
    except NotPdf as e:
        _set_access(entry, "seen_not_retrieved",
                    f"Không trả PDF ({e.nbytes} byte); cần trình duyệt/phiên hợp lệ, không lách.")
    except urllib.error.HTTPError as e:
        _set_access(entry, "seen_not_retrieved",
                    f"HTTP {e.code} khi tải {url}."
                    + (f" {entry['note']}" if entry.get("note") else
                       " Đường thay thế hợp lệ: trình duyệt mở trang tài liệu "
                       "Vietstock/CafeF/doanh nghiệp, phát hiện URL thật rồi nạp lại "
                       "discovery JSON."))
    except Exception as e:
        _set_access(entry, "seen_not_retrieved", f"{type(e).__name__}: {e}")
    return entry


def load_discovery(path):
    data = json.load(open(path, encoding="utf-8"))
    if isinstance(data, dict):
        return data.get("items") or []
    return data


def run_bundle(subject, items, outdir, discover_search=False):
    os.makedirs(outdir, exist_ok=True)
    pdf_dir = os.path.join(outdir, "source-pdfs")
    os.makedirs(pdf_dir, exist_ok=True)
    search_status = None
    if discover_search:
        try:
            search_status = search_vietstock(subject["value"])
            known = {str(i.get("id")) for i in items}
            for rid in search_status.get("ids", []):
                if rid not in known:
                    items.append({"source": "Vietstock", "id": rid})
        except Blocked as e:
            search_status = {"ok": False, "status": "locked", "ids": [], "note": str(e)}
    entries, blocked_hosts, seen_hash = [], set(), {}
    for raw in items:
        entry = process_item(normalize_item(raw, subject), pdf_dir, blocked_hosts)
        if entry.get("sha256"):
            if entry["sha256"] in seen_hash:
                first = seen_hash[entry["sha256"]]
                entry["duplicate_of"] = {"path": first["path"], "url": first["url"],
                                         "source": first["source"]}
                entry["note"] = ((entry.get("note") + " ") if entry.get("note") else "") + \
                    "Trùng nội dung (cùng sha256) với bản đã có trong bộ."
            else:
                seen_hash[entry["sha256"]] = entry
        entries.append(entry)
    summary = {lvl: sum(1 for e in entries if e["access_level"] == lvl) for lvl in ACCESS}
    summary["total"] = len(entries)
    summary["duplicates"] = sum(1 for e in entries if e["duplicate_of"])
    summary["unique_full_text"] = summary["full_text"] - summary["duplicates"]
    summary["by_kind"] = {k: sum(1 for e in entries if e["kind"] == k) for k in KINDS}
    summary["by_kind_full_text"] = {
        k: sum(1 for e in entries if e["kind"] == k and e["access_level"] == "full_text")
        for k in KINDS}
    manifest = {
        "generated_at": datetime.now(VN).isoformat(timespec="seconds"),
        "subject": subject,
        "search_vietstock": search_status,
        "summary": summary,
        "entries": entries,
    }
    path = os.path.join(outdir, "manifest.json")
    json.dump(manifest, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return path, manifest


def discovery_template(subject):
    return {
        "_huong_dan": ("Hai bộ bắt buộc: (1) báo cáo phân tích/research, "
                       "(2) BCTC gốc PDF/BCTN + BCTC số liệu collect.py (local_path data.json). "
                       "Ngành: research ngành + BCTC các doanh nghiệp tiêu biểu "
                       "(representative_tickers). Agent/trình duyệt phát hiện ID/URL rồi "
                       "thêm vào items. kind: company_analysis|sector_analysis|"
                       "financial_statement|annual_report|other. date = ngày gốc báo cáo. "
                       "Vietstock chỉ cần id; CafeF cần url trang report (pdf_url nếu biết); "
                       "Vietcap cần url bài + pdf_url proxy nếu thấy trên trình duyệt."),
        "representative_tickers": [],
        "subject": subject,
        "items": [],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("vietstock", help="tải PDF theo ID hoặc URL")
    a.add_argument("values", nargs="+"); a.add_argument("--out", required=True)
    a = sub.add_parser("search-vietstock", help="thử tìm kiếm (endpoint đang trả rỗng)")
    a.add_argument("keyword")
    a = sub.add_parser("cafef", help="metadata + URL PDF nếu HTML chứa")
    a.add_argument("urls", nargs="+")
    a = sub.add_parser("company-docs", help="liệt kê tài liệu trang công bố Liferay")
    a.add_argument("url")
    a = sub.add_parser("pdf", help="tải một PDF công khai")
    a.add_argument("url"); a.add_argument("--out", required=True); a.add_argument("--name", required=True)
    a = sub.add_parser("info", help="số trang, quét hay không, sha256")
    a.add_argument("paths", nargs="+")
    a = sub.add_parser("bundle", help="tải cả bộ báo cáo doanh nghiệp/ngành + manifest")
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--ticker", help="mã cổ phiếu, ví dụ MWG")
    g.add_argument("--sector", help="từ khóa ngành, ví dụ 'bán lẻ'")
    a.add_argument("--input", help="file discovery JSON (items: id/url/pdf_url...)")
    a.add_argument("--vietstock", nargs="*", default=[], help="ID/URL Vietstock bổ sung")
    a.add_argument("--cafef", nargs="*", default=[], help="URL trang report CafeF bổ sung")
    a.add_argument("--vietcap", nargs="*", default=[], help="URL bài/PDF Vietcap bổ sung")
    a.add_argument("--kind", choices=list(KINDS), help="loại mặc định cho mục bổ sung CLI")
    a.add_argument("--discover-search", action="store_true",
                   help="thử endpoint tìm kiếm Vietstock (đang trả rỗng, báo trung thực)")
    a.add_argument("--out", required=True)
    a = sub.add_parser("template", help="tạo file discovery JSON trống để nạp ID/URL")
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--ticker"); g.add_argument("--sector")
    a.add_argument("--out", required=True, help="đường dẫn file JSON sẽ tạo")
    args = p.parse_args()
    try:
        if args.cmd == "vietstock":
            out = [download_vietstock(v, args.out) for v in args.values]
        elif args.cmd == "search-vietstock":
            out = search_vietstock(args.keyword)
        elif args.cmd == "cafef":
            out = [cafef_report(u) for u in args.urls]
        elif args.cmd == "company-docs":
            out = list_company_documents(args.url)
        elif args.cmd == "pdf":
            out = download_pdf(args.url, args.out, args.name)
        elif args.cmd == "info":
            out = [{"path": x, **pdf_info(x)} for x in args.paths]
        elif args.cmd == "template":
            subject = ({"type": "ticker", "value": args.ticker.upper()} if args.ticker
                       else {"type": "sector", "value": args.sector})
            os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
            json.dump(discovery_template(subject), open(args.out, "w", encoding="utf-8"),
                      ensure_ascii=False, indent=2)
            out = {"template": args.out, "subject": subject}
        else:  # bundle
            subject = ({"type": "ticker", "value": args.ticker.upper()} if args.ticker
                       else {"type": "sector", "value": args.sector})
            items = load_discovery(args.input) if args.input else []
            kind = args.kind or ("sector_analysis" if args.sector else "company_analysis")
            items += [{"source": "Vietstock", "id": v, "kind": kind} for v in args.vietstock]
            items += [{"source": "CafeF", "url": u, "kind": kind} for u in args.cafef]
            items += [{"source": "Vietcap", "url": u, "kind": kind} for u in args.vietcap]
            path, manifest = run_bundle(subject, items, args.out,
                                        discover_search=args.discover_search)
            out = {"manifest": path, "subject": subject,
                   "summary": manifest["summary"],
                   "search_vietstock": manifest["search_vietstock"]}
    except Blocked as e:
        print(json.dumps({"blocked": str(e)}, ensure_ascii=False)); return 2
    except NotPdf as e:
        print(json.dumps({"not_pdf": str(e), "note": "Cần trình duyệt/phiên hợp lệ; không lách."},
                         ensure_ascii=False)); return 3
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
