"""盤中更新：09:00–09:30 每3分鐘、09:30–10:00 每5分鐘、10:00–13:50 每10分鐘，結果推到 live 分支的 live.json。"""
import json, os, subprocess, tempfile, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import requests
import board, main

MIS = "https://mis.twse.com.tw/stock"

def slots(day):
    at = lambda h, m: day.replace(hour=h, minute=m, second=0, microsecond=0)
    t, out = at(9, 0), []
    while t <= at(13, 50):
        out.append(t)
        t += timedelta(minutes=3 if t < at(9, 30) else 5 if t < at(10, 0) else 10)
    return out

TOP_FETCH = 600     # channels 依前日成交值排序；前 600 檔每輪優先抓
WORKERS = 1         # 同時連線數

def fetch_mis(session, channels, memo=None, budget=150):
    """分批抓即時行情。先抓成交值大的，失敗稍後補抓；仍抓不到的沿用上一次的報價。"""
    memo = {} if memo is None else memo
    quotes, done = memo.setdefault("quotes", {}), memo.setdefault("done", {})
    batches = [tuple(channels[i:i+100]) for i in range(0, len(channels), 100)]
    first = batches[:TOP_FETCH // 100]
    rest = sorted(batches[len(first):], key=lambda b: done.get(b, 0))     # 最久沒更新的先抓
    end, got, left = time.monotonic() + budget, 0, 0
    for group in (first, rest):
        pending = group
        for attempt in range(4):
            def one(batch):
                if time.monotonic() > end:
                    return batch, None
                try:
                    r = session.get(MIS + "/api/getStockInfo.jsp", timeout=8,
                                    params={"ex_ch": "|".join(batch), "json": "1", "delay": "0"})
                    r.raise_for_status()
                    return batch, r.json().get("msgArray", [])
                except (requests.RequestException, ValueError) as e:
                    print("MIS retry", type(e).__name__, flush=True)
                    return batch, None
                finally:
                    time.sleep(2.5)
            failed = []
            with ThreadPoolExecutor(WORKERS) as pool:
                for batch, rows in pool.map(one, pending):
                    if rows is None:
                        failed.append(batch)
                        continue
                    for x in rows:
                        if "c" in x:
                            quotes[x["c"]] = x
                            got += 1
                    done[batch] = time.monotonic()
            pending = failed
            if not pending:
                break
        left += len(pending)
    memo["got"] = got
    print(f"本輪新抓 {got} 檔，{left}/{len(batches)} 批未成功", flush=True)
    return dict(quotes)

def last_price(q, previous):
    """成交價；該瞬間無成交時沿用上一筆，再不行用最佳買價。"""
    for v in (q.get("z"), previous, q.get("pz"), str(q.get("b", "")).split("_")[0]):
        p = board.num(v)
        if p and p > 0:
            return p
    return None

def snapshot(base, prev_q, industry, sub, quotes, seen, today):
    """組出當日資料，名單、排名與距離指標全部用即時價量重算。"""
    day = today.date().isoformat()
    P = max(base)
    prices, today_q = {}, {}
    for c, ref in base[P].items():
        if c not in prev_q:
            continue
        q = quotes.get(c, {})
        fresh = q.get("d") == today.strftime("%Y%m%d")
        p = last_price(q, seen.get(c)) if fresh else None
        if p:
            seen[c] = p
        prices[c] = seen.get(c) or (board.num(q.get("y")) if fresh else None) or ref
        lots = (board.num(q.get("v")) or 0) if fresh else 0
        today_q[c] = (prev_q[c][0], lots * 1000, prev_q[c][2])
    data = board.build({**base, day: prices}, today_q, prev_q, industry, sub, closed=True)
    for r in data["rows"]:          # 漲跌以交易所公告參考價計(除權息日較準)
        y = board.num(quotes.get(r["code"], {}).get("y"))
        if y:
            r["chg"] = round(r["price"] - y, 2)
            r["chgp"] = round(100 * r["chg"] / y, 2)
    return data

def quick_json(url, params):
    """指數走勢圖用：只試一次，失敗就略過，不讓整輪更新卡住。"""
    r = requests.get(url, params=params, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
    r.raise_for_status()
    return r.json()

def publish(data):
    """live 分支只保留最新一筆。"""
    repo, token = os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"]
    with tempfile.TemporaryDirectory() as d:
        with open(f"{d}/live.json", "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        for args in (["init", "-q"], ["add", "live.json"],
                     ["-c", "user.name=github-actions[bot]",
                      "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
                      "commit", "-qm", "live"],
                     ["push", "-qf", f"https://x-access-token:{token}@github.com/{repo}.git", "HEAD:live"]):
            if subprocess.run(["git", "-C", d, *args], capture_output=True).returncode:
                raise RuntimeError(f"git {args[0]} 失敗")     # 不印出含權杖的內容

def run():
    now = datetime.now(main.TZ)
    manual = os.environ.get("EVENT") == "workflow_dispatch"
    plan = slots(now)
    test = manual and (now.weekday() > 4 or not plan[0] - timedelta(minutes=45) <= now <= plan[-1])     # 盤外手動執行＝測試一次
    if not test and (now.weekday() > 4 or now > plan[-1] + timedelta(minutes=10)):
        print("非盤中時段，結束")
        return
    if not manual and board.is_closed(now.date(), main.get_json):
        print("今日休市，結束")
        return
    main.BUDGET = 20 * 60
    cache, _ = main.update_cache()
    today = datetime.now(main.TZ)
    base = {k: v for k, v in cache.items() if v and k < today.date().isoformat()}
    P = max(base)
    print("前一交易日", P, flush=True)
    prev_q = board.day_quotes(main.get_json, time.sleep, P)
    industry, sub = board.industries(main.get_json), board.sub_industries()
    channels = [f"{'tse' if m == '市' else 'otc'}_{c}.tw" for c, (_, _, m) in prev_q.items() if c in base[P]]
    value = lambda ch: (lambda c: base[P][c] * prev_q[c][1])(ch.split("_")[1][:-3])
    channels.sort(key=value, reverse=True)
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0"
    def visit():               # 取得(或更新)網站 cookie；失敗不中斷
        try:
            session.get(MIS + "/index.jsp", timeout=20)
        except requests.RequestException as e:
            print("MIS 首頁連線失敗", type(e).__name__, flush=True)
    visit()
    seen, memo = {}, {}

    def once():
        now = datetime.now(main.TZ)
        quotes = fetch_mis(session, channels, memo, budget=120 if now < plan[0] + timedelta(minutes=30) else 150)
        if memo["got"] < min(len(channels), TOP_FETCH) * 0.5:       # 幾乎沒抓到新資料：不以舊資料冒充最新
            print(f"{now:%H:%M} 新資料不足，本次不發布", flush=True)
            return False
        dates = [q.get("d") for q in quotes.values()]
        fresh = dates.count(now.strftime("%Y%m%d"))
        print(f"{now:%H:%M} 取得 {len(quotes)}/{len(channels)} 檔，今日 {fresh} 檔", flush=True)
        day = now
        if test and dates:
            day = datetime.strptime(max(x for x in dates if x), "%Y%m%d").replace(tzinfo=main.TZ)
            if day.date().isoformat() <= P:      # 休市日測試：資料已是收盤版
                print("測試成功：即時行情可連線")
                return True
        elif fresh < min(len(channels), TOP_FETCH) * 0.8:
            return False
        data = snapshot(base, prev_q, industry, sub, quotes, seen, day)
        data["time"] = f"{now:%H:%M}"
        data["cards"] = board.index_cards(board.get_text, quick_json)
        publish(data)
        print("已發布", len(data["rows"]), "檔", flush=True)
        return True

    if test:
        if not once():
            raise SystemExit("測試失敗：抓不到即時行情")
        return
    past = [t for t in plan if t <= datetime.now(main.TZ)]
    pending = past[-1:] + [t for t in plan if t > datetime.now(main.TZ)]
    # 分兩段接力(單一工作最長6小時)：PART_END 之前、PART_START 之後
    clock = lambda t: f"{t:%H:%M}"
    pending = [t for t in pending if os.environ.get("PART_START", "00:00") <= clock(t) < os.environ.get("PART_END", "24:00")]
    ok = 0
    for t in pending:
        later = [x for x in pending if t < x <= datetime.now(main.TZ)]
        if later:                      # 上一輪超時：跳過已過期的時間點
            continue
        wait = (t - datetime.now(main.TZ)).total_seconds()
        time.sleep(max(0, wait))
        if wait > 600:
            visit()
        try:
            ok += once()
        except Exception as e:
            print("本次更新失敗：", repr(e), flush=True)
        seen_today = any(q.get("d") == datetime.now(main.TZ).strftime("%Y%m%d")
                         for q in memo.get("quotes", {}).values())
        if (not ok and not seen_today and len(memo.get("quotes", {})) >= len(channels) * 0.3
                and datetime.now(main.TZ) >= plan[0] + timedelta(minutes=30)):
            print("09:30 後仍無今日行情（休市或連線失敗），結束")
            return

if __name__ == "__main__":
    run()
