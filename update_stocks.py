import json
import math
import ssl
import time
import urllib.request
from datetime import datetime, timedelta, timezone

TZ_TW = timezone(timedelta(hours=8))
SSL_CTX = ssl._create_unverified_context()
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}


def fetch_json(url, timeout=15):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
        raw = resp.read().decode("utf-8", errors="ignore")
        return json.loads(raw)


def calc_ema(values, period):
    if not values:
        return []
    k = 2.0 / (period + 1)
    ema = [values[0]]
    for v in values[1:]:
        ema.append(v * k + ema[-1] * (1 - k))
    return ema


def fetch_yahoo_history(code, market):
    suffixes = [".TW", ".TWO"] if market == "tse" else [".TWO", ".TW"]
    for suffix in suffixes:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{suffix}?range=6mo&interval=1d"
        try:
            data = fetch_json(url)
            res = data.get("chart", {}).get("result")
            if not res:
                continue
            item = res[0]
            timestamps = item.get("timestamp") or []
            quote = item.get("indicators", {}).get("quote", [{}])[0]
            opens = quote.get("open") or []
            highs = quote.get("high") or []
            lows = quote.get("low") or []
            closes = quote.get("close") or []
            vols = quote.get("volume") or []

            rows = []
            for ts, o, h, l, c, v in zip(timestamps, opens, highs, lows, closes, vols):
                if c is None or o is None or h is None or l is None:
                    continue
                dt = datetime.fromtimestamp(ts, TZ_TW).strftime("%Y-%m-%d")
                rows.append({
                    "date": dt,
                    "open": float(o),
                    "high": float(h),
                    "low": float(l),
                    "close": float(c),
                    "vol": int((v or 0) / 1000)
                })
            if len(rows) >= 25:
                return rows, suffix
        except Exception:
            continue
    return [], ".TW"


def fetch_institutional_map(target_codes):
    """抓近 5 個交易日上市與上櫃三大法人買賣超，計算連買/連賣天數。"""
    daily_records = {c: [] for c in target_codes}
    now_tw = datetime.now(TZ_TW)
    checked_days = 0
    offset = 0

    while checked_days < 5 and offset < 14:
        dt = now_tw - timedelta(days=offset)
        offset += 1
        if dt.weekday() >= 5:
            continue

        ymd = dt.strftime("%Y%m%d")
        roc_ymd = f"{dt.year - 1911}/{dt.strftime('%m/%d')}"
        day_found = False
        day_map = {}

        # 上市 T86
        try:
            twse_url = f"https://www.twse.com.tw/rwd/zh/fund/T86?date={ymd}&selectType=ALLBUT0999&response=json"
            twse_data = fetch_json(twse_url, timeout=12)
            if twse_data.get("stat") == "OK" and twse_data.get("data"):
                day_found = True
                for row in twse_data["data"]:
                    code = row[0].strip()
                    if code in target_codes:
                        f_net = int(row[4].replace(",", "")) // 1000
                        t_net = int(row[10].replace(",", "")) // 1000
                        day_map[code] = (f_net, t_net)
        except Exception:
            pass

        time.sleep(0.35)

        # 上櫃三大法人
        try:
            tpex_url = f"https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&o=json&se=EW&t=D&d={roc_ymd}"
            tpex_data = fetch_json(tpex_url, timeout=12)
            tables = tpex_data.get("tables") or []
            rows = tables[0].get("data") if tables else tpex_data.get("aaData")
            if rows:
                day_found = True
                for row in rows:
                    code = str(row[0]).strip()
                    if code in target_codes:
                        f_net = int(str(row[10]).replace(",", "")) // 1000
                        t_net = int(str(row[13]).replace(",", "")) // 1000
                        day_map[code] = (f_net, t_net)
        except Exception:
            pass

        if day_found:
            checked_days += 1
            for c in target_codes:
                daily_records[c].append(day_map.get(c, (0, 0)))
        time.sleep(0.35)

    result = {}
    for c, recs in daily_records.items():
        if not recs:
            result[c] = {"foreignToday": 0, "trustToday": 0, "foreignStreak": 0, "trustStreak": 0}
            continue
        f_today, t_today = recs[0]
        f_streak = 0
        for f_val, _ in recs:
            if f_val > 0 and f_streak >= 0:
                f_streak += 1
            elif f_val < 0 and f_streak <= 0:
                f_streak -= 1
            else:
                break
        t_streak = 0
        for _, t_val in recs:
            if t_val > 0 and t_streak >= 0:
                t_streak += 1
            elif t_val < 0 and t_streak <= 0:
                t_streak -= 1
            else:
                break
        result[c] = {
            "foreignToday": f_today,
            "trustToday": t_today,
            "foreignStreak": f_streak,
            "trustStreak": t_streak
        }
    return result


def analyze_stock(item, rows, suffix, inst):
    closes = [r["close"] for r in rows]
    highs = [r["high"] for r in rows]
    vols = [r["vol"] for r in rows]

    latest = rows[-1]
    prev = rows[-2]
    close = latest["close"]
    prev_close = prev["close"]
    change = round(close - prev_close, 2)
    change_pct = round((change / prev_close) * 100, 2) if prev_close else 0.0

    def ma(arr, n, end_idx=None):
        sub = arr if end_idx is None else arr[:end_idx]
        if len(sub) < n:
            return sum(sub) / len(sub)
        return sum(sub[-n:]) / n

    ma5 = round(ma(closes, 5), 2)
    ma10 = round(ma(closes, 10), 2)
    ma20 = round(ma(closes, 20), 2)
    ma60 = round(ma(closes, 60), 2)

    ma5_prev = ma(closes, 5, -1)
    ma20_prev = ma(closes, 20, -1)
    ma60_prev = ma(closes, 60, -1)

    vol_today = latest["vol"]
    vol_ma5 = round(sum(vols[-6:-1]) / max(1, len(vols[-6:-1])), 1)
    vol_ratio = round(vol_today / vol_ma5, 2) if vol_ma5 > 0 else 1.0

    high_20d = max(highs[-20:])
    high_60d = max(highs[-60:])
    drawdown_pct = round(max(0.0, (high_60d - close) / high_60d * 100), 1)
    bias_20d = round(((close - ma20) / ma20) * 100, 1) if ma20 else 0.0

    # MACD DIF
    ema12 = calc_ema(closes, 12)
    ema26 = calc_ema(closes, 26)
    dif_series = [a - b for a, b in zip(ema12, ema26)]
    dif_green_days = 0
    for idx in range(len(dif_series) - 1, 0, -1):
        if dif_series[idx] < dif_series[idx - 1] or dif_series[idx] < 0:
            dif_green_days += 1
        else:
            break

    lights = [close >= ma5, close >= ma20, close >= ma60]
    arrows = [
        "↗" if ma5 >= ma5_prev else "↘",
        "↗" if ma20 >= ma20_prev else "↘",
        "↗" if ma60 >= ma60_prev else "↘"
    ]

    f_today = inst["foreignToday"]
    t_today = inst["trustToday"]
    f_streak = inst["foreignStreak"]
    t_streak = inst["trustStreak"]

    # 原版規則引擎
    ignition = (change_pct >= 3.5 and vol_ratio >= 1.5 and close >= ma5 and close >= ma20)
    rule_a = (dif_green_days >= 2 and drawdown_pct >= 10.0)
    value_trap = (drawdown_pct >= 12.0 and close < ma20 and (f_streak <= -2 or t_streak <= -2 or ma20 < ma20_prev))
    big_player_exit = (f_streak <= -3 or t_streak <= -3 or (f_today + t_today <= -1500))
    avoid_count = sum([1 if rule_a else 0, 1 if value_trap else 0, 1 if big_player_exit else 0])

    # 可加碼四道關卡 + 絕對安全鎖
    gate1_trend = (close >= ma20 and ma20 >= ma20_prev)
    gate2_chip = (t_streak >= 2 or f_streak >= 3 or (f_today > 0 and t_today > 0))
    gate3_pos = (0 <= bias_20d <= 10.0)
    gate4_pullback = (abs((close - ma10) / ma10 * 100) <= 2.5 and vol_ratio <= 0.85) if ma10 else False
    gate4_breakout = (vol_ratio >= 1.5 and change_pct >= 2.0 and close >= high_20d * 0.985)
    safety_lock = (avoid_count == 0)

    buy_mode = None
    if gate1_trend and gate2_chip and gate3_pos and safety_lock:
        if gate4_pullback:
            buy_mode = "pullback"
        elif gate4_breakout:
            buy_mode = "breakout"

    overheated = (gate1_trend and bias_20d > 10.0 and safety_lock)

    # 盤後/當日量價預警
    intraday_high_drop = round(max(0.0, (latest["high"] - close) / latest["high"] * 100), 1) if latest["high"] else 0.0
    vwap_est = round((latest["high"] + latest["low"] + close) / 3, 2)

    return {
        "code": item["code"],
        "name": item["name"],
        "market": "otc" if suffix == ".TWO" else item.get("market", "tse"),
        "group": item.get("group", "自選股"),
        "date": latest["date"],
        "open": round(latest["open"], 2),
        "high": round(latest["high"], 2),
        "low": round(latest["low"], 2),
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
        "vwap": vwap_est,
        "highDropPct": intraday_high_drop,
        "drawdownPct": drawdown_pct,
        "bias20d": bias_20d,
        "difGreenDays": dif_green_days,
        "lights": lights,
        "arrows": arrows,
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
            "trend": gate1_trend,
            "chip": gate2_chip,
            "position": gate3_pos,
            "trigger": gate4_pullback or gate4_breakout,
            "safe": safety_lock
        }
    }


def main():
    with open("watchlist.json", "r", encoding="utf-8") as f:
        watchlist = json.load(f)

    codes = {item["code"] for item in watchlist}
    inst_map = fetch_institutional_map(codes)

    stocks_out = []
    for item in watchlist:
        rows, suffix = fetch_yahoo_history(item["code"], item.get("market", "tse"))
        if not rows:
            continue
        analyzed = analyze_stock(item, rows, suffix, inst_map.get(item["code"], {
            "foreignToday": 0, "trustToday": 0, "foreignStreak": 0, "trustStreak": 0
        }))
        stocks_out.append(analyzed)
        time.sleep(0.25)

    payload = {
        "updatedAt": datetime.now(TZ_TW).strftime("%Y-%m-%d %H:%M"),
        "tradeDate": stocks_out[0]["date"] if stocks_out else datetime.now(TZ_TW).strftime("%Y-%m-%d"),
        "count": len(stocks_out),
        "stocks": stocks_out
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Updated {len(stocks_out)} stocks at {payload['updatedAt']}")


if __name__ == "__main__":
    main()
