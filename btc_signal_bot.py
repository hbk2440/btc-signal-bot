import os
import time
import threading
import requests
from datetime import datetime, timezone, timedelta

# --- 1. TELEGRAM SETTINGS (Pre-filled) ---
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9255769313:AAGgU9HbVLTH_TaE95f8z6JWlsgYwX7lXWI")
CHAT_ID = os.environ.get("CHAT_ID", "7441851283")

# --- 2. 15M STRATEGY SETTINGS ---
SYMBOL = "BTCUSDT"
INTERVAL = "15m"                 # 15-minute chart
CHECK_EVERY_SEC = 20             # Har 20 sec mein nayi closed 15m candle check karega
SWING_LOOKBACK = 16              # Pichle 16 candles (4 hours) ka Swing High/Low
SL_BUFFER_USD = 180.0            # 15m wick ke aage $180 ka safety buffer
MIN_WICK_RATIO = 0.35            # Rejection wick kam se kam 35% honi chahiye
MIN_VOL_MULT = 1.15              # Volume 16-candle average se 1.15x zyada ho

# Testing ke liye False (24x7 ON). Live trading mein sirf London/NY ke liye True kar dein.
USE_SESSION_FILTER = False
SKIP_WEEKENDS = False            # Testing ke liye False; live mein True kar sakte hain

BINANCE_URL = "https://data-api.binance.vision/api/v3/klines"
IST = timezone(timedelta(hours=5, minutes=30))


def send_telegram(msg, chat_id=None):
    target_chat = str(chat_id or CHAT_ID)
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {"chat_id": target_chat, "text": msg, "parse_mode": "HTML"}
    try:
        r = requests.post(url, json=payload, timeout=15)
        if r.status_code != 200:
            print(f"[Telegram Error] {r.status_code}: {r.text[:120]}", flush=True)
    except Exception as e:
        print(f"[Telegram Exception] {e}", flush=True)


def fetch_candles(limit=300):
    params = {"symbol": SYMBOL, "interval": INTERVAL, "limit": limit}
    r = requests.get(BINANCE_URL, params=params, timeout=15)
    r.raise_for_status()
    raw = r.json()
    candles = []
    for k in raw:
        candles.append({
            "open_time": int(k[0]),
            "open": float(k[1]),
            "high": float(k[2]),
            "low": float(k[3]),
            "close": float(k[4]),
            "volume": float(k[5]),
        })
    return candles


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
    gains, losses = [], []
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period

    for i in range(period + 1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gain = max(diff, 0.0)
        loss = max(-diff, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def calc_session_vwap(candles):
    """Daily UTC 00:00 se reset hone wala Session VWAP."""
    last_dt = datetime.fromtimestamp(candles[-1]["open_time"] / 1000, tz=timezone.utc)
    day_start = last_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    day_start_ms = int(day_start.timestamp() * 1000)

    cum_pv = 0.0
    cum_vol = 0.0
    for c in candles:
        if c["open_time"] >= day_start_ms:
            tp = (c["high"] + c["low"] + c["close"]) / 3.0
            cum_pv += tp * c["volume"]
            cum_vol += c["volume"]
    return (cum_pv / cum_vol) if cum_vol > 0 else None


def get_asian_high_low(candles):
    """Asian Session: 00:00 - 07:00 UTC (5:30 AM - 12:30 PM IST)."""
    last_dt = datetime.fromtimestamp(candles[-1]["open_time"] / 1000, tz=timezone.utc)
    day_start = last_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    asian_end = day_start + timedelta(hours=7)

    s_ms = int(day_start.timestamp() * 1000)
    e_ms = int(asian_end.timestamp() * 1000)

    asian_candles = [c for c in candles if s_ms <= c["open_time"] < e_ms]
    if len(asian_candles) < 3:
        return None, None
    return max(c["high"] for c in asian_candles), min(c["low"] for c in asian_candles)


def is_valid_trading_time():
    now_ist = datetime.now(IST)
    if SKIP_WEEKENDS and now_ist.weekday() >= 5:
        return False, "Weekend"

    if not USE_SESSION_FILTER:
        return True, "24x7 Mode"

    mins = now_ist.hour * 60 + now_ist.minute
    london = (12 * 60 + 30) <= mins <= (15 * 60 + 30)
    ny = (18 * 60 + 30) <= mins <= (22 * 60 + 30)

    if london:
        return True, "London Session"
    if ny:
        return True, "NY Session"
    return False, "Off-Session"


def get_market_snapshot():
    """Live /btc command ke liye current market status banata hai."""
    candles = fetch_candles(limit=300)
    live_price = round(candles[-1]["close"], 1)
    closed = candles[:-1]
    prev_window = closed[-SWING_LOOKBACK:]

    closes = [x["close"] for x in closed]
    ema200 = calc_ema(closes, 200)
    rsi = calc_rsi(closes, 14)
    vwap = calc_session_vwap(closed)
    asian_high, asian_low = get_asian_high_low(closed)

    swing_high = max(x["high"] for x in prev_window)
    swing_low = min(x["low"] for x in prev_window)
    key_high = max(swing_high, asian_high) if asian_high else swing_high
    key_low = min(swing_low, asian_low) if asian_low else swing_low

    active, sess = is_valid_trading_time()
    trend = "BULLISH 🟢" if (ema200 and live_price > ema200) else "BEARISH 🔴"
    now_str = datetime.now(IST).strftime("%I:%M %p IST")

    return (
        f"📊 <b>BTCUSDT ({INTERVAL}) LIVE STATUS</b>\n\n"
        f"💰 <b>Price:</b> ${live_price}\n"
        f"📈 <b>Trend (200 EMA):</b> {trend}\n"
        f"• VWAP: ${round(vwap, 1) if vwap else 'N/A'}\n"
        f"• EMA 200: ${round(ema200, 1) if ema200 else 'N/A'}\n"
        f"• RSI (14): {round(rsi, 1) if rsi else 'N/A'}\n\n"
        f"🎯 <b>Sweep Watch Levels:</b>\n"
        f"• Resistance / High: ${round(key_high, 1)}\n"
        f"• Support / Low: ${round(key_low, 1)}\n\n"
        f"🕒 {now_str} | Mode: <b>{sess}</b> ({'ACTIVE' if active else 'PAUSED'})"
    )


def command_listener():
    """Background thread jo Telegram par /btc aur /status commands sunta hai."""
    offset = None
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates"
    while True:
        try:
            params = {"timeout": 25}
            if offset is not None:
                params["offset"] = offset
            r = requests.get(url, params=params, timeout=30)
            if r.status_code == 200:
                data = r.json()
                for upd in data.get("result", []):
                    offset = upd["update_id"] + 1
                    msg = upd.get("message") or upd.get("channel_post") or {}
                    text = (msg.get("text") or "").strip().lower()
                    cid = msg.get("chat", {}).get("id")
                    if cid and text.startswith(("/btc", "/status", "/start")):
                        reply = get_market_snapshot()
                        send_telegram(reply, chat_id=cid)
        except Exception as e:
            print(f"[Command Listener Error] {e}", flush=True)
            time.sleep(5)


def analyze_signal(candles):
    # Closed 15m candle (candles[-2]) check karenge
    closed = candles[:-1]
    c = closed[-1]
    prev_window = closed[-(SWING_LOOKBACK + 1):-1]

    closes = [x["close"] for x in closed]
    vols = [x["volume"] for x in prev_window]

    ema200 = calc_ema(closes, 200)
    rsi = calc_rsi(closes, 14)
    vwap = calc_session_vwap(closed)
    asian_high, asian_low = get_asian_high_low(closed)

    if None in (ema200, rsi, vwap):
        return None

    swing_low = min(x["low"] for x in prev_window)
    swing_high = max(x["high"] for x in prev_window)
    avg_vol = sum(vols) / len(vols)

    key_low = min(swing_low, asian_low) if asian_low else swing_low
    key_high = max(swing_high, asian_high) if asian_high else swing_high

    candle_range = c["high"] - c["low"]
    if candle_range <= 0:
        return None

    lower_wick = min(c["open"], c["close"]) - c["low"]
    upper_wick = c["high"] - max(c["open"], c["close"])
    vol_ok = c["volume"] >= (avg_vol * MIN_VOL_MULT)

    # --- BUY: Liquidity Sweep Below Low + Reclaim ---
    buy_sweep = (c["low"] < key_low) and (c["close"] > key_low)
    buy_wick = (lower_wick / candle_range) >= MIN_WICK_RATIO
    buy_rsi = rsi <= 42.0

    if buy_sweep and buy_wick and vol_ok and buy_rsi:
        entry = round(c["close"], 1)
        sl = round(c["low"] - SL_BUFFER_USD, 1)
        risk = entry - sl
        if risk <= 0:
            return None

        rr1_tp = round(entry + risk, 1)
        tp1 = round(min(vwap, rr1_tp), 1) if vwap > entry + (risk * 0.6) else rr1_tp
        tp2 = round(entry + (risk * 2.0), 1)

        return {
            "side": "BUY",
            "entry": entry,
            "sl": sl,
            "tp1": tp1,
            "tp2": tp2,
            "risk": round(risk, 1),
            "rsi": round(rsi, 1),
            "vwap": round(vwap, 1),
            "ema200": round(ema200, 1),
            "level": round(key_low, 1),
            "vol_x": round(c["volume"] / avg_vol, 2),
        }

    # --- SELL: Liquidity Sweep Above High + Reclaim ---
    sell_sweep = (c["high"] > key_high) and (c["close"] < key_high)
    sell_wick = (upper_wick / candle_range) >= MIN_WICK_RATIO
    sell_rsi = rsi >= 58.0

    if sell_sweep and sell_wick and vol_ok and sell_rsi:
        entry = round(c["close"], 1)
        sl = round(c["high"] + SL_BUFFER_USD, 1)
        risk = sl - entry
        if risk <= 0:
            return None

        rr1_tp = round(entry - risk, 1)
        tp1 = round(max(vwap, rr1_tp), 1) if vwap < entry - (risk * 0.6) else rr1_tp
        tp2 = round(entry - (risk * 2.0), 1)

        return {
            "side": "SELL",
            "entry": entry,
            "sl": sl,
            "tp1": tp1,
            "tp2": tp2,
            "risk": round(risk, 1),
            "rsi": round(rsi, 1),
            "vwap": round(vwap, 1),
            "ema200": round(ema200, 1),
            "level": round(key_high, 1),
            "vol_x": round(c["volume"] / avg_vol, 2),
        }

    return None


def main():
    print("BTCUSDT 15m Signal Bot Started...", flush=True)
    send_telegram(
        f"🟢 <b>BTCUSDT 15m Liquidity Sweep Bot Started</b>\n"
        f"Mode: <b>{'London/NY Filter ON' if USE_SESSION_FILTER else '24x7 Testing Mode'}</b>\n"
        f"Live status ke liye <b>/btc</b> bhejein."
    )

    t = threading.Thread(target=command_listener, daemon=True)
    t.start()

    last_processed_candle = None

    while True:
        try:
            active, session_name = is_valid_trading_time()
            if not active:
                time.sleep(60)
                continue

            candles = fetch_candles(limit=300)
            closed_time = candles[-2]["open_time"]

            if closed_time != last_processed_candle:
                last_processed_candle = closed_time
                sig = analyze_signal(candles)

                now_str = datetime.now(IST).strftime("%I:%M %p IST")
                if sig:
                    emoji = "🟢" if sig["side"] == "BUY" else "🔴"
                    msg = (
                        f"{emoji} <b>BTCUSDT {INTERVAL} {sig['side']} SIGNAL</b>\n"
                        f"<i>Liquidity Sweep + Reclaim ({session_name})</i>\n\n"
                        f"📍 <b>Entry:</b> {sig['entry']}\n"
                        f"🛑 <b>SL:</b> {sig['sl']} (Risk: ${sig['risk']})\n"
                        f"🎯 <b>TP1 (Book 55% + SL to BE):</b> {sig['tp1']}\n"
                        f"🎯 <b>TP2 (Runner 45%):</b> {sig['tp2']}\n\n"
                        f"📊 <b>Confluence:</b>\n"
                        f"• Swept Level: {sig['level']}\n"
                        f"• VWAP: {sig['vwap']} | EMA200: {sig['ema200']}\n"
                        f"• RSI(14): {sig['rsi']} | Vol: {sig['vol_x']}x\n"
                        f"🕒 {now_str}"
                    )
                    send_telegram(msg)
                    print(f"[{now_str}] Signal Sent: {sig['side']} @ {sig['entry']}", flush=True)
                else:
                    print(f"[{now_str}] Scanned closed {INTERVAL} candle ({session_name}) - No setup.", flush=True)

        except Exception as e:
            print(f"[Loop Error] {e}", flush=True)

        time.sleep(CHECK_EVERY_SEC)


if __name__ == "__main__":
    main()
