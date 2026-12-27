"""台股戰情室(收盤版)：抓上市(TWSE)+上櫃(TPEx)收盤價後產生網頁。"""
import gzip, json, os, re, sys, time
from datetime import datetime, timedelta, timezone
import requests
import board

CACHE = "data/closes.json.gz"
NEED = 130          # 周布林需20週，保留餘裕
BUDGET = 65 * 60    # 單次最多抓 65 分鐘，沒抓完下次接續
TZ = timezone(timedelta(hours=8))
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0 (daily breadth tracker)"

def get_json(url, params):
    for wait in (30, 120, 300, 600, None):   # 被限流時逐步拉長等待
        try:
            r = S.get(url, params=params, timeout=30)
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as e:
            print("retry", url, e, flush=True)
            if wait is None:
                break
            time.sleep(wait)
    raise RuntimeError(f"抓取失敗: {url} {params}")

def parse(payload, code_key, close_key):
    """依欄位名稱找出個股表格，只留普通股（4碼、非0開頭、非91存託憑證）。"""
    out = {}
    for t in payload.get("tables") or []:
        f = [str(x).strip() for x in t.get("fields") or []]
        if code_key not in f or close_key not in f:
            continue
        c, p = f.index(code_key), f.index(close_key)
        for row in t.get("data") or []:
            code = str(row[c]).strip()
            if not re.fullmatch(r"[1-9]\d{3}", code) or code.startswith("91"):
                continue
            try:
                price = float(str(row[p]).replace(",", ""))
            except ValueError:
                continue    # 無成交：不補值
            if price > 0:
                out[code] = price
    return out

def fetch_day(d):
    tw = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
                  {"date": d.strftime("%Y%m%d"), "type": "ALLBUT0999", "response": "json"})
    time.sleep(6)
    otc = get_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes",
                   {"date": d.strftime("%Y/%m/%d"), "response": "json"})
    time.sleep(6)
    a = parse(tw, "證券代號", "收盤價") if str(tw.get("date", "")) == d.strftime("%Y%m%d") else {}
    # 櫃買回傳日期須與查詢日一致，避免拿到別天資料
    od = str(otc.get("date", "")).replace("/", "")
    ok = od in (d.strftime("%Y%m%d"), f"{d.year-1911}{d:%m%d}")
    b = parse(otc, "代號", "收盤") if ok else {}
    return a, b

def update_cache():
    cache = {}
    if os.path.exists(CACHE):
        with gzip.open(CACHE, "rt", encoding="utf-8") as f:
            cache = json.load(f)
    now = datetime.now(TZ)
    d = now.date() if now.hour >= 14 else now.date() - timedelta(1)
    today, have, partial = now.date(), 0, []
    start = time.monotonic()
    try:
        while have < NEED and (today - d).days < 700:
            k = d.isoformat()
            if d.weekday() < 5 or k in cache:
                if k not in cache:
                    if time.monotonic() - start > BUDGET:
                        print("本次時間用完，已存檔，下次接續")
                        break
                    try:
                        a, b = fetch_day(d)
                    except RuntimeError as e:
                        print(e, "\n交易所暫時拒絕連線，已存檔，下次接續")
                        break
                    print(k, "上市", len(a), "上櫃", len(b), flush=True)
                    if len(a) > 500 and len(b) > 400:
                        cache[k] = {**a, **b}
                    elif not a and not b:
                        if (today - d).days > 7:
                            cache[k] = {}          # 休市
                    else:
                        partial.append(k)          # 只到一個市場：不採用
                if cache.get(k):
                    have += 1
            d -= timedelta(1)
    finally:
        os.makedirs("data", exist_ok=True)
        with gzip.open(CACHE, "wt", encoding="utf-8") as f:
            json.dump(cache, f, separators=(",", ":"))
    return cache, partial

if __name__ == "__main__":
    cache, partial = update_cache()
    board.render(cache, get_json, time.sleep, f"{datetime.now(TZ):%Y-%m-%d %H:%M}", closed=True)
    if not os.path.exists("site/index.html"):
        sys.exit("歷史資料還不到20週：請稍後再按一次 Run workflow")
    print("完成")
    if partial:
        print("注意，以下日期只取得單一市場，未採用：", partial)
