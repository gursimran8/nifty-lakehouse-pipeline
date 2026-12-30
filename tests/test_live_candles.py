"""Tests for live_candles.py. They use made-up ticks, so they work when the market is closed."""

from datetime import datetime

from fetch_data import IST
from live_candles import CandleBuilder


def tick(clock: str, price: float, day_volume: int, traded: str | None = None) -> dict:
    """Make one tick for 31 Dec 2026. `traded` is the last trade, if it was before `clock`."""

    def seconds(text: str) -> int:
        return int(datetime.fromisoformat(f"2026-12-31 {text}").replace(tzinfo=IST).timestamp())

    return {
        "instrument_token": 738561,
        "last_price": price,
        "volume": day_volume,
        "exchange_time": seconds(clock),
        "last_trade_time": seconds(traded or clock),
    }


def run(ticks: list[dict]) -> list[tuple]:
    """Send ticks to a new builder and return the closed candles in a short form."""
    builder = CandleBuilder()
    closed = [candle for one in ticks for candle in builder.add_tick(one)]
    return [
        (c.minutes, f"{c.start:%H:%M}", c.open, c.high, c.low, c.close, c.volume) for c in closed
    ]


def test_one_minute_candle_from_ticks():
    ticks = [
        tick("09:14:50", 99.0, 1000),
        tick("09:15:01", 100.0, 1010),
        tick("09:15:20", 104.0, 1030),
        tick("09:15:40", 98.0, 1060),
        tick("09:15:59", 101.0, 1100),
        tick("09:16:05", 102.0, 1150),
    ]
    assert run(ticks) == [(1, "09:15", 100.0, 104.0, 98.0, 101.0, 100)]


def test_candle_stays_open_until_its_time_is_over():
    ticks = [tick("09:14:50", 99.0, 1000), tick("09:15:01", 100.0, 1010)]
    assert run([*ticks, tick("09:15:59", 101.0, 1020)]) == []


def test_five_minute_candle_from_ticks():
    ticks = [
        tick("09:14:50", 99.0, 1000),
        tick("09:15:01", 100.0, 1010),
        tick("09:17:30", 110.0, 1050),
        tick("09:19:58", 105.0, 1100),
        tick("09:20:05", 103.0, 1200),
    ]
    five = [candle for candle in run(ticks) if candle[0] == 5]
    assert five == [(5, "09:15", 100.0, 110.0, 100.0, 105.0, 100)]


def test_candle_already_running_at_the_start_is_skipped():
    ticks = [
        tick("10:00:30", 100.0, 1000),
        tick("10:00:50", 101.0, 1010),
        tick("10:01:10", 102.0, 1020),
        tick("10:02:10", 103.0, 1030),
    ]
    assert run(ticks) == [(1, "10:01", 102.0, 102.0, 102.0, 102.0, 10)]


def test_trades_after_market_close_are_ignored():
    # As in the real RELIANCE tick of 30 Dec: sent at 17:35, last trade at 15:59
    ticks = [
        tick("15:29:00", 100.0, 1000),
        tick("15:29:30", 101.0, 1010),
        tick("15:59:41", 105.0, 5000),
        tick("17:35:05", 105.0, 5000, traded="15:59:41"),
    ]
    assert run(ticks) == [(1, "15:29", 100.0, 101.0, 100.0, 101.0, 10)]
