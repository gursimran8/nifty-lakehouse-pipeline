"""Tests for live_scan.py, with made-up candles and small settings that are easy to follow."""

from datetime import datetime, timedelta

import pandas as pd

from fetch_data import IST
from live_candles import Candle
from live_scan import Scanner, candles_from_minutes, load_settings, scan_stored

TOKEN = 738561
SETTINGS = {
    "scan_a": {"average_candles": 3, "breakout_candles": 2},
    "scan_b": {"average_candles": 3, "volume_times": 1.5},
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
    assert short(scan_stored(candles, SETTINGS)) == [("Scan A", "09:18", "09:19", 102)]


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
    assert scan_stored(make_candles(closes), SETTINGS) == []
    busy = make_candles(closes, [100, 100, 100, 400, 100])
    assert short(scan_stored(busy, SETTINGS)) == [("Scan B", "09:18", "09:19", 103)]


def test_no_match_without_enough_candles():
    assert scan_stored(make_candles([100, 105]), SETTINGS) == []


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
    candles = candles_from_minutes(TOKEN, df, datetime(2026, 12, 31, 9, 22, tzinfo=IST))
    # 9:20 is still running at 9:22, so only the 9:15 candle is closed
    five = [(c.open, c.high, c.low, c.close, c.volume) for c in candles if c.minutes == 5]
    assert five == [(10, 20, 5, 15, 500)]
    assert len([c for c in candles if c.minutes == 1]) == 7


def test_settings_file_works_with_the_scanner():
    settings = load_settings()
    assert scan_stored(make_candles([100] * 60), settings) == []
