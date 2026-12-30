"""Tests for fetch_data.py. They need no internet and no Kite login."""

from datetime import date, datetime

import pandas as pd

from fetch_data import fill_missing_days, last_complete_day


def test_after_market_close_today_is_complete():
    now = datetime(2026, 12, 30, 16, 30)
    assert last_complete_day(now) == date(2026, 12, 30)


def test_during_market_hours_yesterday_is_used():
    now = datetime(2026, 12, 30, 11, 0)
    assert last_complete_day(now) == date(2026, 12, 29)


def test_empty_yahoo_day_is_built_from_hourly_candles():
    # 29 Dec is empty in the daily candles, as it really was for ABB
    daily = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2026-12-28", "2026-12-29"]),
            "Open": [100.0, None],
            "High": [110.0, None],
            "Low": [90.0, None],
            "Close": [105.0, None],
            "Volume": [1000, None],
        }
    )
    hourly = pd.DataFrame(
        {
            "Date": pd.to_datetime(
                ["2026-12-28 09:15", "2026-12-29 09:15", "2026-12-29 10:15", "2026-12-29 11:15"]
            ).tz_localize("Asia/Kolkata"),
            "Open": [1.0, 106.0, 108.0, 107.0],
            "High": [1.0, 109.0, 115.0, 111.0],
            "Low": [1.0, 104.0, 107.0, 101.0],
            "Close": [1.0, 108.0, 107.0, 110.0],
            "Volume": [1, 200, 300, 400],
        }
    )

    result = fill_missing_days(daily, hourly)

    assert len(result) == 2
    # The good daily candle is not touched
    assert result.iloc[0][["Open", "High", "Low", "Close"]].tolist() == [100, 110, 90, 105]
    # First open, highest high, lowest low, last close, total volume
    assert result.iloc[1][["Open", "High", "Low", "Close", "Volume"]].tolist() == [
        106, 115, 101, 110, 900,
    ]  # fmt: skip
