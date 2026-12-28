"""台股即時戰情室(收盤版)。名單與距離指標用前一交易日收盤計算，行情用最新交易日。"""
import csv, json, math, os, re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote
import requests

TOP = 300
IND = dict(x.split(":") for x in (
    "01:水泥 02:食品 03:塑膠 04:紡織 05:電機機械 06:電器電纜 08:玻璃陶瓷 09:造紙 10:鋼鐵 11:橡膠 12:汽車 "
    "14:建材營造 15:航運 16:觀光餐旅 17:金融保險 18:貿易百貨 19:綜合 20:其他 21:化學 22:生技醫療 23:油電燃氣 "
    "24:半導體 25:電腦及週邊 26:光電 27:通信網路 28:電子零組件 29:電子通路 30:資訊服務 31:其他電子 32:文化創意 "
    "33:農業科技 34:電子商務 35:綠能環保 36:數位雲端 37:運動休閒 38:居家生活").split())

def num(v):
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None

def quotes(payload, code_key, name_key):
    """回傳 {代碼: (名稱, 成交股數)}。"""
    out = {}
    for t in payload.get("tables") or []:
        f = [str(x).strip() for x in t.get("fields") or []]
        if not {code_key, name_key, "成交股數"} <= set(f):
            continue
        c, n, v = f.index(code_key), f.index(name_key), f.index("成交股數")
        for row in t.get("data") or []:
            vol = num(row[v])
            if vol is not None:
                out[str(row[c]).strip()] = (str(row[n]).strip(), vol)
    return out

def day_quotes(get_json, sleep, d):
    d = date.fromisoformat(d)
    tw = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
                  {"date": d.strftime("%Y%m%d"), "type": "ALLBUT0999", "response": "json"})
    sleep(6)
    otc = get_json("https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes",
                   {"date": d.strftime("%Y/%m/%d"), "response": "json"})
    sleep(6)
    out = {c: (n, v, "市") for c, (n, v) in quotes(tw, "證券代號", "證券名稱").items()}
    out.update({c: (n, v, "櫃") for c, (n, v) in quotes(otc, "代號", "名稱").items()})
    return out

def upper(values):
    """布林上軌：20期均值 + 2倍標準差。"""
    if len(values) < 20 or None in values[-20:]:
        return None
    w = values[-20:]
    m = sum(w) / 20
    return m + 2 * (sum((x - m) ** 2 for x in w) / 20) ** .5

def limits(prev):
    def tick(p):
        return .01 if p < 10 else .05 if p < 50 else .1 if p < 100 else .5 if p < 500 else 1 if p < 1000 else 5
    u, d = prev * 1.1, prev * .9
    return (round(math.floor(u / tick(u) + 1e-6) * tick(u), 2),
            round(math.ceil(d / tick(d) - 1e-6) * tick(d), 2))

def week(d):
    return date.fromisoformat(d).isocalendar()[:2]

def is_closed(day, get_json):
    """週末，或證交所行事曆列為休市的日期(臨時颱風假不在行事曆內)。"""
    if day.weekday() > 4:
        return True
    roc = f"{day.year - 1911}{day:%m%d}"
    try:
        rows = get_json("https://openapi.twse.com.tw/v1/holidaySchedule/holidaySchedule", {})
    except Exception as e:
        print("休市行事曆抓取失敗，視為交易日：", e)
        return False
    return any(str(r.get("Date")) == roc and not any(k in str(r.get("Name")) for k in ("開始交易", "最後交易"))
               for r in rows)

def closed_mode(now, get_json):
    """今天休市；或已過14:00且明天休市 → 改以最新交易日收盤為基準。"""
    if is_closed(now.date(), get_json):
        return True
    return now.hour >= 14 and is_closed(now.date() + timedelta(1), get_json)

def build(cache, today_q, prev_q, industry, sub, closed=False):
    """closed=True(休市日)：名單與指標改用最新一個交易日收盤計算。"""
    days = sorted(k for k, v in cache.items() if v)
    T, P = days[-1], days[-2]
    hist = days if closed else days[:-1]              # 名單基準日(含)以前
    B, base_q = hist[-1], today_q if closed else prev_q
    weeks = {}
    for k in hist:
        weeks.setdefault(week(k), []).append(k)
    weeks = [weeks[w] for w in sorted(weeks)][-20:]
    last_week = max((k for k in days if week(k) < week(T)), default=None)
    value = lambda q, k: {c: cache[k][c] * q[c][1] for c in cache[k] if c in q}
    vp = {c: v for c, v in value(base_q, B).items() if v > 0}
    rank = lambda v: {c: i + 1 for i, c in enumerate(sorted(v, key=v.get, reverse=True))}
    rp = rank(vp)
    rows = []
    for c in sorted(rp, key=rp.get)[:TOP]:
        if c not in cache[T] or c not in cache[P] or c not in today_q:
            continue
        price = cache[B][c]
        du = upper([cache[k].get(c) for k in hist])
        wk = []
        for w in weeks:
            px = [cache[k][c] for k in w if c in cache[k]]
            wk.append(px[-1] if px else None)
        wu = upper(wk)
        h = [cache[k].get(c) for k in hist[-61:-1]]   # 不含基準日
        if du is None or wu is None or len(h) < 60 or None in h:
            continue
        dd, dw, dh = 100 * (du - price) / du, 100 * (wu - price) / wu, 100 * (max(h) - price) / max(h)
        if not (-11 < dd < 6 and -11 < dw < 10 and -10 < dh < 10):
            continue
        now, vol, mkt = cache[T][c], today_q[c][1], today_q[c][2]
        base = cache[last_week].get(c) if last_week else None
        last = cache[P][c]
        chgp = 100 * (now / last - 1)
        wp = 100 * (now / base - 1) if base else None
        pv = prev_q[c][1] if c in prev_q else 0
        closes = [cache[k][c] for k in days if c in cache[k]]           # 該股各交易日收盤(末筆＝目前價)
        mp = 100 * (now / closes[-21] - 1) if len(closes) > 20 else None   # 近20個交易日
        qp = 100 * (now / closes[-61] - 1) if len(closes) > 60 else None   # 近60個交易日
        rows.append(dict(
            name=today_q[c][0], code=c, price=now, chg=round(now - last, 2), chgp=round(chgp, 2),
            wp=None if wp is None else round(wp, 2), mp=None if mp is None else round(mp, 2), qp=None if qp is None else round(qp, 2),
            vol=round(vol / 1000), vr=round(vol / pv, 2) if pv else None,
            ind=f"{mkt}-{industry.get(c, '')}", sub=sub.get(c, ""), prank=rp[c],
            dd=round(dd, 1), dw=round(dw, 1), dh=round(dh, 1)))
    rows.sort(key=lambda x: x["prank"])

    market, sector = {}, {}
    for m in ("市", "櫃"):
        s = dict(up=0, down=0, flat=0, lu=0, ld=0)
        by = {}
        for c, (_, _, mk) in today_q.items():
            if mk != m or c not in cache[T] or c not in cache[P]:
                continue
            a, b = cache[T][c], cache[P][c]
            s["up" if a > b else "down" if a < b else "flat"] += 1
            u, d = limits(b)
            s["lu"] += a >= u - 1e-6
            s["ld"] += a <= d + 1e-6
            if industry.get(c) and c in SHARES:          # (昨收市值, 現在市值)
                by.setdefault(industry[c], []).append((SHARES[c] * b, SHARES[c] * a))
        market[m] = s
        sector[m] = sorted(((n, round(100 * (sum(y for _, y in v) / sum(x for x, _ in v) - 1), 2)) for n, v in by.items() if len(v) >= 3),
                           key=lambda x: -x[1])[:5]
    return dict(date=T, prev=B, rows=rows, market=market, sector=sector)

SHARES = {}          # 代碼 → 已發行股數(類股市值加權用)，由 industries() 填入

def industries(get_json):
    out = {}
    for url, ck, ik, sk in (("https://openapi.twse.com.tw/v1/opendata/t187ap03_L",
                             "公司代號", "產業別", "已發行普通股數或TDR原股發行股數"),
                            ("https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap03_O",
                             "SecuritiesCompanyCode", "SecuritiesIndustryCode", "IssueShares")):
        try:
            for r in get_json(url, {}):
                c = str(r[ck]).strip()
                out[c] = IND.get(str(r[ik]).strip().zfill(2), "其他")
                n = num(r.get(sk))
                if n:
                    SHARES[c] = n
        except Exception as e:
            print("公司基本資料抓取失敗：", e)
    return out

def sub_industries(paths=("細產業分類.csv", "sub_industry.csv")):
    """讀取『代碼,商品,產業細分類』對照表。"""
    for path in paths:
        if not os.path.exists(path):
            continue
        for enc in ("utf-8-sig", "cp950"):
            try:
                with open(path, encoding=enc, newline="") as f:
                    rows = list(csv.reader(f))
            except UnicodeDecodeError:
                continue
            head = [x.strip() for x in rows[0]]
            col = head.index("產業細分類") if "產業細分類" in head else len(head) - 1
            return {r[0].strip(): r[col].strip() for r in rows
                    if len(r) > col and r[0].strip().isdigit() and r[col].strip()}
    print("找不到細產業對照表")
    return {}

SYMBOLS = (("台指期近一 (WTX&)", "WTX&"), ("加權指數 (^TWII)", "^TWII"), ("櫃買指數 (^TWOII)", "^TWOII"))

def yahoo_quote(html):
    """解析奇摩股市報價頁的『成交、開盤、最高、最低…昨收』欄位。"""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S)
    text = re.sub(r"\s+", "", re.sub(r"<[^>]+>", " ", text))
    out = {}
    for label in ("成交", "開盤", "最高", "最低", "昨收"):
        m = re.search(label + r"([\d,]+\.\d+)", text)
        out[label] = num(m.group(1)) if m else None
    m = re.search(r"(\d{4}/\d{2}/\d{2}\d{2}:\d{2})更新", text)
    out["時間"] = f"{m.group(1)[:10]} {m.group(1)[10:]}" if m else ""
    if out["成交"] is None or not out["昨收"]:
        raise ValueError("奇摩股市頁面格式無法解析")
    return out

def yahoo_line(payload):
    """走勢資料中的收盤價序列。"""
    q = payload[0]["chart"]["indicators"]["quote"][0]["close"]
    return [v for v in q if v]

def index_cards(get_text, get_json):
    cards = []
    for name, sym in SYMBOLS:
        code = quote(sym, safe="")
        try:
            q = yahoo_quote(get_text("https://tw.stock.yahoo.com/quote/" + code))
        except Exception as e:
            print("奇摩股市抓取失敗：", sym, e)
            continue
        try:
            line = yahoo_line(get_json("https://tw.stock.yahoo.com/_td-stock/api/resource/"
                                       f"FinanceChartService.ApacLibraCharts;symbols=%5B%22{code}%22%5D;type=tick", {}))
        except Exception as e:
            print("奇摩走勢圖抓取失敗：", sym, e)
            line = []
        v, chg = q["成交"], q["成交"] - q["昨收"]
        cards.append(dict(name=name, d=q["時間"], v=v, chg=chg, chgp=100 * chg / q["昨收"], line=line,
                          note="｜".join(f"{k} {q[k]:,.2f}" for k in ("開盤", "最高", "最低") if q[k])))
    return cards

PAGE = """<!DOCTYPE html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="robots" content="noindex,nofollow,noarchive">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>台股即時戰情室</title>
<style>
body{font-family:system-ui,"Noto Sans TC",sans-serif;background:#07132b;color:#e6ecf7;margin:0;padding:14px;font-size:14px}
a{color:#7cc4ff;margin-right:14px}h1{font-size:1.25rem;margin:10px 0}
.g{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:10px}
.card{background:#0c1d3f;border:1px solid #26416e;border-radius:8px;padding:10px}.card b{font-size:1.4rem}
.u{color:#ff5b5b}.d{color:#3fdc84}small{color:#93a4c4}svg{width:100%;height:60px}
.bar{display:flex;height:12px;margin:4px 0}.bar i{display:block}
button,input{background:#0c1d3f;color:#e6ecf7;border:1px solid #3a5a93;border-radius:16px;padding:6px 14px;margin:0 6px 8px 0}
button.on{background:#1668c7}.s{overflow-x:auto}table{border-collapse:collapse;width:100%;white-space:nowrap}
th,td{padding:5px 8px;border-bottom:1px solid #1d3358;text-align:right}th{cursor:pointer;color:#a9bbdc;background:#102650}
td:nth-child(1),td:nth-child(11),td:nth-child(12),th:nth-child(1),th:nth-child(11),th:nth-child(12){text-align:left}
tr.fav{background:#4a3c12}.hot{background:#b3262e;color:#fff}.vr{background:#c99400;color:#fff}.star{cursor:pointer}.y{color:#ffd21f}
</style></head><body>
<h1>台股即時戰情室</h1>
<p id="meta"></p><p><button id="ref">手動更新</button> <small id="st"></small></p><div class="g" id="cards"></div>
<h1>證券焦點監控</h1>
<div><button data-f="chgp">漲幅 &gt; 3%</button><button data-f="vol">成交量 &gt; 3000</button><button data-f="vr">昨量比 &gt; 0.5</button><input id="q" placeholder="搜尋代碼或名稱"></div>
<div class="s"><table><thead><tr id="h"></tr></thead><tbody id="b"></tbody></table></div>
<p><small>名單：當日成交值（成交價×成交量（張）×1000）前300名，且距日上軌介於-11%～6%、距周上軌介於-11%～10%、距60日高介於-10%～10%（皆不含端點）；每次更新重新計算。
上軌＝20期均值＋2倍標準差（含當日價格）；60日高不含當日。<br><span class="y">★</span>＝漲幅&gt;3% 且周漲幅&lt;20% 且昨量比&gt;1；點星星可標記自選（整列底色）。上軌＝20期均值＋2倍標準差；60日高不含基準日。交易日的基準日為前一交易日；
指數卡片取自Yahoo奇摩股市；月漲幅＝近20個交易日漲幅，季漲幅＝近60個交易日漲幅；類股漲幅按市值加權（昨收×已發行股數），為自行計算值。價格未做除權息還原。
資料來源：臺灣證券交易所、證券櫃檯買賣中心、臺灣期貨交易所。非投資建議。</small></p>
<script>
let D=__DATA__; const REPO="__REPO__", $=id=>document.getElementById(id);
const esc=s=>String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const cls=v=>v>0?"u":v<0?"d":"", sg=v=>v==null?"-":(v>0?"+":"")+v.toFixed(2), fm=v=>v==null?"-":v.toLocaleString();

function spark(a){if(a.length<2)return"";const lo=Math.min(...a),hi=Math.max(...a)||1;
 return `<svg viewBox="0 0 100 40" preserveAspectRatio="none"><polyline fill="none" stroke="${a.at(-1)>=a[0]?"#ff5b5b":"#3fdc84"}" stroke-width="1" points="${a.map((v,i)=>`${100*i/(a.length-1)},${38-36*(v-lo)/(hi-lo||1)}`).join(" ")}"/></svg>`}
function header(){
$("meta").textContent=`行情日 ${D.date}${D.time?" 盤中 "+D.time:" 收盤"}｜符合 ${D.rows.length} 檔｜網頁產生 __NOW__`;
let h=D.cards.map(c=>`<div class="card">${esc(c.name)} <small>${esc(c.d)}</small><br><b class="${cls(c.chg)}">${fm(c.v)}</b> <span class="${cls(c.chg)}">${sg(c.chg)} (${sg(c.chgp)}%)</span>${spark(c.line)}<br><small>${esc(c.note)}</small></div>`).join("");
h+=`<div class="card">市場概況－漲跌家數`+[["市","上市"],["櫃","上櫃"]].map(([k,n])=>{const s=D.market[k],t=s.up+s.down+s.flat||1;
 return `<p>${n}　<span class="u">漲 ${s.up}（漲停 ${s.lu}）</span>　平 ${s.flat}　<span class="d">跌 ${s.down}（跌停 ${s.ld}）</span><span class="bar"><i style="width:${100*s.up/t}%;background:#ff4d4f"></i><i style="width:${100*s.flat/t}%;background:#667"></i><i style="width:${100*s.down/t}%;background:#2fbf71"></i></span></p>`}).join("")+`</div>`;
h+=`<div class="card">前五大漲幅類股<div style="display:flex;gap:18px">`+[["市","上市"],["櫃","上櫃"]].map(([k,n])=>`<div style="flex:1"><p>${n}</p>${D.sector[k].map(([s,v])=>`<div style="display:flex;justify-content:space-between"><span>${esc(s)}</span><span class="${cls(v)}">${sg(v)}%</span></div>`).join("")}</div>`).join("")+`</div></div>`;
$("cards").innerHTML=h;
}
const COL=[["name","商品"],["code","代碼"],["price","成交"],["chg","漲跌"],["chgp","漲幅%"],["wp","周漲幅%"],["mp","月漲幅%"],["qp","季漲幅%"],["vol","成交量(張)"],["vr","昨量比"],["ind","類股"],["sub","細產業"],["prank","成交值排名"],["dd","距日上軌%"],["dw","距周上軌%"],["dh","距60日高%"]];
const MIN={chgp:3,vol:3000,vr:0.5}, on=new Set(); let key="prank",dir=1,fav=new Set();
try{fav=new Set(JSON.parse(localStorage.getItem("fav")||"[]"))}catch(e){}
const hit=r=>r.chgp>3&&r.wp!=null&&r.wp<20&&r.vr!=null&&r.vr>1;
function draw(){const q=$("q").value.trim();
 const rows=D.rows.filter(r=>[...on].every(f=>r[f]>MIN[f])&&(!q||r.code.includes(q)||r.name.includes(q)))
  .sort((a,b)=>dir*(typeof a[key]=="string"?a[key].localeCompare(b[key],"zh-Hant"):(a[key]??-1e9)-(b[key]??-1e9)));
 $("h").innerHTML=COL.map(([k,n])=>`<th data-k="${k}">${n}${k==key?(dir>0?" ▲":" ▼"):""}</th>`).join("");
 $("b").innerHTML=rows.map(r=>`<tr class="${fav.has(r.code)?"fav":""}"><td><span class="star${hit(r)?" y":""}" data-c="${r.code}">${hit(r)||fav.has(r.code)?"★":"☆"}</span> ${esc(r.name)}</td><td>${r.code}</td><td>${fm(r.price)}</td><td class="${cls(r.chg)}">${sg(r.chg)}</td><td class="${r.chgp>3?"hot":cls(r.chgp)}">${sg(r.chgp)}</td><td class="${cls(r.wp)}">${sg(r.wp)}</td><td class="${cls(r.mp)}">${sg(r.mp)}</td><td class="${cls(r.qp)}">${sg(r.qp)}</td><td>${fm(r.vol)}</td><td class="${r.vr>=2?"vr":""}">${r.vr??"-"}</td><td>${esc(r.ind)}</td><td>${esc(r.sub)}</td><td>${r.prank}</td><td>${r.dd.toFixed(1)}</td><td>${r.dw.toFixed(1)}</td><td>${r.dh.toFixed(1)}</td></tr>`).join("")||`<tr><td colspan="16">沒有符合條件的股票</td></tr>`}
document.addEventListener("click",e=>{const t=e.target,d=t.dataset;
 if(d.k){dir=key==d.k?-dir:1;key=d.k}else if(d.f){on.has(d.f)?on.delete(d.f):on.add(d.f);t.classList.toggle("on")}
 else if(d.c){fav.has(d.c)?fav.delete(d.c):fav.add(d.c);try{localStorage.setItem("fav",JSON.stringify([...fav]))}catch(x){}}else return;draw()});
$("q").addEventListener("input",draw);
header(); draw();
const closed=D.date, basis=D.prev;   // 只套用比網頁內建資料新的內容
async function poll(manual){
 const say=m=>{if(manual)$("st").textContent=m};
 try{const r=await fetch(`https://api.github.com/repos/${REPO}/contents/live.json?ref=live&t=${Date.now()}`,{headers:{Accept:"application/vnd.github.raw+json"},cache:"no-store"});
  if(r.status==403||r.status==429)return say("查詢太頻繁，GitHub 暫時限制，請稍後再試");
  if(r.status==404)return say("目前沒有盤中資料");
  if(!r.ok)return say("更新失敗("+r.status+")");
  const L=await r.json();
  if(!(L.date>closed||(L.date===closed&&L.prev>basis)))return say("頁面已是收盤資料，沒有更新的盤中資料");
  const same=L.date===D.date&&L.time===D.time;D=L;header();draw();
  say(same?`已是最新資料（${L.time}）`:`已更新至 ${L.time}`)
 }catch(e){say("連線失敗，請檢查網路")}}
$("ref").addEventListener("click",async()=>{const b=$("ref");b.disabled=true;$("st").textContent="更新中…";await poll(true);setTimeout(()=>b.disabled=false,10000)});
poll(); setInterval(poll,90000);
</script></body></html>
"""

def get_text(url):
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    r.raise_for_status()
    return r.text

def render(cache, get_json, sleep, now, closed=True):     # 一律以最新價量計算
    days = sorted(k for k, v in cache.items() if v)
    if len({week(k) for k in days[:-1]}) < 20 or len(days) < 62:
        print("歷史資料不足20週，看板頁暫不產生")
        return
    data = build(cache, day_quotes(get_json, sleep, days[-1]), day_quotes(get_json, sleep, days[-2]),
                 industries(get_json), sub_industries(), closed)
    data["cards"] = index_cards(get_text, get_json)
    os.makedirs("site", exist_ok=True)
    with open("site/index.html", "w", encoding="utf-8") as f:
        f.write(PAGE.replace("__NOW__", now).replace("__REPO__", os.environ.get("GITHUB_REPOSITORY", "faxer-11/tw-market-live")).replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")))
