import html
import json
import math
import os
import re
import ssl
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TW_TZ = timezone(timedelta(hours=8))
SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}


def fetch_json(url, timeout=15):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
        return json.loads(raw)


def parse_num(val):
    if val is None:
        return 0.0
    s = str(val).replace(",", "").replace("+", "").strip()
    if s in ("", "--", "---", "X", "除息", "除權"):
        return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def calc_ema(values, period):
    if not values:
        return []
    k = 2.0 / (period + 1)
    emas = [values[0]]
    for v in values[1:]:
        emas.append(v * k + emas[-1] * (1 - k))
    return emas


def _clean_cn_news_line(text, max_len=78):
    """清理新聞開頭署名字樣與多餘空白，並於句號／分號處漂亮截斷"""
    s = html.unescape(text or "")
    s = re.sub(r"\s+", " ", s).strip()
    # 移除常見報導前綴（如「2026年12月05日（優分析／產業數據中心報導）⸺」、「鉅亨網編譯...」）
    s = re.sub(r"^\d{4}年\d{1,2}月\d{1,2}日[^⸺—–\-:：]*[⸺—–\-]\s*", "", s)
    s = re.sub(r"^[（(][^）)]{2,25}報導[）)]\s*[⸺—–\-]?\s*", "", s)
    s = re.sub(r"^鉅亨網[^，,。\s]{0,16}\s*", "", s)
    s = s.strip(" 　・•-*")
    if len(s) <= max_len:
        return s
    # 盡量在句號或分號截斷，保留完整語意
    for sep in ("。", "；"):
        idx = s.rfind(sep, 24, max_len + 4)
        if idx != -1:
            return s[:idx] + "。"
    return s[: max_len - 1].rstrip("，,、；;：:") + "…"


def fetch_us_market_reasons(is_live=False):
    """
    從鉅亨網美股新聞 API 自動抓取最新一篇「美股收盤／美股盤後（盤中則優先含盤中）」報導，
    整理出 2~5 行精簡的每日美股漲跌原因總結。
    """
    close_primary = ("美股盤後", "美股收盤")
    close_secondary = ("美股重點",)
    live_pats = ("美股盤中", "美股早盤", "美股開盤")

    items = []
    target = None
    for page in (1, 2, 3):
        url = f"https://api.cnyes.com/media/api/v1/newslist/category/us_stock?limit=30&page={page}"
        page_items = []
        for attempt in range(2):
            try:
                data = fetch_json(url, timeout=15)
                page_items = (data.get("items") or {}).get("data") or []
                break
            except Exception:
                if attempt == 0:
                    time.sleep(1.0)
        if not page_items:
            break
        items.extend(page_items)

        if is_live:
            for it in page_items:
                title = str(it.get("title") or "")
                if any(p in title for p in live_pats):
                    target = it
                    break
        if not target:
            for it in page_items:
                title = str(it.get("title") or "")
                if any(p in title for p in close_primary):
                    target = it
                    break
        if target:
            break

    if not target:
        for it in items:
            title = str(it.get("title") or "")
            if any(p in title for p in close_secondary + live_pats):
                target = it
                break

    reasons = []
    news_title = ""
    news_url = ""
    news_time = ""

    if target:
        news_title = str(target.get("title") or "").strip()
        nid = target.get("newsId")
        if nid:
            news_url = f"https://news.cnyes.com/news/id/{nid}"
        pub = target.get("publishAt")
        if pub:
            try:
                news_time = datetime.fromtimestamp(int(pub), tz=TW_TZ).strftime("%m/%d %H:%M")
            except Exception:
                news_time = ""

        raw_html = html.unescape(target.get("content") or "")
        raw_html = re.sub(r"<(br|p|/p|li|/li|h\d|/h\d|div|/div)[^>]*>", "\n", raw_html, flags=re.I)
        raw_text = re.sub(r"<[^>]+>", "", raw_html)

        skip_words = ("免責聲明", "授權轉載", "原文連結", "延伸閱讀", "看更多", "本文經", "投資建議", "審慎評估")
        cause_words = (
            "因", "傳出", "受", "拖累", "帶動", "承壓", "激勵", "重挫", "大漲", "大跌", "收黑", "收紅",
            "財報", "季報", "營收", "展望", "非農", "通膨", "CPI", "PCE", "聯準會", "Fed", "升息", "降息",
            "殖利率", "關稅", "輝達", "台積電", "AI", "OpenAI", "晶片", "半導體", "失業率", "就業",
        )

        paras = []
        for raw_ln in raw_text.splitlines():
            ln = _clean_cn_news_line(raw_ln, max_len=82)
            if len(ln) < 18:
                continue
            if any(sw in ln for sw in skip_words):
                continue
            # 跳過純報指數點數的段落（因為上方晶片已列出主要指數）
            if re.match(r"^(道瓊|標普|那斯達克|費城半導體)[^，。]{0,12}(下跌|上漲|收跌|收漲)\s*[\d,.]+點", ln):
                continue
            paras.append(ln)

        # 優先保留第一段總覽 + 含漲跌原因關鍵字的重點段落（總計 2~5 行）
        picked = []
        if paras:
            picked.append(paras[0])
        for p in paras[1:]:
            if len(picked) >= 5:
                break
            if any(cw in p for cw in cause_words):
                if not any(p[:18] == x[:18] for x in picked):
                    picked.append(p)
        if len(picked) < 2:
            for p in paras[1:]:
                if p not in picked:
                    picked.append(p)
                if len(picked) >= 3:
                    break
        reasons = picked[:5]

    # 保底：若剛好沒有盤後總結文，改抓最近 3 則美股科技／總經要聞標題
    if len(reasons) < 2:
        fallback_kw = ("輝達", "台積電", "費半", "那指", "道瓊", "美股", "聯準會", "非農", "通膨", "AI", "晶片", "關稅")
        for it in items:
            t = _clean_cn_news_line(str(it.get("title") or ""), max_len=70)
            if t and any(k in t for k in fallback_kw) and t not in reasons:
                reasons.append(t)
            if len(reasons) >= 3:
                break

    return {
        "reasons": reasons[:5],
        "newsTitle": news_title,
        "newsUrl": news_url,
        "newsTime": news_time,
    }


def fetch_us_market():
    """抓取昨晚美國重點科技股收盤，轉成 10 歲小孩看得懂的天氣提醒"""
    symbols = [
        ("^SOX", "費城半導體"),
        ("NVDA", "輝達"),
        ("TSM", "台積電美股"),
        ("^IXIC", "那斯達克"),
    ]
    indices = []
    map_chg = {}
    us_trade_date = ""
    is_live = False
    now_ts = int(time.time())
    tw_weekdays = ["一", "二", "三", "四", "五", "六", "日"]

    for sym, label in symbols:
        encoded = urllib.parse.quote(sym)
        data = None
        for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
            try:
                url = f"https://{host}/v8/finance/chart/{encoded}?interval=1d&range=5d"
                data = fetch_json(url, timeout=12)
                if data and data.get("chart", {}).get("result"):
                    break
            except Exception:
                continue
        if not data:
            continue
        try:
            res = data["chart"]["result"][0]
            meta = res.get("meta") or {}
            reg_time = meta.get("regularMarketTime")
            reg_period = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
            if reg_time and not us_trade_date:
                gmt_off = int(reg_period.get("gmtoffset", -18000))
                us_tz = timezone(timedelta(seconds=gmt_off))
                dt_us = datetime.fromtimestamp(int(reg_time), tz=us_tz)
                us_trade_date = f"{dt_us.strftime('%m/%d')}({tw_weekdays[dt_us.weekday()]})"
            if reg_period.get("start") and reg_period.get("end"):
                if int(reg_period["start"]) <= now_ts < int(reg_period["end"]):
                    is_live = True

            closes = [c for c in res["indicators"]["quote"][0]["close"] if c is not None]
            if len(closes) >= 2:
                prev_c, last_c = closes[-2], closes[-1]
                chg_pct = round(((last_c - prev_c) / prev_c) * 100, 2)
                indices.append({"symbol": sym, "name": label, "close": round(last_c, 2), "changePct": chg_pct})
                map_chg[sym] = chg_pct
        except Exception:
            continue

    sox = map_chg.get("^SOX", 0.0)
    nvda = map_chg.get("NVDA", 0.0)
    tsm = map_chg.get("TSM", 0.0)
    prefix = "目前" if is_live else "昨晚"
    live_tail = "（美股尚未收盤、半夜還會變動，明早 08:30 收盤更新後最準）" if is_live else ""

    if sox <= -2.0 or nvda <= -3.0 or tsm <= -2.5:
        level = "bear"
        is_good = False
        badge = f"{prefix}美國科技股跌比較多・開盤先看別急著買"
        advice = f"{prefix}美國科技股表現不好，下一個台股早盤 9 點開盤容易震盪，先保護手上的股票、看看安全保護線有沒有守住就好。{live_tail}"
    elif sox >= 1.5 and (nvda >= 1.0 or tsm >= 1.0):
        level = "bull"
        is_good = True
        badge = f"{prefix}美國科技股大漲・早盤順風但別硬追"
        advice = f"{prefix}美國科技股與台積電美股都很強，下一個台股早盤容易直接開高，記住不要衝動追最高價，等拉回或看盤後挖寶名單。{live_tail}"
    else:
        level = "neutral"
        is_good = True
        badge = f"{prefix}美股平平的・看台灣股票各自表現"
        advice = f"{prefix}美股漲跌不大，台股看每檔股票自己的紅綠箭頭與大老闆有沒有在買就好。{live_tail}"

    now_str = datetime.now(TW_TZ).strftime("%m/%d %H:%M")
    state_label = (
        f"美股 {us_trade_date} 盤中交易中（尚未收盤）"
        if is_live
        else (f"美股 {us_trade_date} 已收盤" if us_trade_date else "美股已收盤")
    )
    news_info = fetch_us_market_reasons(is_live=is_live)
    return {
        "level": level,
        "isGood": is_good,
        "badge": badge,
        "advice": advice,
        "updatedAt": now_str,
        "usTradeDate": us_trade_date,
        "marketState": "live" if is_live else "closed",
        "stateLabel": state_label,
        "indices": indices,
        "reasons": news_info["reasons"],
        "newsTitle": news_info["newsTitle"],
        "newsUrl": news_info["newsUrl"],
        "newsTime": news_info["newsTime"],
    }


def fetch_tw_market_status():
    """抓取加權大盤 (^TWII) 與櫃買中小型股 (TPEx) 走勢，做市場多空天氣燈與強弱比較基準"""
    twii_closes = []
    tpex_closes = []

    # 1. 加權大盤 (^TWII)
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            url = f"https://{host}/v8/finance/chart/%5ETWII?interval=1d&range=3mo"
            data = fetch_json(url, timeout=12)
            res = data["chart"]["result"][0]
            closes = [float(c) for c in res["indicators"]["quote"][0]["close"] if c is not None and c > 0]
            if len(closes) >= 21:
                twii_closes = closes
                break
        except Exception:
            continue

    # 2. 櫃買指數 (TPEx via FinMind)
    try:
        start_d = (datetime.now(TW_TZ) - timedelta(days=95)).strftime("%Y-%m-%d")
        url = f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice&data_id=TPEx&start_date={start_d}"
        data = fetch_json(url, timeout=12)
        if data.get("msg") == "success" and data.get("data"):
            rows = sorted(data["data"], key=lambda x: str(x.get("date", "")))
            closes = [float(r["close"]) for r in rows if r.get("close") and float(r["close"]) > 0]
            if len(closes) >= 21:
                tpex_closes = closes
    except Exception:
        pass

    def summarize_index(name, closes):
        if len(closes) < 21:
            return None
        last_c = closes[-1]
        prev_c = closes[-2]
        chg_pct = round(((last_c - prev_c) / prev_c) * 100, 2)
        ma20 = sum(closes[-20:]) / 20.0
        ma20_prev = sum(closes[-21:-1]) / 20.0
        ret20 = round(((last_c - closes[-21]) / closes[-21]) * 100, 2)
        above_ma20 = last_c >= ma20
        rising_ma20 = ma20 >= ma20_prev
        return {
            "name": name,
            "close": round(last_c, 2),
            "changePct": chg_pct,
            "ma20": round(ma20, 2),
            "ret20": ret20,
            "aboveMa20": above_ma20,
            "risingMa20": rising_ma20,
        }

    twii = summarize_index("台股大盤", twii_closes)
    tpex = summarize_index("中小型股(櫃買)", tpex_closes)

    good_cnt = int(bool(twii and twii["aboveMa20"])) + int(bool(tpex and tpex["aboveMa20"]))
    total_cnt = int(bool(twii)) + int(bool(tpex))

    if total_cnt == 0:
        level = "neutral"
        is_good = True
        badge = "大盤天氣資料更新中"
        advice = "暫時沒抓到大盤指數，請以每檔股票自己的箭頭與保護線為主。"
    elif good_cnt == total_cnt:
        level = "bull"
        is_good = True
        badge = "台股天氣晴朗・大盤站在一個月平均價上面"
        advice = "大盤跟中小型股都站在安全線上，市場氣氛不錯，遇到好訊號的強勢股可以照規則觀察。"
    elif good_cnt > 0:
        level = "mixed"
        is_good = True
        badge = "台股陰晴不定・只挑跑贏大盤的好股"
        advice = "大公司跟中小型股表現不同步，不要亂買，挑有大老闆認真買、而且比大盤強的股票就好。"
    else:
        level = "bear"
        is_good = False
        badge = "台股下雨警戒・大盤跌破一個月平均價"
        advice = "大盤跟中小型股都跌破一個月平均價了，下雨天大多數股票容易跟著跌，先管好手上的錢、少出手最安全。"

    return {
        "level": level,
        "isGood": is_good,
        "badge": badge,
        "advice": advice,
        "twii": twii,
        "tpex": tpex,
        "twiiRet20": twii["ret20"] if twii else 0.0,
        "tpexRet20": tpex["ret20"] if tpex else (twii["ret20"] if twii else 0.0),
    }


def fetch_yahoo_history(code, market="tse", range_str="4mo"):
    """抓取還原除權息後的日線（避免除息跳空製造假跌破），同時保留原始最新收盤價"""
    suffix = ".TWO" if market == "otc" else ".TW"
    sym = urllib.parse.quote(f"{code}{suffix}")
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            url = f"https://{host}/v8/finance/chart/{sym}?interval=1d&range={range_str}"
            data = fetch_json(url, timeout=12)
            res = data["chart"]["result"][0]
            ts = res["timestamp"]
            q = res["indicators"]["quote"][0]
            adj_list = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or []
            rows = []
            for i in range(len(ts)):
                o, h, l, c, v = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i]
                if None in (o, h, l, c, v) or c <= 0:
                    continue
                raw_c = float(c)
                adj_c = float(adj_list[i]) if i < len(adj_list) and adj_list[i] is not None and adj_list[i] > 0 else raw_c
                # 使用除權息還原比例調整歷史高低開收，避免除息當天被誤判成暴跌破線
                ratio = adj_c / raw_c if raw_c > 0 else 1.0
                if not (0.3 <= ratio <= 3.0):
                    ratio = 1.0
                vol_lots = int(round(float(v) / 1000.0))
                d_str = datetime.fromtimestamp(ts[i], TW_TZ).strftime("%Y-%m-%d")
                rows.append({
                    "date": d_str,
                    "open": float(o) * ratio,
                    "high": float(h) * ratio,
                    "low": float(l) * ratio,
                    "close": raw_c * ratio,
                    "rawClose": raw_c,
                    "volLots": vol_lots,
                    "turnover": raw_c * float(v),  # 真實當日成交金額(元)
                })
            if len(rows) >= 25:
                return rows
        except Exception:
            continue
    return []


def fetch_finmind_chip_20d(code):
    """
    備援／新入選挖寶股補齊用：透過 FinMind 一次抓取單檔近 20 個交易日外資與投信買賣超（張），
    用於快取模式中新出現的股票補滿 20 日籌碼。
    """
    start_d = (datetime.now(TW_TZ) - timedelta(days=42)).strftime("%Y-%m-%d")
    url = f"https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockInstitutionalInvestorsBuySell&data_id={code}&start_date={start_d}"
    try:
        data = fetch_json(url, timeout=12)
        if data.get("msg") != "success" or not data.get("data"):
            return []
        by_date = {}
        for row in data["data"]:
            d = str(row.get("date", ""))[:10]
            if not d:
                continue
            rec = by_date.setdefault(d, {"date": d, "f": 0.0, "t": 0.0, "d": 0.0})
            name = str(row.get("name", ""))
            net = parse_num(row.get("buy")) - parse_num(row.get("sell"))
            if name in ("Foreign_Investor", "Foreign_Dealer_Self"):
                rec["f"] += net
            elif name == "Investment_Trust":
                rec["t"] += net
            elif name in ("Dealer_self", "Dealer_Hedging"):
                rec["d"] += net
        out = [
            {
                "date": rec["date"],
                "foreign": int(round(rec["f"] / 1000.0)),
                "trust": int(round(rec["t"] / 1000.0)),
                "dealer": int(round(rec["d"] / 1000.0)),
            }
            for rec in by_date.values()
        ]
        out.sort(key=lambda x: x["date"], reverse=True)
        return out[:20]
    except Exception:
        return []


def fetch_recent_chips(target_days=20, existing=None):
    """
    抓取並累計近 20 個交易日上市(TWSE T86)與上櫃(TPEx dailyTrade)三大法人買賣超(張)。
    - 會優先沿用舊 data.json 裡已抓過的歷史 chipDays 做增量快取，維持每日更新速度：
      * 若舊 data.json 已存有 >= 19 個交易日快取，本次只需抓最新 7 個交易日（兼顧全市場挖寶掃描）再合併舊快取。
      * 若為首次建立或快取不足，則直接向證交所／櫃買抓滿近 20 個交易日官方資料。
    - 上市 T86：外資合計 = row[4] + row[7]，投信 = row[10]，自營 = row[11]
    - 上櫃 dailyTrade：外資合計 = row[10]，投信 = row[13]，自營 = row[22]
    """
    cached_by_code = {}  # code -> {date: item}
    max_cached_days = 0
    if isinstance(existing, dict):
        for prev_item in (existing.get("stocks") or []) + (existing.get("treasurePicks") or []):
            code = str(prev_item.get("code") or "").strip()
            days = prev_item.get("chipDays") or []
            if not code or not isinstance(days, list):
                continue
            dmap = cached_by_code.setdefault(code, {})
            for d in days:
                ds = str(d.get("date") or "")[:10]
                if not ds:
                    continue
                dmap[ds] = {
                    "date": ds,
                    "foreign": int(round(parse_num(d.get("foreign")))),
                    "trust": int(round(parse_num(d.get("trust")))),
                    "dealer": int(round(parse_num(d.get("dealer")))),
                }
            if len(dmap) > max_cached_days:
                max_cached_days = len(dmap)

    # 若已有充足歷史快取（>= target_days - 1），僅抓最近 7 個交易日加速；否則一次抓滿 target_days (20) 天
    fetch_goal = 7 if max_cached_days >= (target_days - 1) else target_days
    max_calendar_scan = max(20, fetch_goal * 2 + 8)

    chip_hist = {}  # code -> list of dict newest first
    now = datetime.now(TW_TZ)
    found_days = 0
    for offset in range(max_calendar_scan):
        if found_days >= fetch_goal:
            break
        dt = now - timedelta(days=offset)
        if dt.weekday() >= 5:
            continue
        ymd = dt.strftime("%Y%m%d")
        d_iso = dt.strftime("%Y-%m-%d")
        roc_y = dt.year - 1911
        tpex_d = f"{roc_y}/{dt.strftime('%m/%d')}"

        day_hit = False
        # 1. 上市 TWSE T86
        try:
            url = f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ymd}&selectType=ALLBUT0999&response=json"
            data = fetch_json(url, timeout=12)
            if data.get("stat") == "OK" and data.get("data"):
                day_hit = True
                for row in data["data"]:
                    code = str(row[0]).strip()
                    if len(code) != 4 or len(row) < 12:
                        continue
                    f_shares = parse_num(row[4]) + (parse_num(row[7]) if len(row) > 7 else 0.0)
                    t_shares = parse_num(row[10])
                    d_shares = parse_num(row[11]) if len(row) > 11 else 0.0
                    f_lots = int(round(f_shares / 1000.0))
                    t_lots = int(round(t_shares / 1000.0))
                    d_lots = int(round(d_shares / 1000.0))
                    chip_hist.setdefault(code, []).append({
                        "date": d_iso,
                        "foreign": f_lots,
                        "trust": t_lots,
                        "dealer": d_lots,
                    })
        except Exception:
            pass

        # 2. 上櫃 TPEx dailyTrade
        try:
            url = f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date={tpex_d}&response=json"
            data = fetch_json(url, timeout=12)
            tables = data.get("tables") or []
            rows = tables[0].get("data", []) if tables else []
            if rows:
                day_hit = True
                for row in rows:
                    code = str(row[0]).strip()
                    if len(code) != 4 or len(row) < 14:
                        continue
                    # TPEx 24欄格式：row[10]=外資及陸資合計買賣超, row[13]=投信買賣超, row[22]=自營商合計買賣超
                    f_shares = parse_num(row[10]) if len(row) >= 14 else parse_num(row[4])
                    t_shares = parse_num(row[13]) if len(row) >= 14 else 0.0
                    d_shares = parse_num(row[22]) if len(row) >= 23 else 0.0
                    f_lots = int(round(f_shares / 1000.0))
                    t_lots = int(round(t_shares / 1000.0))
                    d_lots = int(round(d_shares / 1000.0))
                    chip_hist.setdefault(code, []).append({
                        "date": d_iso,
                        "foreign": f_lots,
                        "trust": t_lots,
                        "dealer": d_lots,
                    })
        except Exception:
            pass

        if day_hit:
            found_days += 1
            time.sleep(0.25)

    # 合併新抓到的官方資料與舊 data.json 快取（同日期以新抓資料為準）
    all_codes = set(chip_hist.keys()) | set(cached_by_code.keys())
    summary = {}
    for code in all_codes:
        by_date = dict(cached_by_code.get(code, {}))
        for it in chip_hist.get(code, []):
            by_date[it["date"]] = it
        if not by_date:
            continue
        dedup = sorted(by_date.values(), key=lambda x: x["date"], reverse=True)[:target_days]
        f_today = dedup[0]["foreign"]
        t_today = dedup[0]["trust"]
        d_today = dedup[0]["dealer"]

        def raw_streak(key):
            first = dedup[0][key]
            if first == 0:
                return 0
            streak = 0
            for it in dedup:
                v = it[key]
                if first > 0 and v > 0:
                    streak += 1
                elif first < 0 and v < 0:
                    streak -= 1
                else:
                    break
            return streak

        summary[code] = {
            "latestDate": dedup[0]["date"],
            "foreignToday": f_today,
            "trustToday": t_today,
            "dealerToday": d_today,
            "foreignRawStreak": raw_streak("foreign"),
            "trustRawStreak": raw_streak("trust"),
            "foreign_5d": sum(it["foreign"] for it in dedup[:5]),
            "trust_5d": sum(it["trust"] for it in dedup[:5]),
            "foreign_20d": sum(it["foreign"] for it in dedup[:20]),
            "trust_20d": sum(it["trust"] for it in dedup[:20]),
            "days": dedup,  # newest first, up to 20 trading days
        }
    return summary


def calc_effective_chip_streak(days, key, ref_price, avg_vol_lots, min_amt_wan=1500.0):
    """
    計算「有效連買/連賣天數」，過濾 ETF 零星申贖 1~20 張雜訊：
    單日買賣超金額 >= min_amt_wan (萬元) 或 佔 5 日均量 >= 3%（且至少 20 張），才算大老闆認真出手。
    """
    if not days:
        return 0
    first_lots = days[0].get(key, 0)
    if first_lots == 0:
        return 0

    def is_significant(lots):
        abs_lots = abs(lots)
        amt_wan = (abs_lots * 1000.0 * ref_price) / 10000.0 if ref_price > 0 else 0.0
        vol_share = (abs_lots / avg_vol_lots) if avg_vol_lots > 0 else 0.0
        return amt_wan >= min_amt_wan or (vol_share >= 0.03 and abs_lots >= 20)

    if not is_significant(first_lots):
        return 0

    is_buy = first_lots > 0
    streak = 0
    for d in days:
        v = d.get(key, 0)
        if is_buy and v > 0 and is_significant(v):
            streak += 1
        elif (not is_buy) and v < 0 and is_significant(v):
            streak -= 1
        else:
            break
    return streak


def get_etf_rebalance_window(date_str):
    """
    判斷是否落在台灣主要 ETF 定期審核與換股旺季：
    - 3/10 ~ 3/31：3月指數ETF季調期（0050/0051/006208 等）
    - 5/15 ~ 6/30：5～6月高股息/指數ETF換股期（00878/00919/00940/0056/00713/0050 等）
    - 9/10 ~ 9/30：9月指數ETF季調期
    - 11/15 ~ 12/31：11～12月高股息/年底ETF換股期（00878/00940/0056/00713/00919/0050 等）
    """
    if not date_str or len(str(date_str)) < 10:
        return {"active": False, "label": "", "isHighDiv": False}
    mmdd = str(date_str)[5:10]
    if "03-10" <= mmdd <= "03-31":
        return {"active": True, "label": "3月指數ETF季調期", "isHighDiv": False}
    if "05-15" <= mmdd <= "06-30":
        return {"active": True, "label": "5～6月高股息/指數ETF換股期", "isHighDiv": True}
    if "09-10" <= mmdd <= "09-30":
        return {"active": True, "label": "9月指數ETF季調期", "isHighDiv": False}
    if "11-15" <= mmdd <= "12-31":
        return {"active": True, "label": "11～12月高股息/年底ETF換股期", "isHighDiv": True}
    return {"active": False, "label": "", "isHighDiv": False}


def detect_etf_rebalance_flag(trade_date_str, chip_days, close, t_streak, f_streak):
    """
    在 ETF 換股旺季窗口內，偵測投信是否出現明顯的「被動換股買盤／倒貨」特徵：
    1. 投信連買 >= 3 天且近 5 日累計 >= 5,000 萬（或近 5 日買 4 天累計 >= 8,000 萬），尤其每日等量機械式買進
    2. 投信大買但外資大賣（土洋大對作，典型 ETF 換股被吃豆腐／接盤）
    3. 投信連賣 >= 3 天且近 5 日累計 <= -5,000 萬（疑似遭 ETF 換股剔除減碼）
    """
    win = get_etf_rebalance_window(trade_date_str)
    if not win["active"] or not chip_days or close <= 0:
        return None

    days5 = chip_days[:5]
    t_5d_lots = sum(int(d.get("trust", 0) or 0) for d in days5)
    f_5d_lots = sum(int(d.get("foreign", 0) or 0) for d in days5)
    t_5d_wan = (t_5d_lots * 1000.0 * close) / 10000.0
    f_5d_wan = (f_5d_lots * 1000.0 * close) / 10000.0

    t_buy_vals = [int(d.get("trust", 0) or 0) for d in days5 if int(d.get("trust", 0) or 0) > 0]
    t_sell_vals = [abs(int(d.get("trust", 0) or 0)) for d in days5 if int(d.get("trust", 0) or 0) < 0]

    is_uniform_buy = len(t_buy_vals) >= 4 and max(t_buy_vals) > 0 and (min(t_buy_vals) / max(t_buy_vals)) >= 0.30
    trust_buy_vs_foreign_sell = t_5d_wan >= 5000.0 and f_5d_wan <= -4000.0
    trust_sell_vs_foreign_buy = t_5d_wan <= -5000.0 and f_5d_wan >= 4000.0

    if (
        (t_streak >= 3 and t_5d_wan >= 5000.0)
        or (len(t_buy_vals) >= 4 and t_5d_wan >= 8000.0)
        or (trust_buy_vs_foreign_sell and len(t_buy_vals) >= 3)
    ):
        t_yi = t_5d_wan / 10000.0
        if is_uniform_buy:
            reason = (
                f"正值{win['label']}，投信近5日每天等量機械式買進（累計+{t_yi:.1f}億），"
                f"高度疑似 ETF 換股被動建倉，換股結束後買盤可能突然停手！"
            )
            pattern = "mechanical_buy"
        elif trust_buy_vs_foreign_sell:
            f_yi = f_5d_wan / 10000.0
            reason = (
                f"正值{win['label']}，投信大買（+{t_yi:.1f}億）但外資反向大賣（{f_yi:.1f}億）出現土洋對作，"
                f"高度疑似 ETF 換股接盤，小心換股結束後拉回！"
            )
            pattern = "counter_buy"
        else:
            reason = (
                f"正值{win['label']}，投信連續買超（近5日+{t_yi:.1f}億），"
                f"可能牽扯 ETF 成分股調整買盤，建議觀察換股期結束後動能是否延續！"
            )
            pattern = "season_buy"

        return {
            "type": "buy",
            "tag": "疑ETF換股買盤",
            "window": win["label"],
            "pattern": pattern,
            "reason": reason,
        }

    if (
        (t_streak <= -3 and t_5d_wan <= -5000.0)
        or (len(t_sell_vals) >= 4 and t_5d_wan <= -8000.0)
        or (trust_sell_vs_foreign_buy and len(t_sell_vals) >= 3)
    ):
        t_yi = t_5d_wan / 10000.0
        reason = (
            f"正值{win['label']}，投信連續大賣（近5日{t_yi:.1f}億），"
            f"疑似 ETF 換股剔除或減碼賣壓，先別急著接刀！"
        )
        return {
            "type": "sell",
            "tag": "疑ETF換股倒貨",
            "window": win["label"],
            "pattern": "season_sell",
            "reason": reason,
        }

    return None


def analyze_stock(meta, rows, chip_info, tw_market=None):
    closes = [r["close"] for r in rows]
    highs = [r["high"] for r in rows]
    lows = [r["low"] for r in rows]
    vols = [r["volLots"] for r in rows]
    turnovers = [r["turnover"] for r in rows]

    last = rows[-1]
    prev = rows[-2]
    close = last["close"]
    raw_close = last.get("rawClose", close)
    prev_close = prev["close"]
    change = round(close - prev_close, 2)
    change_pct = round((change / prev_close) * 100, 2) if prev_close > 0 else 0.0

    def ma(arr, n):
        sub = arr[-n:] if len(arr) >= n else arr
        return sum(sub) / len(sub)

    ma5 = round(ma(closes, 5), 2)
    ma10 = round(ma(closes, 10), 2)
    ma20 = round(ma(closes, 20), 2)
    ma60 = round(ma(closes, 60), 2)

    ma5_prev = ma(closes[:-1], 5)
    ma20_prev = ma(closes[:-1], 20)
    ma60_prev = ma(closes[:-1], 60)

    vol_ma5 = max(1, int(round(ma(vols[:-1], 5))))
    vol_today = last["volLots"]
    vol_ratio = round(vol_today / vol_ma5, 2)

    # 成交金額（萬元）與流動性檢查
    turnover_today_wan = round(last["turnover"] / 10000.0, 1)
    avg_turnover_5d_wan = round(ma(turnovers[:-1], 5) / 10000.0, 1) if len(turnovers) >= 2 else turnover_today_wan
    low_liquidity = bool(avg_turnover_5d_wan < 3000.0 and turnover_today_wan < 3000.0)

    # K 棒收盤品質（防開高走低假紅 K / 長上影線出貨）
    day_range = last["high"] - last["low"]
    is_red_k = bool(close > last["open"])
    if day_range > 0:
        close_pos = round((close - last["low"]) / day_range, 2)
    else:
        close_pos = 1.0 if change_pct >= 0 else 0.0
    high_drop_pct = round(((last["high"] - close) / last["high"]) * 100, 2) if last["high"] > 0 else 0.0
    kbar_good = bool(is_red_k and close_pos >= 0.55)

    # 標準 MACD OSC（柱狀體 = DIF - DEA）
    ema12 = calc_ema(closes, 12)
    ema26 = calc_ema(closes, 26)
    difs = [a - b for a, b in zip(ema12, ema26)]
    deas = calc_ema(difs, 9)
    oscs = [d - s for d, s in zip(difs, deas)]
    osc_green_days = 0
    for i in range(len(oscs) - 1, 0, -1):
        if oscs[i] < 0 and oscs[i] < oscs[i - 1]:
            osc_green_days += 1
        else:
            break

    # 使用近 20 日「收盤最高價」算回落，不被單日長上影線誤殺
    close_high20 = max(closes[-20:])
    prev_close_high20 = max(closes[-21:-1]) if len(closes) >= 21 else close_high20
    close_low20 = min(closes[-20:])
    range20_pct = round(((close_high20 - close_low20) / close_low20) * 100, 1) if close_low20 > 0 else 0.0
    low10 = min(lows[-10:])
    drawdown_pct = round(((close_high20 - close) / close_high20) * 100, 1) if close_high20 > 0 else 0.0
    bias20d = round(((close - ma20) / ma20) * 100, 1) if ma20 > 0 else 0.0

    # 相對強弱 RS（近 20 日表現減去大盤或櫃買指數同期表現）
    stock_ret20 = round(((close - closes[-21]) / closes[-21]) * 100, 2) if len(closes) >= 21 and closes[-21] > 0 else 0.0
    mkt_ret20 = 0.0
    if tw_market:
        mkt_ret20 = tw_market.get("tpexRet20", 0.0) if meta.get("market") == "otc" else tw_market.get("twiiRet20", 0.0)
    rs20 = round(stock_ret20 - mkt_ret20, 2)
    beat_market = bool(rs20 >= 3.0 and close >= ma20)

    # 均線排隊與季線天花板壓力
    ma_aligned = bool(close >= ma5 and ma5 >= ma10 and ma10 >= ma20 and ma20 >= ma20_prev)
    ma60_cap = bool(ma60 > close and ((ma60 - close) / close) <= 0.05 and ma60 <= ma60_prev)

    # 法人有效買賣超（金額門檻過濾 ETF 零星買賣）
    chip_days = chip_info.get("days", [])
    f_today = chip_info.get("foreignToday", 0)
    t_today = chip_info.get("trustToday", 0)
    d_today = chip_info.get("dealerToday", 0)
    f_amt_wan = round((f_today * 1000.0 * raw_close) / 10000.0, 1)
    t_amt_wan = round((t_today * 1000.0 * raw_close) / 10000.0, 1)
    f_streak = calc_effective_chip_streak(chip_days, "foreign", raw_close, vol_ma5, min_amt_wan=2000.0)
    t_streak = calc_effective_chip_streak(chip_days, "trust", raw_close, vol_ma5, min_amt_wan=1500.0)
    inst_net_today = f_today + t_today

    # 安全保護線：守在月線上時可提高到近 10 日低點；一旦跌破月線，保護線仍留在月線（絕不偷偷往下移騙自己！）
    if close >= ma20 and ma20 > 0:
        if low10 > ma20 and ((close - low10) / close) <= 0.06:
            defense_price = round(low10, 2)
            defense_text = f"短線安全保護線 {defense_price} 元（收盤守在上面安心抱，跌破再看一個月平均價 {ma20} 元）"
        else:
            defense_price = ma20
            defense_text = f"安全保護線 {defense_price} 元（一個月平均價；收盤守住就續抱，跌破先賣一半保護錢包）"
    else:
        defense_price = ma20 if ma20 > 0 else round(low10, 2)
        if close >= ma60 and ma60 > 0:
            defense_text = f"已跌破安全保護線 {defense_price} 元（下面三個月平均價 {ma60} 元是最後底線，別再加買）"
        else:
            defense_text = f"已跌破安全保護線 {defense_price} 元（都在平均價下面走弱，先別接刀）"

    # 風險與壞消息判定（已修正舊版誤殺多頭股的問題）
    rule_a = bool(osc_green_days >= 2 and drawdown_pct >= 10.0 and close < ma10)
    value_trap = bool(
        close < ma20
        and ma20 < ma20_prev
        and drawdown_pct >= 10.0
        and inst_net_today <= 0
        and (f_streak <= -2 or t_streak <= -2 or close < ma60)
    )
    big_player_exit = bool(
        vol_ratio >= 1.8
        and high_drop_pct >= 3.5
        and (close < last["open"] or close_pos < 0.35)
    )
    climax_vol_warn = bool(vol_ratio >= 5.0 and change_pct > 0)
    avoid_count = int(rule_a) + int(value_trap) + int(big_player_exit)

    # 剛衝起來（必須收紅、收在今天上半部、且不是冷門股）
    ignition = bool(
        change_pct >= 3.0
        and vol_ratio >= 1.5
        and kbar_good
        and close >= ma5
        and close >= ma20
        and not low_liquidity
        and avoid_count == 0
    )

    # 五道關卡（前後端統一門檻：月線乖離 <= 12%）
    g_trend = bool(close >= ma20 and ma20 >= ma20_prev and close >= ma10)
    g_chip = bool(
        inst_net_today > 0
        and (
            t_streak >= 2
            or f_streak >= 2
            or (f_amt_wan >= 2000.0 and t_amt_wan >= 1000.0)
        )
    )
    g_pos = bool(0 <= bias20d <= 12.0)
    overheated = bool(close >= ma20 and bias20d > 12.0)
    g_safe = bool(avoid_count == 0 and not low_liquidity and not ma60_cap)

    pullback_trig = bool(
        close >= ma20
        and abs(close - ma10) / ma10 <= 0.025
        and close >= ma10 * 0.985
        and vol_ratio <= 0.85
    )
    breakout_trig = bool(
        close >= prev_close_high20 * 0.995
        and 1.4 <= vol_ratio <= 4.5
        and change_pct >= 2.0
        and kbar_good
    )
    g_trigger = bool(pullback_trig or breakout_trig)

    # 若大盤與櫃買同時跌破月線（下雨天），僅保留極強勢突破並提醒謹慎
    market_is_bear = bool(tw_market and tw_market.get("level") == "bear")
    buy_mode = None
    if g_trend and g_chip and g_pos and g_safe and g_trigger and not market_is_bear:
        buy_mode = "breakout" if breakout_trig else "pullback"

    # 10 歲小孩看得懂的白話標籤（讓前端直接呈現，也會隨盤中即時報價動態更新）
    tags = []
    if buy_mode == "breakout":
        tags.append("可以考慮買・剛突破")
    elif buy_mode == "pullback":
        tags.append("可以考慮買・拉回休息")

    if ignition:
        tags.append("帶量紅K往上衝")
    if beat_market:
        tags.append(f"跑贏大盤+{int(round(rs20))}%")
    if ma_aligned and close >= ma20:
        tags.append("短中平均線排隊往上")

    if f_streak >= 2 and t_streak >= 2:
        tags.append(f"外資投信一起買")
    else:
        if t_streak >= 2:
            tags.append(f"投信認真連{t_streak}買")
        if f_streak >= 2:
            tags.append(f"外資認真連{f_streak}買")

    if overheated:
        tags.append("漲太快先別追")
    if climax_vol_warn:
        tags.append("爆巨量小心明天倒貨")
    if ma60_cap and close >= ma20:
        tags.append("快撞3個月天花板")
    if low_liquidity:
        tags.append("太冷門不好賣")
    if big_player_exit:
        tags.append("大戶拉高偷賣")
    if rule_a:
        tags.append("跌太深力氣變弱")
    if value_trap:
        tags.append("假便宜別接刀")
    if avoid_count > 0:
        tags.append(f"壞消息避開×{avoid_count}")
    etf_rebalance = detect_etf_rebalance_flag(last["date"], chip_days, close, t_streak, f_streak)
    if etf_rebalance:
        tags.insert(0, etf_rebalance["tag"])

    if not tags:
        tags.append("還在整理先觀察")

    # 真實成交均價（以當日成交金額 / 成交股數計算，比 HLC/3 更準）
    vwap = round(last["turnover"] / (vol_today * 1000.0), 2) if vol_today > 0 else round(raw_close, 2)

    return {
        "code": meta["code"],
        "name": meta["name"],
        "market": meta.get("market", "tse"),
        "group": meta.get("group", "自選股"),
        "date": last["date"],
        "open": round(last["open"], 2),
        "high": round(last["high"], 2),
        "low": round(last["low"], 2),
        "close": round(raw_close, 2),
        "prevClose": round(prev_close, 2),
        "change": change,
        "changePct": change_pct,
        "volToday": vol_today,
        "volMa5": vol_ma5,
        "volRatio": vol_ratio,
        "turnoverTodayWan": turnover_today_wan,
        "avgTurnover5dWan": avg_turnover_5d_wan,
        "lowLiquidity": low_liquidity,
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "ma60": ma60,
        "maAligned": ma_aligned,
        "ma60Cap": ma60_cap,
        "defensePrice": defense_price,
        "defenseText": defense_text,
        "vwap": vwap,
        "isRedK": is_red_k,
        "closePos": close_pos,
        "kbarGood": kbar_good,
        "highDropPct": high_drop_pct,
        "drawdownPct": drawdown_pct,
        "range20Pct": range20_pct,
        "bias20d": bias20d,
        "rs20": rs20,
        "beatMarket": beat_market,
        "oscGreenDays": osc_green_days,
        "lights": [close >= ma5, close >= ma20, close >= ma60],
        "arrows": [
            "up" if ma5 >= ma5_prev else "down",
            "up" if ma20 >= ma20_prev else "down",
            "up" if ma60 >= ma60_prev else "down",
        ],
        "foreignToday": f_today,
        "trustToday": t_today,
        "dealerToday": d_today,
        "foreignAmtWan": f_amt_wan,
        "trustAmtWan": t_amt_wan,
        "foreignStreak": f_streak,
        "trustStreak": t_streak,
        "foreign_5d": sum(d.get("foreign", 0) for d in chip_days[:5]),
        "trust_5d": sum(d.get("trust", 0) for d in chip_days[:5]),
        "foreign_20d": sum(d.get("foreign", 0) for d in chip_days[:20]),
        "trust_20d": sum(d.get("trust", 0) for d in chip_days[:20]),
        "chipDays": chip_days[:20],
        "etfRebalance": etf_rebalance,
        "ignition": ignition,
        "ruleA": rule_a,
        "valueTrap": value_trap,
        "bigPlayerExit": big_player_exit,
        "climaxVolWarn": climax_vol_warn,
        "avoidCount": avoid_count,
        "buyMode": buy_mode,
        "overheated": overheated,
        "tags": tags,
        "gates": {
            "trend": g_trend,
            "chip": g_chip,
            "position": g_pos,
            "trigger": g_trigger,
            "safe": g_safe,
        },
    }


def fetch_all_market_quotes():
    """抓取上市＋上櫃全市場當日行情，包含真實成交金額與高低開收（供盤後挖寶初篩）"""
    candidates = []

    # 1. 上市全市場（優先 OpenAPI，失敗回退 rwd API）
    twse_ok = False
    try:
        rows = fetch_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", timeout=15)
        if isinstance(rows, list) and rows:
            twse_ok = True
            for row in rows:
                code = str(row.get("Code", "")).strip()
                name = str(row.get("Name", "")).strip()
                if len(code) != 4 or not code.isdigit() or code.startswith("00"):
                    continue
                close = parse_num(row.get("ClosingPrice"))
                open_p = parse_num(row.get("OpeningPrice"))
                high_p = parse_num(row.get("HighestPrice"))
                low_p = parse_num(row.get("LowestPrice"))
                chg = parse_num(row.get("Change"))
                vol_lots = int(round(parse_num(row.get("TradeVolume")) / 1000.0))
                turnover = parse_num(row.get("TradeValue"))
                candidates.append({
                    "code": code, "name": name, "market": "tse",
                    "open": open_p, "high": high_p, "low": low_p, "close": close,
                    "chg": chg, "volLots": vol_lots, "turnover": turnover,
                })
    except Exception:
        pass

    if not twse_ok:
        try:
            data = fetch_json("https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?response=json", timeout=15)
            for row in data.get("data", []):
                code = str(row[0]).strip()
                name = str(row[1]).strip()
                if len(code) != 4 or not code.isdigit() or code.startswith("00"):
                    continue
                vol_lots = int(round(parse_num(row[2]) / 1000.0))
                turnover = parse_num(row[3])
                open_p = parse_num(row[4])
                high_p = parse_num(row[5])
                low_p = parse_num(row[6])
                close = parse_num(row[7])
                chg = parse_num(row[8])
                candidates.append({
                    "code": code, "name": name, "market": "tse",
                    "open": open_p, "high": high_p, "low": low_p, "close": close,
                    "chg": chg, "volLots": vol_lots, "turnover": turnover,
                })
        except Exception:
            pass

    # 2. 上櫃全市場
    try:
        rows = fetch_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes", timeout=15)
        if isinstance(rows, list):
            for row in rows:
                code = str(row.get("SecuritiesCompanyCode", "")).strip()
                name = str(row.get("CompanyName", "")).strip()
                if len(code) != 4 or not code.isdigit() or code.startswith("00"):
                    continue
                close = parse_num(row.get("Close"))
                open_p = parse_num(row.get("Open"))
                high_p = parse_num(row.get("High"))
                low_p = parse_num(row.get("Low"))
                chg = parse_num(row.get("Change"))
                vol_lots = int(round(parse_num(row.get("TradingShares")) / 1000.0))
                turnover = parse_num(row.get("TransactionAmount"))
                candidates.append({
                    "code": code, "name": name, "market": "otc",
                    "open": open_p, "high": high_p, "low": low_p, "close": close,
                    "chg": chg, "volLots": vol_lots, "turnover": turnover,
                })
    except Exception:
        pass

    return candidates


def scan_treasure_picks(chip_summary, exclude_codes, tw_market=None):
    """
    全市場雙策略盤後挖寶（最多各取 6 檔，無重複）：
    1. 🤫 法人偷買（潛伏起漲前夕）：
       - 股價還沒飆（當日 -1.5% ~ +3.8%）、人潮溫和不爆量（量比 0.5x ~ 2.2x）
       - 離月線很近（月線乖離 0% ~ 7%），絕不出現「漲太快先別追」
       - 外資或投信真的連續偷買（連買 >= 3 天，或近 5 日買超 >= 4 天且累計 >= 1 億，或土洋同連買），並過濾 ETF 換股土洋大對作
       - 站上翻揚月線、無季線蓋頭、無壞消息、日均成交額 >= 3,000 萬
    2. 🔥 強勢挖寶（收緊版主流起漲股）：
       - 成交額 >= 8,000 萬、上漲 2% ~ 8.8%、收好紅 K、量比 >= 1.2x
       - 乖離嚴格壓回 <= 12%（不再出現「進挖寶卻叫你別追」）
       - 必須有真實法人連續買盤或土洋同買、近 5 日累計淨買超為正，且總分 >= 35 分
    """
    raw_quotes = fetch_all_market_quotes()
    stealth_stage2 = []
    strong_stage2 = []

    for q in raw_quotes:
        code = q["code"]
        if code in exclude_codes:
            continue
        if str(q.get("name", "")).endswith("-創"):
            continue
        close = q["close"]
        if close < 15:
            continue
        prev_c = close - q["chg"]
        if prev_c <= 0:
            continue
        chg_pct = (q["chg"] / prev_c) * 100.0
        turnover_wan = q["turnover"] / 10000.0
        day_range = q["high"] - q["low"]
        close_pos = (close - q["low"]) / day_range if day_range > 0 else (1.0 if chg_pct >= 0 else 0.0)

        ch = chip_summary.get(code)
        if not ch:
            continue
        f_t = ch.get("foreignToday", 0)
        t_t = ch.get("trustToday", 0)
        # 合計今天至少要是買超
        if (f_t + t_t) <= 0:
            continue

        days = ch.get("days", [])
        days5 = days[:5]
        vol_lots = max(1, q["volLots"])
        f_amt_wan = (f_t * 1000.0 * close) / 10000.0
        t_amt_wan = (t_t * 1000.0 * close) / 10000.0

        f_5d_lots = sum(d.get("foreign", 0) for d in days5)
        t_5d_lots = sum(d.get("trust", 0) for d in days5)
        f_5d_wan = (f_5d_lots * 1000.0 * close) / 10000.0
        t_5d_wan = (t_5d_lots * 1000.0 * close) / 10000.0
        net_5d_wan = f_5d_wan + t_5d_wan

        # 過濾 ETF 換股或土洋嚴重對作（例如外資大買但投信同步狂倒）
        counter_dump_5d = (
            (f_5d_wan > 0 and t_5d_wan <= -2500.0 and abs(t_5d_wan) >= 0.35 * f_5d_wan)
            or (t_5d_wan > 0 and f_5d_wan <= -2500.0 and abs(f_5d_wan) >= 0.35 * t_5d_wan)
        )

        # ---------- 策略 A：🤫 法人偷買 ----------
        if (
            turnover_wan >= 3000.0
            and (-1.5 <= chg_pct <= 3.8)
            and close_pos >= 0.35
            and f_amt_wan > -2000.0
            and t_amt_wan > -1500.0
            and net_5d_wan >= 5000.0
            and not counter_dump_5d
        ):
            f_s_stealth = calc_effective_chip_streak(days, "foreign", close, vol_lots, min_amt_wan=1500.0)
            t_s_stealth = calc_effective_chip_streak(days, "trust", close, vol_lots, min_amt_wan=1000.0)
            f_buy_days = sum(1 for d in days5 if d.get("foreign", 0) > 0)
            t_buy_days = sum(1 for d in days5 if d.get("trust", 0) > 0)

            qual_foreign = (f_s_stealth >= 3 and f_5d_wan >= 6000.0) or (
                f_t > 0 and f_buy_days >= 4 and f_5d_wan >= 10000.0
            )
            qual_trust = t_s_stealth >= 3 and t_5d_wan >= 4000.0
            qual_dual = f_s_stealth >= 2 and t_s_stealth >= 2 and net_5d_wan >= 8000.0

            if qual_foreign or qual_trust or qual_dual:
                s_score = 0.0
                s_reasons = []
                if qual_dual or (qual_foreign and qual_trust):
                    s_score += 28.0 + min(f_s_stealth, 6) * 6.0 + min(t_s_stealth, 6) * 7.0
                    s_reasons.append(f"外資投信同步偷買(近5日+{net_5d_wan / 10000.0:.1f}億)")
                    stealth_tag = "外資投信默默偷買"
                elif qual_foreign:
                    days_txt = f"外資連{f_s_stealth}買" if f_s_stealth >= 3 else f"外資5日買{f_buy_days}天"
                    s_score += min(max(f_s_stealth, f_buy_days), 6) * 9.0 + min(30.0, f_5d_wan / 1500.0)
                    s_reasons.append(f"{days_txt}(近5日+{f_5d_wan / 10000.0:.1f}億)")
                    stealth_tag = "外資默默偷買"
                else:
                    s_score += min(t_s_stealth, 6) * 11.0 + min(30.0, t_5d_wan / 1000.0)
                    s_reasons.append(f"投信連{t_s_stealth}買(近5日+{t_5d_wan / 10000.0:.1f}億)")
                    stealth_tag = "投信默默偷買"

                # 額外獎勵：5 日買超佔今日成交額比例高（代表默默吸走不少籌碼）
                if turnover_wan > 0:
                    absorb_ratio = net_5d_wan / (turnover_wan * 5.0)
                    s_score += min(15.0, max(0.0, absorb_ratio * 60.0))

                c_s = dict(q)
                c_s["chgPct"] = round(chg_pct, 2)
                c_s["turnoverWan"] = round(turnover_wan, 1)
                c_s["chipScore"] = round(s_score, 1)
                c_s["chipReason"] = s_reasons[0]
                c_s["stealthTag"] = stealth_tag
                stealth_stage2.append(c_s)

        # ---------- 策略 B：🔥 強勢挖寶（收緊版） ----------
        if (
            turnover_wan >= 8000.0
            and (2.0 <= chg_pct <= 8.8)
            and (q["open"] <= 0 or close > q["open"])
            and close_pos >= 0.55
            and f_amt_wan > -3000.0
            and t_amt_wan > -2000.0
            and net_5d_wan > 0
            and not counter_dump_5d
        ):
            f_s = calc_effective_chip_streak(days, "foreign", close, vol_lots, min_amt_wan=2000.0)
            t_s = calc_effective_chip_streak(days, "trust", close, vol_lots, min_amt_wan=1500.0)

            has_real_conviction = (
                t_s >= 2
                or f_s >= 2
                or (t_amt_wan >= 1500.0 and f_amt_wan >= 2500.0)
                or f_amt_wan >= 15000.0
                or t_amt_wan >= 8000.0
            )
            if not has_real_conviction:
                continue

            score = 0.0
            reasons = []
            if t_s >= 2 and t_amt_wan >= 1500.0:
                sweet_days = min(t_s, 5)
                score += sweet_days * 12 + min(25.0, t_amt_wan / 500.0)
                reasons.append(f"投信認真連{t_s}買")
            elif t_amt_wan >= 8000.0:
                score += 18 + min(15.0, t_amt_wan / 800.0)
                reasons.append("投信今天大買")

            if f_s >= 2 and f_amt_wan >= 3000.0:
                sweet_days = min(f_s, 5)
                score += sweet_days * 9 + min(25.0, f_amt_wan / 1000.0)
                reasons.append(f"外資認真連{f_s}買")
            elif f_amt_wan >= 15000.0:
                score += 16 + min(15.0, f_amt_wan / 1500.0)
                reasons.append("外資今天大買")

            if t_amt_wan >= 1500.0 and f_amt_wan >= 2500.0:
                score += 20
                reasons = ["外資投信一起買"]

            if score >= 20:
                c_b = dict(q)
                c_b["chgPct"] = round(chg_pct, 2)
                c_b["turnoverWan"] = round(turnover_wan, 1)
                c_b["chipScore"] = round(score, 1)
                c_b["chipReason"] = "・".join(reasons[:2]) if reasons else "大老闆在買"
                strong_stage2.append(c_b)

    stealth_stage2.sort(key=lambda x: x["chipScore"], reverse=True)
    strong_stage2.sort(key=lambda x: x["chipScore"], reverse=True)

    history_cache = {}

    def get_hist(code, market):
        if code not in history_cache:
            history_cache[code] = fetch_yahoo_history(code, market, range_str="4mo")
            time.sleep(0.22)
        return history_cache[code]

    # 第三關 A：驗證 🤫 法人偷買
    stealth_picks = []
    picked_codes = set()
    for c in stealth_stage2[:25]:
        rows = get_hist(c["code"], c["market"])
        if len(rows) < 25:
            continue
        analyzed = analyze_stock(
            {"code": c["code"], "name": c["name"], "market": c["market"], "group": "🤫 法人偷買"},
            rows,
            chip_summary.get(c["code"], {}),
            tw_market=tw_market,
        )
        if (
            analyzed["close"] >= analyzed["ma20"]
            and analyzed["arrows"][1] == "up"
            and analyzed["avgTurnover5dWan"] >= 3000.0
            and 0.0 <= analyzed["bias20d"] <= 7.0
            and 0.5 <= analyzed["volRatio"] <= 2.2
            and analyzed["avoidCount"] == 0
            and not analyzed["ma60Cap"]
            and not analyzed["lowLiquidity"]
            and not analyzed["overheated"]
            and analyzed["rs20"] >= -3.0
        ):
            vr = analyzed["volRatio"]
            # 離月線越近（0%~4%）＋人潮溫和（0.7x~1.5x）越高分
            pos_bonus = 18.0 if analyzed["bias20d"] <= 4.0 else 10.0
            calm_bonus = 12.0 if 0.7 <= vr <= 1.5 else 6.0
            align_bonus = 8.0 if analyzed["maAligned"] else 0.0
            rs_bonus = min(12.0, max(0.0, (analyzed["rs20"] + 3.0) * 1.2))
            analyzed["finalScore"] = round(c["chipScore"] + pos_bonus + calm_bonus + align_bonus + rs_bonus, 1)

            # 加上白話「默默偷買」標籤，移掉無意義的預設整理標籤
            tags = [t for t in analyzed["tags"] if t != "還在整理先觀察"]
            if c["stealthTag"] not in tags:
                tags.insert(0, c["stealthTag"])
            analyzed["tags"] = tags

            analyzed["reason"] = f"{c['chipReason']}・離月線+{analyzed['bias20d']:.1f}%・人潮{vr:.1f}倍"
            stealth_picks.append(analyzed)
            picked_codes.add(c["code"])

    stealth_picks.sort(key=lambda x: x.get("finalScore", 0), reverse=True)
    stealth_picks = stealth_picks[:6]
    stealth_codes = {p["code"] for p in stealth_picks}

    # 第三關 B：驗證 🔥 強勢挖寶（乖離嚴格 <= 12%、總分 >= 35、不與法人偷買重複）
    strong_picks = []
    for c in strong_stage2[:25]:
        if c["code"] in stealth_codes:
            continue
        rows = get_hist(c["code"], c["market"])
        if len(rows) < 25:
            continue
        analyzed = analyze_stock(
            {"code": c["code"], "name": c["name"], "market": c["market"], "group": "🔥 強勢挖寶"},
            rows,
            chip_summary.get(c["code"], {}),
            tw_market=tw_market,
        )
        if (
            analyzed["close"] > analyzed["ma20"]
            and analyzed["arrows"][1] == "up"
            and analyzed["avgTurnover5dWan"] >= 5000.0
            and 0.0 <= analyzed["bias20d"] <= 12.0
            and analyzed["volRatio"] >= 1.2
            and analyzed["kbarGood"]
            and analyzed["avoidCount"] == 0
            and not analyzed["ma60Cap"]
            and not analyzed["overheated"]
            and analyzed["rs20"] >= 0
        ):
            vr = analyzed["volRatio"]
            if 1.5 <= vr <= 3.5:
                vol_bonus = 20.0
            elif 3.5 < vr <= 5.0:
                vol_bonus = 10.0
            elif vr > 5.0:
                vol_bonus = -10.0
            else:
                vol_bonus = 8.0

            pos_bonus = 12.0 if analyzed["bias20d"] <= 8.0 else 5.0
            rs_bonus = min(25.0, max(0.0, analyzed["rs20"] * 1.5))
            align_bonus = 10.0 if analyzed["maAligned"] else 0.0
            final_score = round(c["chipScore"] + vol_bonus + pos_bonus + rs_bonus + align_bonus, 1)
            if final_score < 35.0:
                continue

            analyzed["finalScore"] = final_score
            rs_txt = f"・跑贏大盤+{int(round(analyzed['rs20']))}%" if analyzed["rs20"] >= 3 else ""
            analyzed["reason"] = f"{c['chipReason']}・人潮{vr:.1f}倍{rs_txt}"
            strong_picks.append(analyzed)

    strong_picks.sort(key=lambda x: x.get("finalScore", 0), reverse=True)
    strong_picks = strong_picks[:6]

    return stealth_picks + strong_picks


def fetch_company_profile(code, market="tse"):
    """
    從 Yahoo 奇摩股市公司基本資料頁抓取官方「產業類別」與「主要經營業務」，
    讓挖寶區與自選股每一檔都能直接顯示這家公司在做什麼。
    """
    suffixes = ["TWO", "TW"] if market == "otc" else ["TW", "TWO"]
    for sfx in suffixes:
        url = f"https://tw.stock.yahoo.com/quote/{code}.{sfx}/profile"
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": HEADERS["User-Agent"],
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=10, context=SSL_CTX) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
            m_ind = re.search(r'"sectorName":("(?:\\.|[^"\\])*")', html)
            m_biz = re.search(r'"business":("(?:\\.|[^"\\])*")', html)
            industry = json.loads(m_ind.group(1)).strip() if m_ind else ""
            if industry.startswith("櫃") and len(industry) > 1:
                industry = industry[1:]
            biz = json.loads(m_biz.group(1)).strip() if m_biz else ""
            if biz:
                parts = [p.strip(" 　;；、,，.") for p in re.split(r"[\r\n]+", biz) if p.strip()]
                biz = "、".join(parts)
                biz = re.sub(r"\s+", " ", biz).strip()
                if len(biz) > 95:
                    biz = biz[:94].rstrip("、,，;；") + "…"
            if industry or biz:
                return {"industry": industry, "companyDesc": biz}
        except Exception:
            continue
    return {"industry": "", "companyDesc": ""}


def main():
    mode = os.environ.get("UPDATE_MODE", "full")  # "us_only" or "full"
    existing = {}
    if os.path.exists("data.json"):
        try:
            with open("data.json", "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            existing = {}

    us_market = fetch_us_market()
    prev_us = existing.get("usMarket") or {}
    if not us_market.get("reasons") and prev_us.get("reasons"):
        us_market["reasons"] = prev_us["reasons"]
        us_market["newsTitle"] = prev_us.get("newsTitle", "")
        us_market["newsUrl"] = prev_us.get("newsUrl", "")
        us_market["newsTime"] = prev_us.get("newsTime", "")
    now_tw = datetime.now(TW_TZ)

    if mode == "us_only" and existing.get("stocks"):
        existing["usMarket"] = us_market
        existing["updatedAt"] = now_tw.strftime("%Y-%m-%d %H:%M")
        with open("data.json", "w", encoding="utf-8") as f:
            json.dump(existing, f, ensure_ascii=False, indent=2)
        print("Updated US market wind bar only.")
        return

    with open("watchlist.json", "r", encoding="utf-8") as f:
        watchlist = json.load(f)

    tw_market = fetch_tw_market_status()
    chip_summary = fetch_recent_chips(target_days=20, existing=existing)
    stocks_out = []
    trade_date = existing.get("tradeDate", now_tw.strftime("%Y-%m-%d"))

    for item in watchlist:
        rows = fetch_yahoo_history(item["code"], item.get("market", "tse"), range_str="4mo")
        if len(rows) >= 20:
            analyzed = analyze_stock(item, rows, chip_summary.get(item["code"], {}), tw_market=tw_market)
            stocks_out.append(analyzed)
            trade_date = analyzed["date"]
        time.sleep(0.22)

    # 若盤後抓取暫時失敗，保留舊的 stocks 避免畫面變空白
    if not stocks_out and existing.get("stocks"):
        stocks_out = existing["stocks"]

    exclude_codes = {x["code"] for x in watchlist}
    treasure_picks = scan_treasure_picks(chip_summary, exclude_codes, tw_market=tw_market)
    if not treasure_picks and existing.get("tradeDate") == trade_date and existing.get("treasurePicks"):
        treasure_picks = [p for p in existing["treasurePicks"] if "avgTurnover5dWan" in p]

    # 若快取模式中有新入選的股票不足 20 個交易日籌碼，自動用 FinMind 補齊前幾日並重算 5日／20日累計
    for item in stocks_out + treasure_picks:
        cur_days = item.get("chipDays") or []
        if len(cur_days) < 20:
            extra = fetch_finmind_chip_20d(item["code"])
            if extra:
                by_d = {d["date"]: d for d in extra}
                # 官方 TWSE/TPEx 資料優先覆蓋
                for d in cur_days:
                    by_d[d["date"]] = d
                merged = sorted(by_d.values(), key=lambda x: x["date"], reverse=True)[:20]
                item["chipDays"] = merged
                item["foreign_5d"] = sum(d.get("foreign", 0) for d in merged[:5])
                item["trust_5d"] = sum(d.get("trust", 0) for d in merged[:5])
                item["foreign_20d"] = sum(d.get("foreign", 0) for d in merged[:20])
                item["trust_20d"] = sum(d.get("trust", 0) for d in merged[:20])
            time.sleep(0.15)

    # 幫每一檔股票補上「產業別 + 公司主要業務」（優先沿用已快取資料以節省抓取時間）
    cached_profiles = {}
    for prev_item in (existing.get("stocks") or []) + (existing.get("treasurePicks") or []):
        c = prev_item.get("code")
        if c and (prev_item.get("industry") or prev_item.get("companyDesc")):
            cached_profiles[c] = {
                "industry": prev_item.get("industry", ""),
                "companyDesc": prev_item.get("companyDesc", ""),
            }

    for item in stocks_out + treasure_picks:
        c = item.get("code")
        if c in cached_profiles:
            prof = cached_profiles[c]
        else:
            prof = fetch_company_profile(c, item.get("market", "tse"))
            cached_profiles[c] = prof
            time.sleep(0.15)
        if prof.get("industry"):
            item["industry"] = prof["industry"]
        if prof.get("companyDesc"):
            item["companyDesc"] = prof["companyDesc"]

    out = {
        "tradeDate": trade_date,
        "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M"),
        "etfRebalanceWindow": get_etf_rebalance_window(trade_date),
        "usMarket": us_market,
        "twMarket": tw_market,
        "stocks": stocks_out,
        "treasurePicks": treasure_picks,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"Done: {len(stocks_out)} watchlist stocks, {len(treasure_picks)} treasure picks.")


if __name__ == "__main__":
    main()
