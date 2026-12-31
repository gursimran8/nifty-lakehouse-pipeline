"""Tests for backtest.py, with marks and prices that are easy to check by hand."""

from datetime import datetime, timedelta

import pytest

from backtest import (
    NO_FILTER,
    Stop,
    Trade,
    compare_stops,
    entry_filters,
    filter_entries,
    find_trades,
    report,
    summarise,
    trend_filters,
    try_exits,
)
from fetch_data import IST
from live_candles import Candle
from live_scan import EXIT, Mark

FIRST = datetime(2026, 12, 31, 9, 15, tzinfo=IST)


def candles(opens: list[float]) -> list[Candle]:
    return [
        Candle(1, 1, FIRST + timedelta(minutes=i), price, price, price, price, 100)
        for i, price in enumerate(opens)
    ]


def mark(rule: str, number: int, price: float) -> Mark:
    at = FIRST + timedelta(minutes=number)
    return Mark(rule, 1, 1, at - timedelta(minutes=1), at, price)


def test_trade_goes_from_the_first_entry_to_the_next_exit():
    data = candles([100, 100, 105, 110, 100])
    marks = [mark("Scan A", 1, 100), mark("Scan B", 2, 105), mark(EXIT, 3, 110)]
    (trade,) = find_trades("X", data, marks, cost=0.25)
    assert (trade.rule, trade.candles_held) == ("Scan A", 2)
    assert trade.result == pytest.approx(9.75)


def test_open_trade_is_left_out():
    assert find_trades("X", candles([100, 101]), [mark("Scan A", 1, 101)], cost=0) == []


def make_trade(result: float, day: int) -> Trade:
    at = FIRST + timedelta(days=day)
    return Trade("X", "Scan A", at, at + timedelta(hours=1), 1, result, 0.1)


def test_summary_counts_wins_and_losses():
    numbers = summarise([make_trade(3, 0), make_trade(-1, 0), make_trade(-2, 0), make_trade(4, 0)])
    assert (numbers["Won %"], numbers["Average %"], numbers["Worst %"]) == (50, 1, -2)
    assert (numbers["Average win %"], numbers["Average loss %"]) == (3.5, -1.5)


def test_report_keeps_older_and_newer_trades_apart():
    table = report([make_trade(5, 0), make_trade(-5, 10)], FIRST + timedelta(days=5))
    rows = table[table["Rule"] == "Scan A"].set_index("Period")["Average %"]
    assert (rows["older"], rows["newer"]) == (5, -5)


def test_stop_loss_ends_the_trade_at_the_stop_price():
    data = candles([100, 100, 100, 120])
    data[2].low = 94
    marks = [mark("Scan A", 1, 100), mark(EXIT, 3, 120)]
    (trade,) = find_trades("X", data, marks, cost=0, stop=Stop("percent", 5))
    assert (trade.result, trade.stopped) == (pytest.approx(-5), True)
    # The share went up to 120 later, so this is the "stopped, then it recovered" case
    assert trade.stopped_too_early


def test_gap_below_the_stop_gives_the_lower_open():
    data = candles([100, 100, 90, 80])
    marks = [mark("Scan A", 1, 100), mark(EXIT, 3, 80)]
    (trade,) = find_trades("X", data, marks, cost=0, stop=Stop("percent", 5))
    assert trade.result == pytest.approx(-10)
    assert not trade.stopped_too_early


def test_atr_stop_uses_only_candles_before_the_entry():
    # Every candle has a range of 2, so ATR is 2 and a stop of 2 ATR is 4 below the entry
    data = candles([100.0] * 20)
    for candle in data:
        candle.high, candle.low = 101, 99
    data[16].high, data[17].low = 150, 95.5
    marks = [mark("Scan A", 16, 100), mark(EXIT, 19, 100)]
    (trade,) = find_trades("X", data, marks, cost=0, stop=Stop("atr", 2))
    assert trade.result == pytest.approx(-4)


def test_new_entry_is_possible_after_a_stop():
    data = candles([100, 100, 100, 100, 100])
    data[1].low = 90
    marks = [mark("Scan A", 1, 100), mark("Scan A", 3, 100), mark(EXIT, 4, 100)]
    trades = find_trades("X", data, marks, cost=0, stop=Stop("percent", 5))
    assert [t.stopped for t in trades] == [True, False]


def test_stop_table_shows_how_often_the_stop_was_too_early():
    trades = [make_trade(-5, 0), make_trade(-5, 0), make_trade(5, 0)]
    trades[0].stopped = trades[1].stopped = trades[1].stopped_too_early = True
    older = compare_stops({"5%": trades}, FIRST + timedelta(days=5)).iloc[0]
    assert (older["Stopped %"], older["Too early %"]) == (66.7, 50)


def test_trend_filter_keeps_entries_only_in_an_upward_trend():
    # The price rises for 250 candles and then falls below its long average
    data = candles([100.0 + i for i in range(250)] + [200.0] * 10)
    early, rising, fallen = (mark("Scan A", n, 1) for n in (100, 240, 255))
    leave = mark(EXIT, 258, 1)
    kept = filter_entries(data, [early, rising, fallen, leave], trend_filters)
    # Without 200 earlier candles there is no trend yet, so `early` is left out everywhere
    assert kept[NO_FILTER] == [rising, fallen, leave]
    assert kept["above 200 avg"] == [rising, leave]
    assert kept["all three"] == [rising, leave]


def test_entry_filter_uses_rsi_and_macd():
    # A steady rise that gets faster: RSI is 100, and MACD is above its signal
    data = candles([100 + 0.001 * i**2 for i in range(250)])
    entry = mark("Scan A", 240, 1)
    kept = filter_entries(data, [entry], entry_filters)
    assert kept["RSI above 50"] == kept["MACD above signal"] == [entry]
    assert kept["RSI 50 to 70"] == []


def test_longer_exit_average_leaves_later():
    rise_and_fall = [100.0 + i for i in range(120)] + [219.0 - 2 * i for i in range(60)]
    settings = {
        "scan_a": {"average_candles": 50, "breakout_candles": 20},
        "scan_b": {"average_candles": 20, "volume_times": 1.5},
        "exit_rule": {"average_candles": 20},
    }
    found = try_exits(candles(rise_and_fall), settings, FIRST + timedelta(days=1))
    first_exit = {
        name: next(m.marked_at for m in marks if m.rule == EXIT) for name, marks in found.items()
    }
    assert first_exit["10-candle average"] < first_exit["50-candle average"]
