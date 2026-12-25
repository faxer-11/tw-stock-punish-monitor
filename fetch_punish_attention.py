import json
import os
import re
import urllib.request
from datetime import datetime, timedelta

DATA_FILE = "data.json"
INDUSTRY_CACHE_FILE = "industry_map.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
}

# 常見產業關鍵字備援（當代號尚未列入 industry_map.json 時使用）
KEYWORD_INDUSTRY = [
    ("半導體", "半導體業"),
    ("IC", "半導體業"),
    ("光電", "光電業"),
    ("面板", "光電業"),
    ("生技", "生技醫療"),
    ("藥", "生技醫療"),
    ("網通", "通信網路"),
    ("電信", "通信網路"),
    ("資服", "資訊服務"),
    ("雲端", "數位雲端"),
    ("電腦", "電腦及週邊"),
    ("機電", "電機機械"),
]


def fetch_json(url: str, timeout: int = 20):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="ignore").strip()
        if not raw.startswith("{") and not raw.startswith("["):
            raise ValueError("回傳非 JSON 格式")
        return json.loads(raw)


def load_json_or_default(path: str, default):
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return default


def save_json(path: str, payload):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def refresh_industry_map() -> dict:
    """建立並增量更新上市/上櫃股票代號 -> 官方產業別快取。"""
    mapping = load_json_or_default(INDUSTRY_CACHE_FILE, {})

    # 1. TWSE 上市公司基本資料 (OpenAPI)
    try:
        rows = fetch_json("https://openapi.twse.com.tw/v1/opendata/t187ap03_L")
        for r in rows:
            code = str(r.get("公司代號", "")).strip()
            ind = str(r.get("產業別", "")).strip()
            if code and ind:
                mapping[code] = ind
    except Exception as e:
        print(f"[WARN] TWSE 產業別快取更新略過: {e}")

    # 2. TPEx 上櫃公司基本資料 (OpenAPI)
    try:
        rows = fetch_json("https://www.tpex.org.tw/openapi/v1/mops_t187ap03_O")
        for r in rows:
            code = str(r.get("SecuritiesCompanyCode", r.get("公司代號", ""))).strip()
            ind = str(r.get("Industry", r.get("產業別", ""))).strip()
            if code and ind:
                mapping[code] = ind
    except Exception as e:
        print(f"[WARN] TPEx 產業別快取更新略過: {e}")

    if mapping:
        save_json(INDUSTRY_CACHE_FILE, mapping)
    return mapping


def resolve_industry(code: str, name_or_text: str, mapping: dict) -> str:
    code = str(code).strip()
    if code in mapping and mapping[code]:
        return mapping[code]
    for kw, sector in KEYWORD_INDUSTRY:
        if kw.lower() in name_or_text.lower():
            return sector
    return "其他"


def classify_direction(text: str) -> str:
    if any(k in text for k in ["下跌", "跌幅", "偏跌", "連續降低"]):
        return "down"
    if any(k in text for k in ["上漲", "漲幅", "偏漲", "累積收盤價漲幅"]):
        return "up"
    return "other"


def extract_code(row_text: str) -> str:
    m = re.search(r"\b(\d{4}[A-Z]?)\b", row_text)
    return m.group(1) if m else ""


def fetch_twse_attention(ymd: str) -> list:
    items = []
    endpoints = [
        f"https://www.twse.com.tw/rwd/zh/announcement/notice?startDate={ymd}&endDate={ymd}&response=json",
    ]
    for url in endpoints:
        try:
            res = fetch_json(url)
            if res.get("stat") == "OK":
                for r in res.get("data", []):
                    text = " ".join(str(x) for x in r)
                    code = str(r[1]).strip() if len(r) > 1 else extract_code(text)
                    items.append({"market": "TWSE", "code": code, "text": text})
        except Exception as e:
            print(f"[WARN] TWSE 注意股抓取失敗: {e}")
    return items


def fetch_tpex_attention(roc_ymd: str) -> list:
    items = []
    endpoints = [
        "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes",
        f"https://www.tpex.org.tw/web/stock/aftertrading/ attentions/attn_result.php?l=zh-tw&d={roc_ymd}",
    ]
    # 優先嘗試 TPEx 公布注意有價證券資訊端點
    try:
        res = fetch_json("https://www.tpex.org.tw/openapi/v1/mops_t187ap03_O")
        _ = res  # 確認連線正常
    except Exception:
        pass

    try:
        res = fetch_json(f"https://www.tpex.org.tw/web/stock/aftertrading/notice/notice_result.php?l=zh-tw&d={roc_ymd}&o=json")
        for r in res.get("aaData", []):
            text = " ".join(str(x) for x in r)
            code = str(r[1]).strip() if len(r) > 1 else extract_code(text)
            items.append({"market": "TPEx", "code": code, "text": text})
    except Exception as e:
        print(f"[WARN] TPEx 注意股抓取略過: {e}")
    return items


def fetch_punish_items(ymd: str, roc_ymd: str) -> list:
    """抓取當日上市＋上櫃處置股清單。"""
    punish_items = []

    # TWSE 處置有價證券公告
    try:
        res = fetch_json(f"https://www.twse.com.tw/rwd/zh/announcement/punish?startDate={ymd}&endDate={ymd}&response=json")
        if res.get("stat") == "OK":
            for r in res.get("data", []):
                text = " ".join(str(x) for x in r)
                code = str(r[2]).strip() if len(r) > 2 else extract_code(text)
                punish_items.append({"market": "TWSE", "code": code, "text": text})
    except Exception as e:
        print(f"[WARN] TWSE 處置股抓取略過: {e}")

    # TPEx 處置有價證券公告
    try:
        res = fetch_json(f"https://www.tpex.org.tw/web/stock/aftertrading/punish/punish_result.php?l=zh-tw&d={roc_ymd}&o=json")
        for r in res.get("aaData", []):
            text = " ".join(str(x) for x in r)
            code = str(r[2]).strip() if len(r) > 2 else extract_code(text)
            punish_items.append({"market": "TPEx", "code": code, "text": text})
    except Exception as e:
        print(f"[WARN] TPEx 處置股抓取略過: {e}")

    return punish_items


def get_week_label(dt: datetime) -> str:
    monday = dt - timedelta(days=dt.weekday())
    friday = monday + timedelta(days=4)
    return f"{monday.strftime('%m/%d')}~{friday.strftime('%m/%d')}"


def upsert_sector_matrix(matrix: list, dates: list, date_idx: int, sector: str):
    target = next((x for x in matrix if x["name"] == sector), None)
    if target is None:
        target = {"name": sector, "counts": [0] * len(dates), "total": 0}
        matrix.append(target)
    while len(target["counts"]) < len(dates):
        target["counts"].append(0)
    target["counts"][date_idx] += 1
    target["total"] = sum(target["counts"])


def main():
    if not os.path.exists(DATA_FILE):
        print("找不到 data.json，請先建立初始檔案。")
        return

    data = load_json_or_default(DATA_FILE, {})
    industry_map = refresh_industry_map()

    now_tw = datetime.utcnow() + timedelta(hours=8)
    ymd = now_tw.strftime("%Y%m%d")
    roc_ymd = f"{now_tw.year - 1911}/{now_tw.month:02d}/{now_tw.day:02d}"
    mmdd = now_tw.strftime("%m/%d")
    iso_date = now_tw.strftime("%Y-%m-%d")

    # 1. 上市＋上櫃注意股彙總
    attn_items = fetch_twse_attention(ymd) + fetch_tpex_attention(roc_ymd)
    up_cnt = down_cnt = other_cnt = 0
    for item in attn_items:
        cat = classify_direction(item["text"])
        if cat == "up":
            up_cnt += 1
        elif cat == "down":
            down_cnt += 1
        else:
            other_cnt += 1

    daily = data.get("dailyAttention", [])
    total_attn = up_cnt + down_cnt + other_cnt
    if total_attn > 0:
        entry = {
            "date": mmdd,
            "up": up_cnt,
            "down": down_cnt,
            "other": other_cnt,
            "total": total_attn,
            "ma5": 0.0,
        }
        idx = next((i for i, d in enumerate(daily) if d["date"] == mmdd), None)
        if idx is not None:
            daily[idx] = entry
        else:
            daily.append(entry)

        for i in range(len(daily)):
            win = daily[max(0, i - 4) : i + 1]
            daily[i]["ma5"] = round(sum(x["total"] for x in win) / len(win), 1)
        data["dailyAttention"] = daily

    # 2. 上市＋上櫃處置股與官方產業別歸類
    punish_items = fetch_punish_items(ymd, roc_ymd)
    if punish_items:
        week_label = get_week_label(now_tw)
        weekly = data.get("weeklyPunish", [])
        w_entry = next((w for w in weekly if w["week"] == week_label), None)
        if w_entry is None:
            w_entry = {"week": week_label, "up": 0, "down": 0, "other": 0, "total": 0}
            weekly.append(w_entry)

        heatmap_dates = data.get("heatmapDates", [])
        if mmdd not in heatmap_dates:
            heatmap_dates.append(mmdd)
            for grp_key in ("sectorUp", "sectorDown"):
                for grp in data.get(grp_key, []):
                    grp["counts"].append(0)
        date_idx = heatmap_dates.index(mmdd)

        sector_up = data.get("sectorUp", [])
        sector_down = data.get("sectorDown", [])

        for p in punish_items:
            direction = classify_direction(p["text"])
            sector = resolve_industry(p["code"], p["text"], industry_map)

            if direction == "up":
                w_entry["up"] += 1
                upsert_sector_matrix(sector_up, heatmap_dates, date_idx, sector)
            elif direction == "down":
                w_entry["down"] += 1
                upsert_sector_matrix(sector_down, heatmap_dates, date_idx, sector)
            else:
                w_entry["other"] += 1
            w_entry["total"] = w_entry["up"] + w_entry["down"] + w_entry["other"]

        sector_up.sort(key=lambda x: x["total"], reverse=True)
        sector_down.sort(key=lambda x: x["total"], reverse=True)

        data["weeklyPunish"] = weekly
        data["heatmapDates"] = heatmap_dates
        data["sectorUp"] = sector_up
        data["sectorDown"] = sector_down

    if total_attn > 0 or punish_items:
        data["updatedAt"] = iso_date
        save_json(DATA_FILE, data)
        print(f"已更新 {iso_date}：注意股 {total_attn} 檔、處置股 {len(punish_items)} 檔")
    else:
        print(f"{iso_date} 無新增上市櫃注意/處置資料（非交易日或尚未公告）。")


if __name__ == "__main__":
    main()