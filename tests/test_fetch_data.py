"""Tests for fetch_data.py. They need no internet and no Kite login."""

from datetime import date, datetime

from fetch_data import last_complete_day


def test_after_market_close_today_is_complete():
    now = datetime(2026, 12, 30, 16, 30)
    assert last_complete_day(now) == date(2026, 12, 30)


def test_during_market_hours_yesterday_is_used():
    now = datetime(2026, 12, 30, 11, 0)
    assert last_complete_day(now) == date(2026, 12, 29)