import os
import requests
from datetime import datetime, timezone, timedelta

# Secrets GitHub Actions se automatically aayenge (code 100% safe hai)
BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

SYMBOL = "BTCUSDT"
INTERVAL = "15m"
SWING_LOOKBACK = 16
SL_BUFFER_USD = 180.0
MIN_WICK_RATIO = 0.35
MIN_VOL_MULT = 1.15

BINANCE_URL = "https://data-api.binance.vision/api/v3/klines"
IST = timezone(timedelta(hours=5, minutes=30))


def send_telegram(msg):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {"chat_id": str(CHAT_ID), "text": msg, "parse_mode": "HTML"}
    r = requests.post(url, json=payload, timeout=15)
    print(f"Telegram status: {r.status_code}", flush=True)


def fetch_candles(limit=300):
    r = requests.get(BINANCE_URL, params={"symbol": SYMBOL, "interval": INTERVAL, "limit": limit}, timeout=15)
    r.raise_for_status()
    return [{
        "open_time": int(k[0]),
        "open": float(k[1]),
        "high": float(k[2]),
        "low": float(k[3]),
        "close": float(k[4]),
        "volume": float(k[5]),
    } for k in r.json()]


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


def calc_session_vwap(candles):
    last_dt = datetime.fromtimestamp(candles[-1]["open_time"] / 1000, tz=timezone.utc)
    day_start_ms = int(last_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    cum_pv = cum_vol = 0.0
    for c in candles:
        if c["open_time"] >= day_start_ms:
            cum_pv += ((c["high"] + c["low"] + c["close"]) / 3.0) * c["volume"]
            cum_vol += c["volume"]
    return (cum_pv / cum_vol) if cum_vol > 0 else None


def get_asian_high_low(candles):
    last_dt = datetime.fromtimestamp(candles[-1]["open_time"] / 1000, tz=timezone.utc)
    day_start = last_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    s_ms = int(day_start.timestamp() * 1000)
    e_ms = int((day_start + timedelta(hours=7)).timestamp() * 1000)
    asian = [c for c in candles if s_ms <= c["open_time"] < e_ms]
    if len(asian) < 3:
        return None, None
    return max(c["high"] for c in asian), min(c["low"] for c in asian)


def run_scan():
    candles = fetch_candles(limit=300)
    closed = candles[:-1]
    c = closed[-1]
    prev_window = closed[-(SWING_LOOKBACK + 1):-1]

    closes = [x["close"] for x in closed]
    vols = [x["volume"] for x in prev_window]

    ema200 = calc_ema(closes, 200)
    rsi = calc_rsi(closes, 14)
    vwap = calc_session_vwap(closed)
    asian_high, asian_low = get_asian_high_low(closed)

    swing_low = min(x["low"] for x in prev_window)
    swing_high = max(x["high"] for x in prev_window)
    avg_vol = sum(vols) / len(vols)

    key_low = min(swing_low, asian_low) if asian_low else swing_low
    key_high = max(swing_high, asian_high) if asian_high else swing_high

    now_str = datetime.now(IST).strftime("%I:%M %p IST")
    live_price = round(candles[-1]["close"], 1)

    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        trend = "BULLISH 🟢" if (ema200 and live_price > ema200) else "BEARISH 🔴"
        send_telegram(
            f"📊 <b>BTCUSDT (15m) LIVE STATUS</b>\n\n"
            f"💰 <b>Price:</b> ${live_price}\n"
            f"📈 <b>Trend (200 EMA):</b> {trend}\n"
            f"• VWAP: ${round(vwap, 1)} | EMA200: ${round(ema200, 1)}\n"
            f"• RSI(14): {round(rsi, 1)}\n"
            f"🎯 <b>Watch Levels:</b> High ${round(key_high, 1)} | Low ${round(key_low, 1)}\n"
            f"🕒 {now_str} (Unlimited Free GitHub Actions)"
        )

    candle_range = c["high"] - c["low"]
    if candle_range <= 0 or None in (ema200, rsi, vwap):
        print(f"[{now_str}] No setup.", flush=True)
        return

    lower_wick = min(c["open"], c["close"]) - c["low"]
    upper_wick = c["high"] - max(c["open"], c["close"])
    vol_ok = c["volume"] >= (avg_vol * MIN_VOL_MULT)

    sig = None

    if (c["low"] < key_low) and (c["close"] > key_low) and (lower_wick / candle_range >= MIN_WICK_RATIO) and vol_ok and (rsi <= 42.0):
        entry = round(c["close"], 1)
        sl = round(c["low"] - SL_BUFFER_USD, 1)
        risk = entry - sl
        if risk > 0:
            rr1 = round(entry + risk, 1)
            tp1 = round(min(vwap, rr1), 1) if vwap > entry + (risk * 0.6) else rr1
            sig = {"side": "BUY", "entry": entry, "sl": sl, "tp1": tp1, "tp2": round(entry + risk * 2, 1), "risk": round(risk, 1), "level": round(key_low, 1)}

    elif (c["high"] > key_high) and (c["close"] < key_high) and (upper_wick / candle_range >= MIN_WICK_RATIO) and vol_ok and (rsi >= 58.0):
        entry = round(c["close"], 1)
        sl = round(c["high"] + SL_BUFFER_USD, 1)
        risk = sl - entry
        if risk > 0:
            rr1 = round(entry - risk, 1)
            tp1 = round(max(vwap, rr1), 1) if vwap < entry - (risk * 0.6) else rr1
            sig = {"side": "SELL", "entry": entry, "sl": sl, "tp1": tp1, "tp2": round(entry - risk * 2, 1), "risk": round(risk, 1), "level": round(key_high, 1)}

    if sig:
        emoji = "🟢" if sig["side"] == "BUY" else "🔴"
        send_telegram(
            f"{emoji} <b>BTCUSDT 15m {sig['side']} SIGNAL</b>\n"
            f"<i>Liquidity Sweep + Reclaim</i>\n\n"
            f"📍 <b>Entry:</b> {sig['entry']}\n"
            f"🛑 <b>SL:</b> {sig['sl']} (Risk: ${sig['risk']})\n"
            f"🎯 <b>TP1 (Book 55% + SL to BE):</b> {sig['tp1']}\n"
            f"🎯 <b>TP2 (Runner 45%):</b> {sig['tp2']}\n\n"
            f"📊 <b>Confluence:</b>\n"
            f"• Swept Level: {sig['level']}\n"
            f"• VWAP: {round(vwap, 1)} | EMA200: {round(ema200, 1)}\n"
            f"• RSI(14): {round(rsi, 1)} | Vol: {round(c['volume'] / avg_vol, 2)}x\n"
            f"🕒 {now_str}"
        )
        print(f"[{now_str}] Signal Sent: {sig['side']} @ {sig['entry']}", flush=True)
    else:
        print(f"[{now_str}] Scanned 15m candle (Price: {live_price}) - No setup.", flush=True)


if __name__ == "__main__":
    run_scan()
