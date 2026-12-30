import json
import os
import requests
from pathlib import Path
from datetime import datetime, timezone, timedelta

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]
STATE_FILE = Path(os.environ.get("CANDLE_STATE_FILE", "candle-state/state.json"))

SYMBOL = "BTCUSDT"
INTERVAL = "15m"
INTERVAL_MS = 15 * 60 * 1000
SWING_LOOKBACK = 16
SL_BUFFER_USD = 180.0
MIN_WICK_RATIO = 0.35
MIN_VOL_MULT = 1.15

BINANCE_KLINES_URL = "https://data-api.binance.vision/api/v3/klines"
BINANCE_24H_URL = "https://data-api.binance.vision/api/v3/ticker/24hr"
IST = timezone(timedelta(hours=5, minutes=30))


def send_telegram(msg, chat_id=None):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {"chat_id": str(chat_id or CHAT_ID), "text": msg, "parse_mode": "HTML"}
    r = requests.post(url, json=payload, timeout=15)
    r.raise_for_status()
    result = r.json()
    if not result.get("ok"):
        raise RuntimeError(f"Telegram rejected sendMessage: {result.get('description', 'ok=false')}")
    print(f"[TG Sent] HTTP {r.status_code}", flush=True)


def fetch_candles(limit=750):
    r = requests.get(BINANCE_KLINES_URL, params={"symbol": SYMBOL, "interval": INTERVAL, "limit": limit}, timeout=15)
    r.raise_for_status()
    return [{
        "open_time": int(k[0]),
        "open": float(k[1]),
        "high": float(k[2]),
        "low": float(k[3]),
        "close": float(k[4]),
        "volume": float(k[5]),
    } for k in r.json()]


def fetch_24h_ticker():
    r = requests.get(BINANCE_24H_URL, params={"symbol": SYMBOL}, timeout=15)
    r.raise_for_status()
    return r.json()


def calc_ema(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    ema = sum(values[:period]) / period
    for v in values[period:]:
        ema = v * k + ema * (1 - k)
    return ema


def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, period + 1)]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, period + 1)]
    avg_gain, avg_loss = sum(gains) / period, sum(losses) / period
    for i in range(period + 1, len(closes)):
        diff = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(diff, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-diff, 0.0)) / period
    return 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))


def calc_atr(candles, period=14):
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        h, l, pc = candles[i]["high"], candles[i]["low"], candles[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-period:]) / period


def calc_session_vwap(candles):
    last_dt = datetime.fromtimestamp(candles[-1]["open_time"] / 1000, tz=timezone.utc)
    day_start_ms = int(last_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    cum_pv = cum_vol = 0.0
    for c in candles:
        if c["open_time"] >= day_start_ms:
            cum_pv += ((c["high"] + c["low"] + c["close"]) / 3.0) * c["volume"]
            cum_vol += c["volume"]
    return (cum_pv / cum_vol) if cum_vol > 0 else None


def get_asian_and_prev_day_levels(candles):
    last_dt = datetime.fromtimestamp(candles[-1]["open_time"] / 1000, tz=timezone.utc)
    day_start = last_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    prev_day_start = day_start - timedelta(days=1)

    d_ms = int(day_start.timestamp() * 1000)
    a_end_ms = int((day_start + timedelta(hours=7)).timestamp() * 1000)
    p_ms = int(prev_day_start.timestamp() * 1000)

    asian = [c for c in candles if d_ms <= c["open_time"] < a_end_ms]
    prev_day = [c for c in candles if p_ms <= c["open_time"] < d_ms]

    a_high = max(c["high"] for c in asian) if len(asian) >= 3 else None
    a_low = min(c["low"] for c in asian) if len(asian) >= 3 else None
    pd_high = max(c["high"] for c in prev_day) if len(prev_day) >= 10 else None
    pd_low = min(c["low"] for c in prev_day) if len(prev_day) >= 10 else None
    return a_high, a_low, pd_high, pd_low


def build_status_msg(candles):
    live_price = round(candles[-1]["close"], 1)
    closed = candles[:-1]
    prev_window = closed[-SWING_LOOKBACK:]
    closes = [x["close"] for x in closed]

    ema200 = calc_ema(closes, 200)
    rsi = calc_rsi(closes, 14)
    vwap = calc_session_vwap(closed)
    a_high, a_low, _, _ = get_asian_and_prev_day_levels(closed)

    swing_high = max(x["high"] for x in prev_window)
    swing_low = min(x["low"] for x in prev_window)
    key_high = max(swing_high, a_high) if a_high else swing_high
    key_low = min(swing_low, a_low) if a_low else swing_low

    trend = "BULLISH 🟢" if (ema200 and live_price > ema200) else "BEARISH 🔴"
    now_str = datetime.now(IST).strftime("%I:%M %p IST")

    return (
        f"📊 <b>BTCUSDT (15m) LIVE STATUS</b>\n\n"
        f"💰 <b>Price:</b> ${live_price}\n"
        f"📈 <b>Trend (200 EMA):</b> {trend}\n"
        f"• VWAP: ${round(vwap, 1)} | EMA200: ${round(ema200, 1)}\n"
        f"• RSI(14): {round(rsi, 1)}\n\n"
        f"🎯 <b>Sweep Watch Levels:</b>\n"
        f"• High: ${round(key_high, 1)} | Low: ${round(key_low, 1)}\n"
        f"🕒 {now_str}"
    )


def build_report_msg(candles):
    t24 = fetch_24h_ticker()
    live_price = round(candles[-1]["close"], 1)
    closed = candles[:-1]
    closes = [x["close"] for x in closed]

    ema200 = calc_ema(closes, 200)
    rsi = calc_rsi(closes, 14)
    vwap = calc_session_vwap(closed)
    atr = calc_atr(closed, 14)
    a_high, a_low, pd_high, pd_low = get_asian_and_prev_day_levels(closed)

    chg_pct = float(t24["priceChangePercent"])
    high_24 = float(t24["highPrice"])
    low_24 = float(t24["lowPrice"])
    vol_24 = float(t24["quoteVolume"]) / 1e9  # Billions USD

    bias = "BULLISH (Above VWAP & EMA200) 🟢" if (live_price > vwap and live_price > ema200) else \
           "BEARISH (Below VWAP & EMA200) 🔴" if (live_price < vwap and live_price < ema200) else \
           "MIXED / RANGE-BOUND 🟡"
    now_str = datetime.now(IST).strftime("%I:%M %p IST")

    return (
        f"📰 <b>BTCUSDT MARKET REPORT</b>\n\n"
        f"💰 <b>Price:</b> ${live_price} ({chg_pct:+.2f}%)\n"
        f"🧭 <b>Bias:</b> {bias}\n"
        f"• 24h High / Low: ${round(high_24, 1)} / ${round(low_24, 1)}\n"
        f"• 24h Volume: ${vol_24:.2f}B\n"
        f"• 15m ATR (Volatility): ${round(atr, 1)}\n"
        f"• RSI(14): {round(rsi, 1)} | VWAP: ${round(vwap, 1)}\n\n"
        f"📌 <b>Key Ranges:</b>\n"
        f"• Asian H/L: ${round(a_high, 1) if a_high else 'N/A'} / ${round(a_low, 1) if a_low else 'N/A'}\n"
        f"• Prev Day H/L: ${round(pd_high, 1) if pd_high else 'N/A'} / ${round(pd_low, 1) if pd_low else 'N/A'}\n"
        f"🕒 {now_str}"
    )


def build_levels_msg(candles):
    live_price = round(candles[-1]["close"], 1)
    closed = candles[:-1]
    prev_window = closed[-SWING_LOOKBACK:]
    vwap = calc_session_vwap(closed)
    a_high, a_low, pd_high, pd_low = get_asian_and_prev_day_levels(closed)
    s_high = max(x["high"] for x in prev_window)
    s_low = min(x["low"] for x in prev_window)

    return (
        f"🎯 <b>BTCUSDT KEY LIQUIDITY LEVELS</b>\n"
        f"Current Price: <b>${live_price}</b>\n\n"
        f"🔴 <b>Resistance / Sell Sweep Zones:</b>\n"
        f"• Prev Day High: ${round(pd_high, 1) if pd_high else 'N/A'}\n"
        f"• Asian High: ${round(a_high, 1) if a_high else 'N/A'}\n"
        f"• 4H Swing High: ${round(s_high, 1)}\n\n"
        f"⚪ <b>Mid-Point (VWAP):</b> ${round(vwap, 1)}\n\n"
        f"🟢 <b>Support / Buy Sweep Zones:</b>\n"
        f"• 4H Swing Low: ${round(s_low, 1)}\n"
        f"• Asian Low: ${round(a_low, 1) if a_low else 'N/A'}\n"
        f"• Prev Day Low: ${round(pd_low, 1) if pd_low else 'N/A'}"
    )


def build_risk_msg(candles):
    closed = candles[:-1]
    atr = calc_atr(closed, 14) or 200.0
    est_sl = round(atr + SL_BUFFER_USD, 1)
    return (
        f"⚖️ <b>BTCUSDT POSITION SIZE CALCULATOR</b>\n"
        f"Estimated 15m SL Distance: <b>${est_sl}</b> (ATR + Buffer)\n\n"
        f"• <b>$10 Risk</b> → {10 / est_sl:.4f} BTC\n"
        f"• <b>$25 Risk</b> → {25 / est_sl:.4f} BTC\n"
        f"• <b>$50 Risk</b> → {50 / est_sl:.4f} BTC\n"
        f"• <b>$100 Risk</b> → {100 / est_sl:.4f} BTC\n\n"
        f"<i>Formula: Risk ($) ÷ SL Distance ($) = BTC Qty</i>"
    )


def build_backtest_msg(candles):
    """Pichle ~7 din (700 closed 15m candles) par strategy backtest karta hai."""
    closed = candles[:-1]
    total = tp1_hits = tp2_hits = sl_hits = open_trades = 0

    for i in range(210, len(closed) - 1):
        c = closed[i]
        prev_win = closed[i - SWING_LOOKBACK:i]
        closes_sub = [x["close"] for x in closed[:i + 1]]
        rsi = calc_rsi(closes_sub[-60:], 14)
        if rsi is None:
            continue

        avg_vol = sum(x["volume"] for x in prev_win) / len(prev_win)
        s_low = min(x["low"] for x in prev_win)
        s_high = max(x["high"] for x in prev_win)
        rng = c["high"] - c["low"]
        if rng <= 0 or c["volume"] < avg_vol * MIN_VOL_MULT:
            continue

        l_wick = min(c["open"], c["close"]) - c["low"]
        u_wick = c["high"] - max(c["open"], c["close"])

        side = None
        if c["low"] < s_low and c["close"] > s_low and (l_wick / rng) >= MIN_WICK_RATIO and rsi <= 42.0:
            side = "BUY"
            entry = c["close"]
            sl = c["low"] - SL_BUFFER_USD
            risk = entry - sl
            tp1, tp2 = entry + risk, entry + risk * 2
        elif c["high"] > s_high and c["close"] < s_high and (u_wick / rng) >= MIN_WICK_RATIO and rsi >= 58.0:
            side = "SELL"
            entry = c["close"]
            sl = c["high"] + SL_BUFFER_USD
            risk = sl - entry
            tp1, tp2 = entry - risk, entry - risk * 2

        if not side or risk <= 0:
            continue

        total += 1
        hit_tp1 = False
        outcome = "OPEN"

        for f in closed[i + 1:]:
            if side == "BUY":
                if not hit_tp1 and f["low"] <= sl:
                    outcome = "SL"
                    break
                if f["high"] >= tp1:
                    hit_tp1 = True
                if hit_tp1 and f["high"] >= tp2:
                    outcome = "TP2"
                    break
                if hit_tp1 and f["low"] <= entry:  # BE hit after TP1
                    outcome = "TP1_BE"
                    break
            else:
                if not hit_tp1 and f["high"] >= sl:
                    outcome = "SL"
                    break
                if f["low"] <= tp1:
                    hit_tp1 = True
                if hit_tp1 and f["low"] <= tp2:
                    outcome = "TP2"
                    break
                if hit_tp1 and f["high"] >= entry:
                    outcome = "TP1_BE"
                    break

        if outcome == "TP2":
            tp1_hits += 1
            tp2_hits += 1
        elif outcome == "TP1_BE":
            tp1_hits += 1
        elif outcome == "SL":
            sl_hits += 1
        else:
            open_trades += 1

    decided = tp1_hits + sl_hits
    win_rate = round((tp1_hits / decided) * 100, 1) if decided > 0 else 0.0

    return (
        f"🧪 <b>BTCUSDT 15m BACKTEST (Last ~7 Days)</b>\n\n"
        f"• Total Signals: <b>{total}</b>\n"
        f"• ✅ TP1 Hit (Win): <b>{tp1_hits}</b>\n"
        f"• 🚀 TP2 Full Target: <b>{tp2_hits}</b>\n"
        f"• ❌ SL Hit: <b>{sl_hits}</b>\n"
        f"• ⏳ Still Open: <b>{open_trades}</b>\n\n"
        f"🏆 <b>TP1 Win Rate: {win_rate}%</b>\n"
        f"<i>(Rule: TP1 par 55% book + SL to Breakeven)</i>"
    )


def process_telegram_commands(candles):
    """Pending Telegram commands (/status, /backtest, /report, /levels, /risk) check karke reply karta hai."""
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    try:
        r = requests.get(url, params={"timeout": 2}, timeout=10)
        if r.status_code != 200:
            return
        updates = r.json().get("result", [])
        if not updates:
            return

        max_id = updates[-1]["update_id"]
        handled_cmds = set()

        for upd in updates:
            msg = upd.get("message") or upd.get("channel_post") or {}
            text = (msg.get("text") or "").strip().lower()
            cid = msg.get("chat", {}).get("id")
            if not cid or not text.startswith("/"):
                continue

            cmd = text.split()[0].split("@")[0]
            if (cid, cmd) in handled_cmds:
                continue
            handled_cmds.add((cid, cmd))

            if cmd in ("/status", "/btc", "/start"):
                send_telegram(build_status_msg(candles), chat_id=cid)
            elif cmd == "/backtest":
                send_telegram(build_backtest_msg(candles), chat_id=cid)
            elif cmd == "/report":
                send_telegram(build_report_msg(candles), chat_id=cid)
            elif cmd == "/levels":
                send_telegram(build_levels_msg(candles), chat_id=cid)
            elif cmd == "/risk":
                send_telegram(build_risk_msg(candles), chat_id=cid)

        # Acknowledge updates taaki next run mein repeat na hon
        requests.get(url, params={"offset": max_id + 1, "timeout": 0}, timeout=10)
    except Exception as e:
        print(f"[Command Error] {e}", flush=True)
        raise


def load_last_processed_timestamp(closed_candles):
    if not closed_candles:
        raise RuntimeError("Exchange returned no closed 15m candles")
    if not STATE_FILE.exists():
        baseline = closed_candles[0]["open_time"] - INTERVAL_MS
        print(
            f"[State] No saved candle state found; starting catch-up at "
            f"{baseline} ({len(closed_candles)} closed candles available)",
            flush=True,
        )
        return baseline
    try:
        saved = json.loads(STATE_FILE.read_text())
        timestamp = saved["last_processed_open_time"]
        if not isinstance(timestamp, int) or timestamp < 0:
            raise ValueError("timestamp must be a non-negative integer")
        return timestamp
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
        raise RuntimeError(f"Invalid candle state file {STATE_FILE}: {e}") from e


def save_last_processed_timestamp(timestamp):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = STATE_FILE.with_suffix(".tmp")
    temporary_file.write_text(json.dumps({"last_processed_open_time": timestamp}) + "\n")
    temporary_file.replace(STATE_FILE)


def get_unprocessed_candles(closed, last_processed):
    if last_processed > closed[-1]["open_time"]:
        raise RuntimeError("Saved candle timestamp is newer than the latest closed exchange candle")
    if last_processed < closed[0]["open_time"] - INTERVAL_MS:
        raise RuntimeError("Saved candle timestamp is older than fetched history; refusing to skip missing candles")
    pending = [c for c in closed if c["open_time"] > last_processed]
    expected_timestamp = last_processed + INTERVAL_MS
    for candle in pending:
        if candle["open_time"] != expected_timestamp:
            raise RuntimeError(f"Missing closed candle at {expected_timestamp}; refusing to skip it")
        expected_timestamp += INTERVAL_MS
    return pending


def evaluate_candle(history, c, now_str):
    if len(history) <= SWING_LOOKBACK:
        print(f"[{now_str}] candle={c['open_time']} skipped: insufficient prior candles", flush=True)
        return None

    prev_window = history[-(SWING_LOOKBACK + 1):-1]
    closes = [x["close"] for x in history]
    ema200 = calc_ema(closes, 200)
    rsi = calc_rsi(closes, 14)
    vwap = calc_session_vwap(history)
    a_high, a_low, _, _ = get_asian_and_prev_day_levels(history)
    swing_low = min(x["low"] for x in prev_window)
    swing_high = max(x["high"] for x in prev_window)
    avg_vol = sum(x["volume"] for x in prev_window) / len(prev_window)
    candle_range = c["high"] - c["low"]
    if candle_range <= 0:
        print(f"[{now_str}] candle={c['open_time']} skipped: non-positive candle range", flush=True)
        return None
    if None in (ema200, rsi, vwap):
        print(f"[{now_str}] candle={c['open_time']} skipped: indicator unavailable", flush=True)
        return None

    lower_wick = min(c["open"], c["close"]) - c["low"]
    upper_wick = c["high"] - max(c["open"], c["close"])
    volume_ratio = c["volume"] / avg_vol if avg_vol else float("inf")
    candidates = [
        ("BUY", "swing_low", swing_low, c["low"] < swing_low, c["close"] > swing_low,
         lower_wick / candle_range, volume_ratio >= MIN_VOL_MULT, rsi <= 42.0),
    ]
    if a_low is not None and a_low != swing_low:
        candidates.append(
            ("BUY", "asian_low", a_low, c["low"] < a_low, c["close"] > a_low,
             lower_wick / candle_range, volume_ratio >= MIN_VOL_MULT, rsi <= 42.0)
        )
    candidates.append(
        ("SELL", "swing_high", swing_high, c["high"] > swing_high, c["close"] < swing_high,
         upper_wick / candle_range, volume_ratio >= MIN_VOL_MULT, rsi >= 58.0)
    )
    if a_high is not None and a_high != swing_high:
        candidates.append(
            ("SELL", "asian_high", a_high, c["high"] > a_high, c["close"] < a_high,
             upper_wick / candle_range, volume_ratio >= MIN_VOL_MULT, rsi >= 58.0)
        )

    matches = []
    for side, label, level, swept, reclaimed, wick_ratio, vol_ok, rsi_ok in candidates:
        failures = []
        if not swept:
            failures.append("no sweep")
        if not reclaimed:
            failures.append("no reclaim")
        if wick_ratio < MIN_WICK_RATIO:
            failures.append(f"wick {wick_ratio:.2f} < {MIN_WICK_RATIO:.2f}")
        if not vol_ok:
            failures.append(f"volume {volume_ratio:.2f}x < {MIN_VOL_MULT:.2f}x")
        if not rsi_ok:
            failures.append(f"RSI {rsi:.1f} outside {side} threshold")
        state = "accepted" if not failures else "rejected: " + ", ".join(failures)
        print(f"[{now_str}] candle={c['open_time']} {side} {label} {state}", flush=True)
        if not failures:
            matches.append((side, level, label))

    if not matches:
        return None

    side, level, label = matches[0]
    if len(matches) > 1:
        selected = ", ".join(f"{match[0]} {match[2]}" for match in matches[1:])
        print(
            f"[{now_str}] candle={c['open_time']} selected {side} {label}; "
            f"also valid but not emitted (one alert per candle): {selected}",
            flush=True,
        )
    entry = round(c["close"], 1)
    if side == "BUY":
        sl = round(c["low"] - SL_BUFFER_USD, 1)
        risk = entry - sl
        if risk <= 0:
            print(f"[{now_str}] candle={c['open_time']} skipped: non-positive BUY risk", flush=True)
            return None
        rr1 = round(entry + risk, 1)
        tp1 = round(min(vwap, rr1), 1) if vwap > entry + (risk * 0.6) else rr1
        tp2 = round(entry + risk * 2, 1)
    else:
        sl = round(c["high"] + SL_BUFFER_USD, 1)
        risk = sl - entry
        if risk <= 0:
            print(f"[{now_str}] candle={c['open_time']} skipped: non-positive SELL risk", flush=True)
            return None
        rr1 = round(entry - risk, 1)
        tp1 = round(max(vwap, rr1), 1) if vwap < entry - (risk * 0.6) else rr1
        tp2 = round(entry - risk * 2, 1)
    return {
        "side": side,
        "level_label": label,
        "entry": entry,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "risk": round(risk, 1),
        "level": round(level, 1),
        "vwap": vwap,
        "ema200": ema200,
        "rsi": rsi,
        "volume_ratio": volume_ratio,
    }


def send_signal(sig, now_str):
    emoji = "🟢" if sig["side"] == "BUY" else "🔴"
    send_telegram(
        f"{emoji} <b>BTCUSDT 15m {sig['side']} SIGNAL</b>\n"
        f"<i>Liquidity Sweep + Reclaim ({sig['level_label']})</i>\n\n"
        f"📍 <b>Entry:</b> {sig['entry']}\n"
        f"🛑 <b>SL:</b> {sig['sl']} (Risk: ${sig['risk']})\n"
        f"🎯 <b>TP1 (Book 55% + SL to BE):</b> {sig['tp1']}\n"
        f"🎯 <b>TP2 (Runner 45%):</b> {sig['tp2']}\n\n"
        f"📊 <b>Confluence:</b>\n"
        f"• Swept Level: {sig['level']} ({sig['level_label']})\n"
        f"• VWAP: {round(sig['vwap'], 1)} | EMA200: {round(sig['ema200'], 1)}\n"
        f"• RSI(14): {round(sig['rsi'], 1)} | Vol: {sig['volume_ratio']:.2f}x\n"
        f"🕒 {now_str}"
    )


def run_scan():
    candles = fetch_candles(limit=750)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    closed = [c for c in candles if c["open_time"] + INTERVAL_MS <= now_ms]
    if not closed:
        raise RuntimeError("Exchange returned no closed 15m candles")

    # Reply to user commands and manual dispatches before scanning market signals.
    process_telegram_commands(candles)
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        send_telegram(build_status_msg(candles))

    last_processed = load_last_processed_timestamp(closed)
    pending = get_unprocessed_candles(closed, last_processed)
    if not pending:
        print(f"No new closed candles after {last_processed}", flush=True)
        return

    for c in pending:
        index = closed.index(c)
        history = closed[:index + 1]
        now_str = datetime.fromtimestamp(c["open_time"] / 1000, tz=IST).strftime("%I:%M %p IST")
        sig = evaluate_candle(history, c, now_str)
        if sig:
            send_signal(sig, now_str)
        else:
            print(f"[{now_str}] candle={c['open_time']} scanned: no setup", flush=True)
        save_last_processed_timestamp(c["open_time"])


if __name__ == "__main__":
    run_scan()
