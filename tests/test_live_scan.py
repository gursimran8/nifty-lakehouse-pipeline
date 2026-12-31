"""Tests for live_scan.py, with made-up candles and small settings that are easy to follow."""

from datetime import datetime, timedelta

import pandas as pd

from fetch_data import IST
from live_candles import Candle
from live_scan import (
    Scanner,
    candles_from_days,
    candles_from_minutes,
    load_settings,
    scan_stored,
)

TOKEN = 738561
AFTER_CLOSE = datetime(2026, 12, 31, 16, 0, tzinfo=IST)
SETTINGS = {
    "scan_a": {"average_candles": 3, "breakout_candles": 2},
    "scan_b": {"average_candles": 3, "volume_times": 1.5},
    "exit_rule": {"average_candles": 3},
}


def make_candles(closes: list[float], volumes: list[int] | None = None) -> list[Candle]:
    """Make 1-minute candles from 9:15. Each opens 1 below its close, and closes at its high."""
    first = datetime(2026, 12, 31, 9, 15, tzinfo=IST)
    volumes = volumes or [100] * len(closes)
    return [
        Candle(TOKEN, 1, first + timedelta(minutes=i), close - 1, close, close - 2, close, volume)
        for i, (close, volume) in enumerate(zip(closes, volumes, strict=True))
    ]


def short(marks: list) -> list[tuple]:
    return [(m.rule, f"{m.matched_at:%H:%M}", f"{m.marked_at:%H:%M}", m.price) for m in marks]


def test_mark_is_on_the_open_of_the_next_candle():
    # 9:18 breaks above the two highs before it, so the mark goes on 9:19, at its open
    candles = make_candles([100, 100, 99, 105, 103])
    assert short(scan_stored(candles, SETTINGS, AFTER_CLOSE)) == [("Scan A", "09:18", "09:19", 102)]


def test_match_waits_until_the_next_candle_opens():
    scanner = Scanner(SETTINGS)
    candles = make_candles([100, 100, 99, 105, 103])
    for candle in candles[:4]:
        scanner.add_closed(candle)
    assert scanner.place_marks({(TOKEN, 1): candles[3]}) == []
    assert len(scanner.place_marks({(TOKEN, 1): candles[4]})) == 1
    # The same match is never marked twice
    assert scanner.place_marks({(TOKEN, 1): candles[4]}) == []


def test_scan_b_needs_high_volume():
    # The high at 9:16 blocks Scan A, so only the volume rule can match
    closes = [100, 110, 100, 106, 104]
    assert scan_stored(make_candles(closes), SETTINGS, AFTER_CLOSE) == []
    busy = make_candles(closes, [100, 100, 100, 400, 100])
    assert short(scan_stored(busy, SETTINGS, AFTER_CLOSE)) == [("Scan B", "09:18", "09:19", 103)]


def test_exit_comes_once_after_an_entry():
    # Entry on 9:19 after the breakout of 9:18. The close of 9:20 falls below its average
    candles = make_candles([100, 100, 99, 105, 106, 101, 100, 99])
    marks = short(scan_stored(candles, SETTINGS, AFTER_CLOSE))
    assert [m for m in marks if m[0] == "Exit"] == [("Exit", "09:20", "09:21", 99)]


def test_no_exit_without_an_entry():
    assert scan_stored(make_candles([110, 108, 106, 104, 102]), SETTINGS, AFTER_CLOSE) == []


def test_no_match_without_enough_candles():
    assert scan_stored(make_candles([100, 105]), SETTINGS, AFTER_CLOSE) == []


def test_stored_minutes_become_five_minute_candles():
    times = pd.date_range("2026-12-31 09:15", periods=7, freq="min")
    df = pd.DataFrame(
        {
            "Date": times.strftime("%Y-%m-%dT%H:%M:%S"),
            "Open": [10, 11, 12, 13, 14, 15, 16],
            "High": [11, 12, 20, 14, 15, 16, 17],
            "Low": [9, 10, 11, 5, 13, 14, 15],
            "Close": [11, 12, 13, 14, 15, 16, 17],
            "Volume": [100] * 7,
        }
    )
    candles = candles_from_minutes(TOKEN, df)
    five = [(c.open, c.high, c.low, c.close, c.volume) for c in candles if c.minutes == 5]
    assert five == [(10, 20, 5, 15, 500), (15, 17, 14, 17, 200)]
    assert len([c for c in candles if c.minutes == 1]) == 7


def test_running_candle_gets_a_mark_but_is_not_checked():
    # At 9:19:30 the 9:19 candle is still running. It also breaks out, but must not match yet
    candles = make_candles([100, 100, 99, 105, 110])
    now = datetime(2026, 12, 31, 9, 19, 30, tzinfo=IST)
    assert short(scan_stored(candles, SETTINGS, now)) == [("Scan A", "09:18", "09:19", 109)]


def test_daily_mark_is_on_the_next_trading_day():
    df = pd.DataFrame(
        {
            "Date": ["2026-12-24", "2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"],
            "Open": [99.0, 99.0, 98.0, 104.0, 106.0],
            "High": [100.0, 100.0, 99.0, 105.0, 112.0],
            "Low": [98.0, 98.0, 97.0, 103.0, 105.0],
            "Close": [100.0, 100.0, 99.0, 105.0, 110.0],
            "Volume": [100] * 5,
        }
    )
    during_market = datetime(2026, 12, 31, 11, 0, tzinfo=IST)
    marks = scan_stored(candles_from_days(TOKEN, df), SETTINGS, during_market)
    assert [(m.matched_at.day, m.marked_at.day, m.price) for m in marks] == [(30, 31, 106.0)]


def test_settings_file_works_with_the_scanner():
    settings = load_settings()
    assert scan_stored(make_candles([100] * 60), settings, AFTER_CLOSE) == []
