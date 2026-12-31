"""Tests for live_run.py and live_store.py, with made-up ticks and a temporary database."""

from datetime import date, datetime, timedelta

from fetch_data import IST
from live_candles import Candle
from live_run import LiveRun, first_scan_time, scanner_from_history
from live_store import LiveStore

TOKEN = 738561
SETTINGS = {
    "scan_a": {"average_candles": 3, "breakout_candles": 2},
    "scan_b": {"average_candles": 3, "volume_times": 50},
    "exit_rule": {"average_candles": 3},
}


def at(text: str) -> datetime:
    return datetime.fromisoformat(f"2026-12-31 {text}").replace(tzinfo=IST)


def tick(text: str, price: float, volume: int = 1000) -> dict:
    seconds = int(at(text).timestamp())
    return {
        "instrument_token": TOKEN,
        "last_price": price,
        "volume": volume,
        "exchange_time": seconds,
        "last_trade_time": seconds,
        "open": 100.0,
        "high": 120.0,
        "low": 90.0,
    }


def yesterday(closes: list[float]) -> list[Candle]:
    """Make the last 1-minute candles of 30 December."""
    first = at("15:30:00") - timedelta(days=1, minutes=len(closes))
    return [
        Candle(TOKEN, 1, first + timedelta(minutes=i), close, close, close, close, 100)
        for i, close in enumerate(closes)
    ]


def one_minute(marks: list) -> list[tuple]:
    return [
        (f"{m.matched_at:%d %H:%M}", f"{m.marked_at:%d %H:%M}", m.price)
        for m in marks
        if m.minutes == 1
    ]


def test_scan_begins_at_the_open_or_at_the_next_five_minute_candle():
    assert first_scan_time(at("09:00:00")) == at("09:15:00")
    assert first_scan_time(at("10:02:10")) == at("10:05:00")


def test_live_match_marks_the_next_open():
    live = LiveRun(at("09:00:00"))
    past = yesterday([100, 100, 100])
    live.add_history(TOKEN, scanner_from_history(past, SETTINGS, live.scan_from))
    for one in [tick("09:15:01", 101), tick("09:15:50", 105), tick("09:16:03", 106)]:
        live.add_tick(one)
    _, marks = live.take_updates()
    assert one_minute(marks) == [("31 09:15", "31 09:16", 106)]
    # Saved once, and never sent again
    assert live.take_updates()[1] == []


def test_match_on_the_last_candle_marks_the_next_day():
    live = LiveRun(at("09:00:00"))
    past = yesterday([100, 100, 105])
    live.add_history(TOKEN, scanner_from_history(past, SETTINGS, live.scan_from))
    live.add_tick(tick("09:15:01", 103))
    assert one_minute(live.take_updates()[1]) == [("30 15:29", "31 09:15", 103)]


def test_candles_that_close_before_the_history_is_ready_are_not_lost():
    live = LiveRun(at("09:00:00"))
    for one in [tick("09:15:01", 105), tick("09:16:03", 104), tick("09:17:03", 103)]:
        live.add_tick(one)
    assert live.take_updates()[1] == []
    past = yesterday([100, 100, 100])
    live.add_history(TOKEN, scanner_from_history(past, SETTINGS, live.scan_from))
    assert one_minute(live.take_updates()[1]) == [("31 09:15", "31 09:16", 104)]


def test_late_start_ignores_the_candles_that_history_covers():
    live = LiveRun(at("10:02:10"))
    live.add_history(TOKEN, scanner_from_history([], SETTINGS, live.scan_from))
    for one in [tick("10:03:05", 100), tick("10:04:05", 100), tick("10:05:05", 100)]:
        live.add_tick(one)
    live.advance(at("10:06:05"))
    starts = [c.start for c in live.scanners[TOKEN].history[TOKEN, 1]]
    assert starts == [at("10:05:00")]


def test_store_replaces_running_candles_and_deletes_old_days(tmp_path):
    LiveStore.for_writing(date(2026, 12, 30), tmp_path).close()
    store = LiveStore.for_writing(date(2026, 12, 31), tmp_path)
    assert not (tmp_path / "2026-12-30.db").exists()

    live = LiveRun(at("09:00:00"))
    for one in [tick("09:15:01", 101), tick("09:15:20", 104)]:
        live.add_tick(one)
        candles, marks = live.take_updates()
        store.save({TOKEN: "RELIANCE"}, candles, marks, live.scan_from, at("09:15:20"))

    reader = LiveStore.for_reading(date(2026, 12, 31), tmp_path)
    (candle,) = reader.candles("RELIANCE", 1)
    assert (candle.start, candle.open, candle.close) == (at("09:15:00"), 101, 104)
    (day,) = reader.candles("RELIANCE", 375)
    assert (day.open, day.high, day.low, day.close) == (100, 120, 90, 104)
    assert reader.runs() == [(at("09:15:00"), at("09:15:20"))]
    assert LiveStore.for_reading(date(2026, 12, 29), tmp_path) is None
