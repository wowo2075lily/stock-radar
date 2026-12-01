import json
import math
import os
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


def fetch_us_market():
    symbols = [
        ("^SOX", "費半"),
        ("NVDA", "輝達"),
        ("TSM", "台積ADR"),
        ("^IXIC", "那斯達克"),
    ]
    indices = []
    map_chg = {}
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

    if sox <= -2.0 or nvda <= -3.0 or tsm <= -2.5:
        level = "bear"
        badge = "⛈️ 美股偏弱・早盤先看戲"
        advice = "昨晚費半或輝達跌勢較重，今天 9 點開盤先別急著買進，觀察手中持股是否守穩防守底線價。"
    elif sox >= 1.5 and (nvda >= 1.0 or tsm >= 1.0):
        level = "bull"
        badge = "☀️ 美股偏多・順風偏強"
        advice = "昨晚科技股與台積電 ADR 表現強勢，早盤容易跳空開高，切記不追高、等拉回或看盤後挖寶名單。"
    else:
        level = "neutral"
        badge = "⛅ 美股平穩・個股表現"
        advice = "昨晚美股漲跌幅度不大，今天台股回歸個股強弱與法人籌碼，照燈號與防守價操作即可。"

    now_str = datetime.now(TW_TZ).strftime("%m/%d %H:%M")
    return {
        "level": level,
        "badge": badge,
        "advice": advice,
        "updatedAt": now_str,
        "indices": indices,
    }


def fetch_yahoo_history(code, market="tse", range_str="4mo"):
    suffix = ".TWO" if market == "otc" else ".TW"
    sym = urllib.parse.quote(f"{code}{suffix}")
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        try:
            url = f"https://{host}/v8/finance/chart/{sym}?interval=1d&range={range_str}"
            data = fetch_json(url, timeout=12)
            res = data["chart"]["result"][0]
            ts = res["timestamp"]
            q = res["indicators"]["quote"][0]
            rows = []
            for i in range(len(ts)):
                o, h, l, c, v = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i]
                if None in (o, h, l, c, v) or c <= 0:
                    continue
                d_str = datetime.fromtimestamp(ts[i], TW_TZ).strftime("%Y-%m-%d")
                rows.append({
                    "date": d_str,
                    "open": float(o),
                    "high": float(h),
                    "low": float(l),
                    "close": float(c),
                    "volLots": int(round(float(v) / 1000.0)),
                })
            if len(rows) >= 25:
                return rows
        except Exception:
            continue
    return []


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


def fetch_recent_chips(days_back=12):
    """抓近幾個交易日的上市(T86)與上櫃三大法人買賣超(張)"""
    chip_hist = {}  # code -> list of (date_str, foreign_lots, trust_lots) newest first
    now = datetime.now(TW_TZ)
    found_days = 0
    for offset in range(days_back + 6):
        if found_days >= 7:
            break
        dt = now - timedelta(days=offset)
        if dt.weekday() >= 5:
            continue
        ymd = dt.strftime("%Y%m%d")
        d_iso = dt.strftime("%Y-%m-%d")
        roc_y = dt.year - 1911
        tpex_d = f"{roc_y}/{dt.strftime('%m/%d')}"

        day_hit = False
        # 1. TWSE T86
        try:
            url = f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ymd}&selectType=ALLBUT0999&response=json"
            data = fetch_json(url, timeout=12)
            if data.get("stat") == "OK" and data.get("data"):
                day_hit = True
                for row in data["data"]:
                    code = str(row[0]).strip()
                    if len(code) != 4:
                        continue
                    f_lots = int(round(parse_num(row[4]) / 1000.0))
                    t_lots = int(round(parse_num(row[10]) / 1000.0))
                    chip_hist.setdefault(code, []).append((d_iso, f_lots, t_lots))
        except Exception:
            pass

        # 2. TPEx 3-Insti
        try:
            url = f"https://www.tpex.org.tw/www/zh-tw/insti/dailyTrade?type=Daily&sect=EW&date={tpex_d}&response=json"
            data = fetch_json(url, timeout=12)
            tables = data.get("tables") or []
            rows = tables[0].get("data", []) if tables else []
            if rows:
                day_hit = True
                for row in rows:
                    code = str(row[0]).strip()
                    if len(code) != 4:
                        continue
                    f_lots = int(round(parse_num(row[4]) / 1000.0))
                    t_lots = int(round(parse_num(row[10]) / 1000.0))
                    chip_hist.setdefault(code, []).append((d_iso, f_lots, t_lots))
        except Exception:
            pass

        if day_hit:
            found_days += 1
            time.sleep(0.35)

    summary = {}
    for code, items in chip_hist.items():
        # items sorted newest first
        f_today = items[0][1]
        t_today = items[0][2]
        f_streak = 0
        for _, f_v, _ in items:
            if f_today > 0 and f_v > 0:
                f_streak += 1
            elif f_today < 0 and f_v < 0:
                f_streak -= 1
            else:
                break
        t_streak = 0
        for _, _, t_v in items:
            if t_today > 0 and t_v > 0:
                t_streak += 1
            elif t_today < 0 and t_v < 0:
                t_streak -= 1
            else:
                break
        summary[code] = {
            "foreignToday": f_today,
            "trustToday": t_today,
            "foreignStreak": f_streak,
            "trustStreak": t_streak,
        }
    return summary


def calc_ema(values, period):
    if not values:
        return []
    k = 2.0 / (period + 1)
    emas = [values[0]]
    for v in values[1:]:
        emas.append(v * k + emas[-1] * (1 - k))
    return emas


def analyze_stock(meta, rows, chip_info):
    closes = [r["close"] for r in rows]
    highs = [r["high"] for r in rows]
    lows = [r["low"] for r in rows]
    vols = [r["volLots"] for r in rows]

    last = rows[-1]
    prev = rows[-2]
    close = last["close"]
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

    # MACD DIF
    ema12 = calc_ema(closes, 12)
    ema26 = calc_ema(closes, 26)
    difs = [a - b for a, b in zip(ema12, ema26)]
    dif_green_days = 0
    for i in range(len(difs) - 1, 0, -1):
        if difs[i] < difs[i - 1]:
            dif_green_days += 1
        else:
            break

    high20 = max(highs[-20:])
    prev_high20 = max(highs[-21:-1]) if len(highs) >= 21 else high20
    low10 = min(lows[-10:])
    drawdown_pct = round(((high20 - close) / high20) * 100, 1) if high20 > 0 else 0.0
    bias20d = round(((close - ma20) / ma20) * 100, 1) if ma20 > 0 else 0.0

    f_today = chip_info.get("foreignToday", 0)
    t_today = chip_info.get("trustToday", 0)
    f_streak = chip_info.get("foreignStreak", 0)
    t_streak = chip_info.get("trustStreak", 0)

    # 防守底線價計算
    if close >= ma20 and ma20 > 0:
        if low10 > ma20 and ((close - low10) / close) <= 0.06:
            defense_price = round(low10, 2)
            defense_text = f"短線守 {defense_price} 元（若跌破再看波段月線 {ma20} 元）"
        else:
            defense_price = ma20
            defense_text = f"波段守 {defense_price} 元（收盤站穩續抱、跌破先減碼一半）"
    elif close >= ma60 and ma60 > 0:
        defense_price = ma60
        defense_text = f"季線防守 {defense_price} 元（已跌破月線，季線再失守須撤退）"
    else:
        defense_price = round(low10, 2)
        defense_text = f"弱勢觀察 {defense_price} 元（均線蓋頭下彎，切勿輕易接刀）"

    # 策略標籤
    ignition = bool(change_pct >= 3.5 and vol_ratio >= 1.5 and close >= ma5 and close >= ma20)
    rule_a = bool(dif_green_days >= 2 and drawdown_pct >= 10.0)
    value_trap = bool(drawdown_pct >= 12.0 and ma20 < ma20_prev and (f_streak <= -2 or t_streak <= -2))
    high_drop_pct = round(((last["high"] - close) / last["high"]) * 100, 2) if last["high"] > 0 else 0.0
    big_player_exit = bool(vol_ratio >= 1.8 and high_drop_pct >= 3.5 and close < last["open"] and bias20d >= 5.0)
    avoid_count = int(rule_a) + int(value_trap) + int(big_player_exit)

    # 可加碼四道關卡
    g_trend = bool(close >= ma20 and ma20 >= ma20_prev)
    g_chip = bool(t_streak >= 2 or f_streak >= 3 or (f_today > 0 and t_today > 0))
    g_pos = bool(0 <= bias20d <= 10.0)
    overheated = bool(g_trend and bias20d > 10.0)
    g_safe = bool(avoid_count == 0)

    pullback_trig = bool(abs(close - ma10) / ma10 <= 0.025 and vol_ratio <= 0.85 and close >= ma10 * 0.985)
    breakout_trig = bool(close >= prev_high20 * 0.995 and vol_ratio >= 1.4 and change_pct >= 2.0)
    g_trigger = bool(pullback_trig or breakout_trig)

    buy_mode = None
    if g_trend and g_chip and g_pos and g_safe and g_trigger:
        buy_mode = "breakout" if breakout_trig else "pullback"

    vwap = round((last["high"] + last["low"] + close) / 3, 2)

    return {
        "code": meta["code"],
        "name": meta["name"],
        "market": meta.get("market", "tse"),
        "group": meta.get("group", "自選股"),
        "date": last["date"],
        "open": round(last["open"], 2),
        "high": round(last["high"], 2),
        "low": round(last["low"], 2),
        "close": round(close, 2),
        "prevClose": round(prev_close, 2),
        "change": change,
        "changePct": change_pct,
        "volToday": vol_today,
        "volMa5": vol_ma5,
        "volRatio": vol_ratio,
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "ma60": ma60,
        "defensePrice": defense_price,
        "defenseText": defense_text,
        "vwap": vwap,
        "highDropPct": high_drop_pct,
        "drawdownPct": drawdown_pct,
        "bias20d": bias20d,
        "difGreenDays": dif_green_days,
        "lights": [close >= ma5, close >= ma20, close >= ma60],
        "arrows": [
            "↗" if ma5 >= ma5_prev else "↘",
            "↗" if ma20 >= ma20_prev else "↘",
            "↗" if ma60 >= ma60_prev else "↘",
        ],
        "foreignToday": f_today,
        "trustToday": t_today,
        "foreignStreak": f_streak,
        "trustStreak": t_streak,
        "ignition": ignition,
        "ruleA": rule_a,
        "valueTrap": value_trap,
        "bigPlayerExit": big_player_exit,
        "avoidCount": avoid_count,
        "buyMode": buy_mode,
        "overheated": overheated,
        "gates": {
            "trend": g_trend,
            "chip": g_chip,
            "position": g_pos,
            "trigger": g_trigger,
            "safe": g_safe,
        },
    }


def scan_treasure_picks(chip_summary, exclude_codes):
    """全市場盤後挖寶：法人連買 + 量增剛起漲 + 未追高 Top 5"""
    candidates = []

    # 1. 上市全市場總表
    try:
        data = fetch_json("https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY_ALL?response=json", timeout=15)
        for row in data.get("data", []):
            code = str(row[0]).strip()
            name = str(row[1]).strip()
            if len(code) != 4 or not code.isdigit() or code.startswith("00") or code in exclude_codes:
                continue
            vol_lots = int(round(parse_num(row[2]) / 1000.0))
            close = parse_num(row[7])
            chg = parse_num(row[8])
            prev_c = close - chg
            chg_pct = (chg / prev_c * 100) if prev_c > 0 else 0.0
            if close >= 20 and vol_lots >= 2000 and 2.0 <= chg_pct <= 7.5:
                candidates.append({"code": code, "name": name, "market": "tse", "close": close, "chgPct": chg_pct, "volLots": vol_lots})
    except Exception:
        pass

    # 2. 上櫃全市場總表
    try:
        rows = fetch_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes", timeout=15)
        for row in rows:
            code = str(row.get("SecuritiesCompanyCode", "")).strip()
            name = str(row.get("CompanyName", "")).strip()
            if len(code) != 4 or not code.isdigit() or code.startswith("00") or code in exclude_codes:
                continue
            close = parse_num(row.get("Close"))
            chg = parse_num(row.get("Change"))
            vol_lots = int(round(parse_num(row.get("TradingShares")) / 1000.0))
            prev_c = close - chg
            chg_pct = (chg / prev_c * 100) if prev_c > 0 else 0.0
            if close >= 20 and vol_lots >= 2000 and 2.0 <= chg_pct <= 7.5:
                candidates.append({"code": code, "name": name, "market": "otc", "close": close, "chgPct": chg_pct, "volLots": vol_lots})
    except Exception:
        pass

    # 3. 濾出法人連續買超股
    chip_filtered = []
    for c in candidates:
        ch = chip_summary.get(c["code"])
        if not ch:
            continue
        f_t, t_t = ch["foreignToday"], ch["trustToday"]
        f_s, t_s = ch["foreignStreak"], ch["trustStreak"]
        score = 0
        reason = ""
        if t_s >= 2 and t_t >= 150:
            score += t_s * 15 + min(30, t_t / 50)
            reason = f"投信連{t_s}買({t_t}張)"
        elif f_s >= 2 and f_t >= 500:
            score += f_s * 10 + min(30, f_t / 200)
            reason = f"外資連{f_s}買({f_t}張)"
        elif t_t >= 100 and f_t >= 300:
            score += 25
            reason = f"土洋合買(外+{f_t}/投+{t_t})"
        if score > 0:
            c["score"] = score
            c["reason"] = reason
            chip_filtered.append(c)

    chip_filtered.sort(key=lambda x: x["score"], reverse=True)
    top_to_check = chip_filtered[:18]

    picks = []
    for c in top_to_check:
        rows = fetch_yahoo_history(c["code"], c["market"], range_str="4mo")
        if len(rows) < 25:
            continue
        analyzed = analyze_stock({"code": c["code"], "name": c["name"], "market": c["market"], "group": "盤後挖寶"}, rows, chip_summary.get(c["code"], {}))
        if analyzed["close"] > analyzed["ma20"] and 0 <= analyzed["bias20d"] <= 10.0 and analyzed["volRatio"] >= 1.3 and analyzed["avoidCount"] == 0:
            analyzed["reason"] = f"{c['reason']}・量比{analyzed['volRatio']}x"
            analyzed["finalScore"] = c["score"] + analyzed["volRatio"] * 8
            picks.append(analyzed)
        time.sleep(0.25)

    picks.sort(key=lambda x: x.get("finalScore", 0), reverse=True)
    return picks[:5]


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

    chip_summary = fetch_recent_chips()
    stocks_out = []
    trade_date = existing.get("tradeDate", now_tw.strftime("%Y-%m-%d"))

    for item in watchlist:
        rows = fetch_yahoo_history(item["code"], item.get("market", "tse"), range_str="4mo")
        if len(rows) >= 20:
            analyzed = analyze_stock(item, rows, chip_summary.get(item["code"], {}))
            stocks_out.append(analyzed)
            trade_date = analyzed["date"]
        time.sleep(0.25)

    # 若盤後抓取暫時失敗，保留舊的 stocks 避免畫面變空白
    if not stocks_out and existing.get("stocks"):
        stocks_out = existing["stocks"]

    exclude_codes = {x["code"] for x in watchlist}
    treasure_picks = scan_treasure_picks(chip_summary, exclude_codes)
    if not treasure_picks and existing.get("treasurePicks"):
        treasure_picks = existing["treasurePicks"]

    out = {
        "tradeDate": trade_date,
        "updatedAt": now_tw.strftime("%Y-%m-%d %H:%M"),
        "usMarket": us_market,
        "stocks": stocks_out,
        "treasurePicks": treasure_picks,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"Done: {len(stocks_out)} watchlist stocks, {len(treasure_picks)} treasure picks.")


if __name__ == "__main__":
    main()
