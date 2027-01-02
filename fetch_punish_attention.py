"""台股注意股／處置股抓取（上市＋上櫃）。

- REBUILD_FROM（預設 2027-01-04）以前的資料視為已核對，不會被覆寫。
- 之後的資料每次用官方公告整段重算，漏跑的日子會自動補回。
- 任一官方來源失敗或欄位格式改變，整次不寫檔（避免寫入半套資料）。
- `--dry-run`：只印出與現有 data.json 的差異，不寫檔。
"""
import json
import os
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

DATA_FILE = "data.json"
INDUSTRY_CACHE_FILE = "industry_map.json"
DEFAULT_REBUILD_FROM = "2027-01-04"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
}

TWSE = "https://www.twse.com.tw/rwd/zh/announcement/{kind}?startDate={s}&endDate={e}&response=json"
TPEX = "https://www.tpex.org.tw/www/zh-tw/bulletin/{kind}?startDate={s}&endDate={e}&response=json"

INDUSTRY_NAMES = {
    "01": "水泥工業", "02": "食品工業", "03": "塑膠工業", "04": "紡織纖維", "05": "電機機械",
    "06": "電器電纜", "08": "玻璃陶瓷", "09": "造紙工業", "10": "鋼鐵工業", "11": "橡膠工業",
    "12": "汽車工業", "14": "建材營造", "15": "航運業", "16": "觀光餐旅", "17": "金融保險",
    "18": "貿易百貨", "19": "綜合", "20": "其他", "21": "化學工業", "22": "生技醫療",
    "23": "油電燃氣", "24": "半導體業", "25": "電腦及週邊", "26": "光電業", "27": "通信網路",
    "28": "電子零組件", "29": "電子通路", "30": "資訊服務", "31": "其他電子", "32": "文化創意",
    "33": "農業科技", "34": "電子商務", "35": "綠能環保", "36": "數位雲端", "37": "運動休閒",
    "38": "居家生活", "80": "管理股票", "91": "存託憑證",
}


def fetch_json(url, retries=3):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8-sig"))
        except Exception as e:
            if attempt == retries - 1:
                raise RuntimeError(f"抓取失敗 {url}: {e}") from e
            time.sleep(5)


def load_json(path, default):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path, payload):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def clean(value):
    return re.sub(r"<[^>]+>", "", str(value)).strip()


def parse_date(text):
    """支援民國(115/12/31、115.12.31、1151231)與西元格式。"""
    m = re.search(r"(\d{2,4})\s*[/.\-年]\s*(\d{1,2})\s*[/.\-月]\s*(\d{1,2})", text) \
        or re.search(r"(?<!\d)(\d{3,4})(\d{2})(\d{2})(?!\d)", text)
    if not m:
        raise ValueError(f"無法解析日期：{text!r}")
    y, mo, d = map(int, m.groups())
    return date(y + 1911 if y < 1911 else y, mo, d)


def table_rows(res, columns, url):
    """依欄位名稱取值。columns = {key: (可接受的欄名關鍵字, ...)}"""
    table = res
    if res.get("tables"):
        table = res["tables"][0]
    fields, data = table.get("fields"), table.get("data")
    if not data:
        stat = str(res.get("stat", ""))
        if stat.lower() == "ok" or "沒有符合" in stat:
            return []
        raise RuntimeError(f"回應異常 {url}: {str(res)[:300]}")
    total = table.get("totalCount")
    if total and int(total) > len(data):
        raise RuntimeError(f"資料被分頁截斷（{len(data)}/{total}）：{url}")
    names = [clean(f) for f in fields]
    index = {}
    for key, keywords in columns.items():
        hit = next((i for kw in keywords for i, n in enumerate(names) if kw in n), None)
        if hit is None:
            raise RuntimeError(f"找不到欄位 {keywords}，實際欄位：{names}（{url}）")
        index[key] = hit
    return [{k: clean(row[i]) for k, i in index.items()} for row in data]


def is_stock(code):
    """普通股（4 碼）與 TDR（91 開頭）；排除權證、ETF、可轉債。"""
    return bool(re.fullmatch(r"[1-9]\d{3}|91\d{2,4}", code))


def classify_direction(text):
    # 「漲跌幅／漲跌百分比」是中性詞，必須先移除，否則會被誤判為下跌
    text = text.replace("漲跌", "")
    m = re.search(r"(漲|跌)(幅|價)", text)
    if not m:
        return "other"
    return "up" if m.group(1) == "漲" else "down"


def fetch_range(kind, start, end, columns):
    rows = []
    for market, url in (
        ("TWSE", TWSE.format(kind={"attention": "notice", "disposal": "punish"}[kind],
                             s=f"{start:%Y%m%d}", e=f"{end:%Y%m%d}")),
        ("TPEx", TPEX.format(kind=kind, s=f"{start:%Y/%m/%d}", e=f"{end:%Y/%m/%d}")),
    ):
        got = table_rows(fetch_json(url), columns, url)
        print(f"{market} {kind}: {len(got)} 列")
        rows += got
        time.sleep(3)
    return [r for r in rows if is_stock(r["code"])]


def fetch_attention(start, end):
    """回傳 {(日期, 代號): 方向}；同一檔同一天只算一次。"""
    rows = fetch_range("attention", start, end, {
        "code": ("代號",), "info": ("注意交易資訊", "注意資訊"), "date": ("日期",),
    })
    texts = {}
    for r in rows:
        key = (parse_date(r["date"]), r["code"])
        texts[key] = texts.get(key, "") + " " + r["info"]
    return {k: classify_direction(v) for k, v in texts.items()}


def fetch_disposals(start, end):
    """回傳 {(處置起始日, 代號): 公布日}。"""
    rows = fetch_range("disposal", start, end, {
        "code": ("代號",), "period": ("起迄", "起訖", "起止", "處置期間"),
        "announced": ("公布日期", "公告日期", "日期"),
    })
    out = {}
    for r in rows:
        key = (parse_date(r["period"]), r["code"])  # 起迄欄位的第一個日期＝生效日
        out[key] = min(parse_date(r["announced"]), out.get(key, date.max))
    return out


def disposal_direction(code, announced, attention):
    """處置公告本身沒有漲跌方向，回查公布日前 15 天內最近一次有方向的注意紀錄。"""
    hits = [(d, v) for (d, c), v in attention.items()
            if c == code and v != "other" and announced - timedelta(days=15) <= d <= announced]
    return max(hits)[1] if hits else "other"


def refresh_industry_map():
    mapping = load_json(INDUSTRY_CACHE_FILE, {})
    for url, code_key, ind_key in (
        ("https://openapi.twse.com.tw/v1/opendata/t187ap03_L", "公司代號", "產業別"),
        ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
         "SecuritiesCompanyCode", "SecuritiesIndustryCode"),
    ):
        try:
            for r in fetch_json(url):
                code = str(r.get(code_key, "")).strip()
                ind = str(r.get(ind_key, "")).strip()
                if code and ind:
                    mapping[code] = ind
        except Exception as e:  # 產業別有快取，失敗不中斷
            print(f"[WARN] 產業別更新略過：{e}")
    return mapping


def industry_name(code, mapping):
    if code.startswith("91"):
        return "存託憑證"
    raw = str(mapping.get(code, "")).strip()
    return INDUSTRY_NAMES.get(raw.zfill(2), raw) if raw else "其他"


def column_dates(labels, first):
    """把 MM/DD 標籤還原成完整日期（支援跨年）。"""
    year, prev, out = first.year, first.month, []
    for label in labels:
        month, day = map(int, label.split("/"))
        if month < prev:
            year += 1
        prev = month
        out.append(date(year, month, day))
    return out


def rebuild(data, attention, disposals, mapping, cutoff):
    first = date.fromisoformat(data.get("startDate", "2026-12-01"))
    mmdd = lambda d: f"{d:%m/%d}"

    # ② 每日注意股
    labels = [x["date"] for x in data["dailyAttention"]]
    daily = {d: x for d, x in zip(column_dates(labels, first), data["dailyAttention"])}
    new_days = sorted({d for d, _ in attention if d >= cutoff})
    for d in new_days:
        v = [x for (day, _), x in attention.items() if day == d]
                print("[OTHER]", d, sorted(c for (day, c), x in attention.items() if day == d and x == "other"))
        daily[d] = {"date": mmdd(d), "up": v.count("up"), "down": v.count("down"),
                    "other": v.count("other"), "total": len(v)}
    data["dailyAttention"] = [daily[d] for d in sorted(daily)]
    for i, x in enumerate(data["dailyAttention"]):
        win = data["dailyAttention"][max(0, i - 4): i + 1]
        x["ma5"] = round(sum(y["total"] for y in win) / len(win), 1)

    events = [(start, code, disposal_direction(code, ann, attention))
              for (start, code), ann in disposals.items() if start >= cutoff]

    # ① 每週處置股（依生效日）
    cut_monday = cutoff - timedelta(days=cutoff.weekday())
    old_mondays = column_dates([w["week"].split("~")[0] for w in data["weeklyPunish"]],
                               first - timedelta(days=first.weekday()))
    weekly = {m: w for m, w in zip(old_mondays, data["weeklyPunish"]) if m < cut_monday}
    old_by_monday = dict(zip(old_mondays, data["weeklyPunish"]))
    if cutoff > cut_monday and cut_monday in old_by_monday:
        raise RuntimeError("REBUILD_FROM 必須是星期一")
    for start, _, direction in sorted(events):
        monday = start - timedelta(days=start.weekday())
        w = weekly.setdefault(monday, {
            "week": f"{mmdd(monday)}~{mmdd(monday + timedelta(days=4))}",
            "up": 0, "down": 0, "other": 0, "total": 0})
        w[direction] += 1
        w["total"] += 1
    data["weeklyPunish"] = [weekly[m] for m in sorted(weekly)]

    # ③④ 族群熱力圖
    old_dates = column_dates(data["heatmapDates"], first)
    keep = [i for i, d in enumerate(old_dates) if d < cutoff]
    columns = sorted({old_dates[i] for i in keep} | set(new_days) | {s for s, _, _ in events})
    position = {d: i for i, d in enumerate(columns)}
    for key, direction in (("sectorUp", "up"), ("sectorDown", "down")):
        groups = {}
        for g in data[key]:
            counts = groups[g["name"]] = [0] * len(columns)
            for i in keep:
                counts[position[old_dates[i]]] = g["counts"][i]
        for start, code, d in events:
            if d == direction:
                name = industry_name(code, mapping)
                groups.setdefault(name, [0] * len(columns))[position[start]] += 1
        data[key] = sorted(
            ({"name": n, "counts": c, "total": sum(c)} for n, c in groups.items() if sum(c)),
            key=lambda g: -g["total"])
    data["heatmapDates"] = [mmdd(d) for d in columns]
    if new_days:
        data["updatedAt"] = max(new_days[-1].isoformat(), data["updatedAt"])
    return data


def main():
    dry_run = "--dry-run" in sys.argv
    cutoff = date.fromisoformat(os.environ.get("REBUILD_FROM") or DEFAULT_REBUILD_FROM)
    today = datetime.now(timezone(timedelta(hours=8))).date()
    data = load_json(DATA_FILE, None)
    if data is None:
        sys.exit("找不到 data.json")

    # 往前多抓 30 天：用來判斷處置方向，以及抓到「之前公布、之後才生效」的處置
    since = cutoff - timedelta(days=30)
    attention = fetch_attention(since, today)
    disposals = fetch_disposals(since, today)
    if not attention:
        sys.exit("官方注意股回傳 0 筆，視為異常，不寫入")
    mapping = refresh_industry_map()

    before = json.loads(json.dumps(data))
    after = rebuild(data, attention, disposals, mapping, cutoff)

    for key, id_key in (("weeklyPunish", "week"), ("dailyAttention", "date")):
        old = {x[id_key]: x for x in before[key]}
        for x in after[key]:
            if old.get(x[id_key]) != x:
                print(f"[DIFF] {key} {old.get(x[id_key])} -> {x}")
                    for k in ("sectorUp", "sectorDown"):
        a = {g["name"]: g["counts"] for g in before[k]}
        b = {g["name"]: g["counts"] for g in after[k]}
        print("[熱力圖]", k, {n: (a.get(n), b.get(n)) for n in a.keys() | b.keys() if a.get(n) != b.get(n)})
    if dry_run:
        print("dry-run：未寫入任何檔案")
        return
    save_json(INDUSTRY_CACHE_FILE, mapping)
    save_json(DATA_FILE, after)
    print(f"完成，資料日期 {after['updatedAt']}")


if __name__ == "__main__":
    main()
