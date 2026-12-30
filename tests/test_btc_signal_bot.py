import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("CHAT_ID", "test-chat")

import btc_signal_bot as bot


class CandleStateTests(unittest.TestCase):
    def test_load_save_and_selects_every_new_candle(self):
        candles = [{"open_time": timestamp} for timestamp in (900_000, 1_800_000, 2_700_000)]
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            with patch.object(bot, "STATE_FILE", state_path):
                self.assertEqual(
                    bot.load_last_processed_timestamp(candles),
                    0,
                )
                self.assertEqual(bot.get_unprocessed_candles(candles, 0), candles)
                bot.save_last_processed_timestamp(900_000)
                self.assertEqual(bot.load_last_processed_timestamp(candles), 900_000)
                self.assertEqual(bot.get_unprocessed_candles(candles, 900_000), candles[1:])

    def test_fails_if_state_is_older_than_available_exchange_history(self):
        candles = [{"open_time": timestamp} for timestamp in (1_800_000, 2_700_000)]
        with self.assertRaisesRegex(RuntimeError, "older than fetched history"):
            bot.get_unprocessed_candles(candles, 0)

    def test_fails_instead_of_skipping_a_gap_between_closed_candles(self):
        candles = [{"open_time": timestamp} for timestamp in (900_000, 2_700_000)]
        with self.assertRaisesRegex(RuntimeError, "Missing closed candle"):
            bot.get_unprocessed_candles(candles, 0)


class SignalFilterTests(unittest.TestCase):
    def test_asian_sweep_is_checked_separately_from_swing_level(self):
        history = [
            {"open_time": i * bot.INTERVAL_MS, "open": 100, "high": 105, "low": 95,
             "close": 100, "volume": 1}
            for i in range(16)
        ]
        candle = {"open_time": 16 * bot.INTERVAL_MS, "open": 98, "high": 100, "low": 89,
                  "close": 94, "volume": 2}
        history.append(candle)
        with (
            patch.object(bot, "calc_ema", return_value=100),
            patch.object(bot, "calc_rsi", return_value=40),
            patch.object(bot, "calc_session_vwap", return_value=80),
            patch.object(bot, "get_asian_and_prev_day_levels", return_value=(None, 90, None, None)),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            signal = bot.evaluate_candle(history, candle, "12:00 PM IST")

        self.assertEqual(signal["side"], "BUY")
        self.assertEqual(signal["level_label"], "asian_low")
        self.assertIn("BUY swing_low rejected: no reclaim", output.getvalue())
        self.assertIn("BUY asian_low accepted", output.getvalue())


class TelegramTests(unittest.TestCase):
    def test_rejected_send_fails_instead_of_reporting_success(self):
        response = unittest.mock.Mock(status_code=200)
        response.json.return_value = {"ok": False, "description": "chat not found"}
        with patch.object(bot.requests, "post", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "chat not found"):
                bot.send_telegram("message")
        response.raise_for_status.assert_called_once()

    def test_successful_send_logs_confirmation(self):
        response = unittest.mock.Mock(status_code=200)
        response.json.return_value = {"ok": True}
        with patch.object(bot.requests, "post", return_value=response):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                bot.send_telegram("message")
        self.assertIn("[TG Sent]", output.getvalue())


if __name__ == "__main__":
    unittest.main()
