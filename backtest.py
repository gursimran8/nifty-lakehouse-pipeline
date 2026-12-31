"""Backtest: how would the scan rules have done on past candles?

A trade begins at an entry mark and ends at the next exit mark, both at the open price of the
marked candle. A second table tries the same trades with different stop losses: a fixed percent
below the entry, or a number of ATRs, which gives a restless share more room.

The past is split in two: improve the rules on the older part, then check them on the newer part.
A change that helps only the older part is not a real improvement.

The second table can also compare other changes, always with the same stop loss:
    --compare trend   skip an entry if the share is not in an upward trend
    --compare entry   skip an entry if RSI or MACD do not confirm it
    --compare exit    leave later or earlier, by changing the average of the exit rule

The results are for learning only. The shares are today's Nifty 500, so shares that did badly and
left the index are missing, which makes the past look a little better than it was.

Where it fits:
    Pipeline 4, backtest: a tool to start by hand after 3:30 PM. No other file depends on it
    Reads:  past candles from Kite, and the rules in live_scan.py
    Shows:  the results in the window. It saves nothing

Usage:
    python backtest.py                       # daily candles, 10 years, 30 shares
    python backtest.py --size 5 --shares 50  # 5-minute candles, 90 days, 50 shares
    python backtest.py --compare entry       # RSI and MACD in place of stop losses
    python backtest.py --settings my_try.yml # other rule values
"""

import argparse
import random
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import pairwise
from pathlib import Path

import pandas as pd
import yaml

from fetch_data import IST, KiteLoginNeeded, fetch_symbol, load_kite_tokens, load_symbols
from indicators import add_indicators
from live_candles import MARKET_CLOSE, Candle
from live_scan import (
    EXIT,
    Mark,
    candles_from_days,
    candles_from_minutes,
    load_settings,
    scan_stored,
)

DAYS_BACK = {"day": 3650, "5": 90, "1": 90}
OLDER_PART = 0.7


@dataclass(frozen=True)
class Stop:
    """A stop loss, `size` percent or `size` ATRs below the entry price."""

    kind: str  # "percent" or "atr"
    size: float

    def __str__(self) -> str:
        return f"{self.size:g}%" if self.kind == "percent" else f"{self.size:g} x ATR"


ATR_CANDLES = 14

# Short candles move less, so their fixed stops are closer
PERCENT_STOPS = {"day": (3, 5, 8), "5": (0.5, 1, 2), "1": (0.3, 0.5, 1)}
ATR_STOPS = (1, 2, 3)

# The stop loss that is used while the other changes are compared
CHOSEN_STOP = Stop("atr", 2)

TREND_CANDLES = 200
NO_FILTER = "no filter"
EXIT_AVERAGES = (10, 20, 50, 100)


@dataclass
class Trade:
    symbol: str
    rule: str
    entered_at: datetime
    exited_at: datetime
    candles_held: int
    result: float  # Profit or loss in percent, after costs
    usual: float  # What this share moved on average in the same number of candles, in percent
    stopped: bool = False
    stopped_too_early: bool = False  # Without the stop, this trade would have made a profit


def atr(candles: pd.DataFrame, length: int = ATR_CANDLES) -> pd.Series:
    """Return the Average True Range: how much the price usually moves within one candle."""
    before = candles["close"].shift()
    true_range = pd.concat(
        [
            candles["high"] - candles["low"],
            (candles["high"] - before).abs(),  # These two also count a jump between candles
            (candles["low"] - before).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return true_range.ewm(alpha=1 / length, min_periods=length, adjust=False).mean()


def stop_price(entry: float, stop: Stop | None, usual_range: float) -> float | None:
    """Return the price of the stop loss, or None if there is no stop."""
    if stop is None:
        return None
    if stop.kind == "percent":
        return entry * (1 - stop.size / 100)
    return None if pd.isna(usual_range) else entry - stop.size * usual_range


def find_trades(
    symbol: str, candles: list[Candle], marks: list[Mark], cost: float, stop: Stop | None = None
) -> list[Trade]:
    """Go through the candles and return the finished trades. A trade that is still open is left out.

    If a candle touches the stop, the trade ends at the stop price. If the candle already opens
    below the stop, the trade ends at that lower open, as it would in the real market.
    """
    moves = [(b.open / a.open - 1) * 100 for a, b in pairwise(candles)]
    average_move = sum(moves) / len(moves) if moves else 0.0
    exits = [mark for mark in marks if mark.rule == EXIT]
    entry_at, exit_at = {}, {mark.marked_at: mark for mark in exits}
    for mark in marks:
        if mark.rule != EXIT:
            entry_at.setdefault(mark.marked_at, mark)
    ranges = []
    if stop is not None and stop.kind == "atr":
        ranges = atr(
            pd.DataFrame([{"high": c.high, "low": c.low, "close": c.close} for c in candles])
        )
        ranges = ranges.tolist()

    trades, entry, entry_number, limit = [], None, 0, None

    def finish(number: int, price: float, stopped: bool) -> None:
        too_early = False
        if stopped:
            later = next((m for m in exits if m.marked_at > candles[number].start), None)
            too_early = later is not None and (later.price / entry.price - 1) * 100 > cost
        held = number - entry_number
        trades.append(
            Trade(
                symbol,
                entry.rule,
                entry.marked_at,
                candles[number].start,
                held,
                (price / entry.price - 1) * 100 - cost,
                average_move * held,
                stopped,
                too_early,
            )
        )

    for number, candle in enumerate(candles):
        if entry is not None and candle.start in exit_at:
            finish(number, exit_at[candle.start].price, stopped=False)
            entry = None
        elif entry is None and candle.start in entry_at:
            entry, entry_number = entry_at[candle.start], number
            # Only the candles before the entry are known at that moment
            limit = stop_price(entry.price, stop, ranges[number - 1] if ranges else float("nan"))
        if entry is not None and limit is not None and candle.low <= limit:
            finish(number, min(limit, candle.open), stopped=True)
            entry = None
    return trades


def trend_filters(table: pd.DataFrame) -> dict[str, pd.Series]:
    """Return for each candle if the share was in an upward trend, in different ways."""
    close = table["close"]
    long = close.rolling(TREND_CANDLES).mean()
    above, crossed = close > long, table["sma_long"] > long
    rising = long > long.shift(20)
    return {
        "above 200 avg": above,
        "50 avg above 200": crossed,
        "200 avg rising": rising,
        "all three": above & crossed & rising,
    }


def entry_filters(table: pd.DataFrame) -> dict[str, pd.Series]:
    """Return for each candle if RSI and MACD confirmed a rise, in different ways."""
    strong = table["rsi"] > 50
    not_too_high = strong & (table["rsi"] < 70)  # Above 70 the share has already risen a lot
    momentum = table["macd"] > table["macd_signal"]
    return {
        "RSI above 50": strong,
        "RSI 50 to 70": not_too_high,
        "MACD above signal": momentum,
        "RSI 50 to 70 + MACD": not_too_high & momentum,
    }


def filter_entries(
    candles: list[Candle],
    marks: list[Mark],
    make_filters: Callable[[pd.DataFrame], dict[str, pd.Series]],
) -> dict[str, list[Mark]]:
    """Return the marks that each filter keeps. Exit marks always stay.

    A filter looks at the matched candle, which had closed before the entry. Entries without 200
    earlier candles are left out everywhere, so all filters are compared on the same period.
    """
    names = ["start", "open", "high", "low", "close", "volume"]
    table = add_indicators(
        pd.DataFrame([[getattr(c, name) for name in names] for c in candles], columns=names)
    ).set_index("start")
    ready = pd.Series(range(len(table)), index=table.index) >= TREND_CANDLES - 1
    allowed = {NO_FILTER: ready}
    allowed |= {name: ready & passed for name, passed in make_filters(table).items()}
    return {
        name: [m for m in marks if m.rule == EXIT or passed[m.matched_at]]
        for name, passed in allowed.items()
    }


def try_exits(candles: list[Candle], settings: dict, now: datetime) -> dict[str, list[Mark]]:
    """Return the marks for exit rules with a shorter or longer average."""
    return {
        f"{length}-candle average": scan_stored(
            candles, {**settings, "exit_rule": {"average_candles": length}}, now
        )
        for length in EXIT_AVERAGES
    }


def summarise(trades: list[Trade]) -> dict:
    """Return the numbers that show if a rule is any good."""
    if not trades:
        return {"Trades": 0}
    results = pd.Series([t.result for t in trades])
    wins, losses = results[results > 0], results[results <= 0]
    return {
        "Trades": len(trades),
        "Won %": round(len(wins) / len(trades) * 100, 1),
        "Average %": round(results.mean(), 2),
        "Usual move %": round(sum(t.usual for t in trades) / len(trades), 2),
        "Average win %": round(wins.mean(), 2) if len(wins) else None,
        "Average loss %": round(losses.mean(), 2) if len(losses) else None,
        "Worst %": round(results.min(), 2),
        "Candles held": round(sum(t.candles_held for t in trades) / len(trades), 1),
    }


def split_date(first: datetime, last: datetime) -> datetime:
    """Return the moment that divides the period into the older and the newer part."""
    return first + (last - first) * OLDER_PART


def report(trades: list[Trade], split: datetime) -> pd.DataFrame:
    """Return one row per rule and period."""
    rows = []
    for rule in ["All", *sorted({t.rule for t in trades})]:
        chosen = [t for t in trades if rule in ("All", t.rule)]
        for period, part in split_trades(chosen, split).items():
            rows.append({"Rule": rule, "Period": period, **summarise(part)})
    return pd.DataFrame(rows)


def split_trades(trades: list[Trade], split: datetime) -> dict[str, list[Trade]]:
    """Divide trades into older and newer. A trade across the border belongs to neither."""
    return {
        "older": [t for t in trades if t.exited_at < split],
        "newer": [t for t in trades if t.entered_at >= split],
    }


def compare_stops(trades_by_stop: dict[str, list[Trade]], split: datetime) -> pd.DataFrame:
    """Return one row per stop loss and period."""
    rows = []
    for period in ("older", "newer"):
        for name, trades in trades_by_stop.items():
            part = split_trades(trades, split)[period]
            stopped = [t for t in part if t.stopped]
            early = sum(t.stopped_too_early for t in stopped)
            numbers = summarise(part)
            rows.append(
                {
                    "Period": period,
                    "Stop loss": name,
                    "Trades": numbers["Trades"],
                    "Won %": numbers.get("Won %"),
                    "Average %": numbers.get("Average %"),
                    "Average loss %": numbers.get("Average loss %"),
                    "Worst %": numbers.get("Worst %"),
                    "Stopped %": round(len(stopped) / len(part) * 100, 1) if part else None,
                    "Too early %": round(early / len(stopped) * 100, 1) if stopped else None,
                }
            )
    return pd.DataFrame(rows)


def compare_changes(trades_by_change: dict[str, list[Trade]], split: datetime) -> pd.DataFrame:
    """Return one row per change and period."""
    rows = []
    for period in ("older", "newer"):
        for name, trades in trades_by_change.items():
            numbers = summarise(split_trades(trades, split)[period])
            rows.append({"Period": period, "Change": name, **numbers})
    return pd.DataFrame(rows)


def load_candles(symbol: str, token: int, size: str, today: date) -> list[Candle]:
    """Download the past candles of one share from Kite."""
    interval = "day" if size == "day" else "minute"
    start = today - timedelta(days=DAYS_BACK[size])
    df = fetch_symbol(symbol, "kite", {symbol: token}, start, today, interval)
    if df is None:
        return []
    if size == "day":
        return candles_from_days(token, df)
    return [c for c in candles_from_minutes(token, df) if c.minutes == int(size)]


def time_is_market(now: datetime) -> bool:
    return now.time() < MARKET_CLOSE and now.hour >= 9


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", choices=list(DAYS_BACK), default="day", help="candle size")
    parser.add_argument("--shares", type=int, default=30, help="how many shares to test")
    parser.add_argument("--cost", type=float, default=0.25, help="buy and sell cost in percent")
    parser.add_argument("--compare", choices=["stop", "trend", "entry", "exit"], default="stop")
    parser.add_argument("--settings", type=Path, help="another settings file to test")
    args = parser.parse_args()

    now = datetime.now(IST)
    if now.weekday() < 5 and time_is_market(now):
        raise SystemExit("Run this after 3:30 PM, so that it does not slow down the live run.")
    settings = (
        yaml.safe_load(args.settings.read_text(encoding="utf-8"))
        if args.settings
        else load_settings()
    )

    try:
        tokens = load_kite_tokens()
        symbols = sorted(symbol for symbol in load_symbols() if symbol in tokens)
        # A fixed random choice: the same shares every time, so two runs can be compared
        chosen = random.Random(1).sample(symbols, min(args.shares, len(symbols)))
        stops = [None, *(Stop("percent", size) for size in PERCENT_STOPS[args.size])]
        stops += [Stop("atr", size) for size in ATR_STOPS]
        trades_by_stop = {str(stop or "no stop"): [] for stop in stops}
        trades_by_change = defaultdict(list)
        first = last = None
        for symbol in chosen:
            candles = load_candles(symbol, tokens[symbol], args.size, now.date())
            if not candles:
                continue
            first = min(first or candles[0].start, candles[0].start)
            last = max(last or candles[-1].start, candles[-1].start)
            marks = scan_stored(candles, settings, now)
            for stop in stops:
                found = find_trades(symbol, candles, marks, args.cost, stop)
                trades_by_stop[str(stop or "no stop")] += found
            if args.compare == "stop":
                continue
            if args.compare == "exit":
                changes = try_exits(candles, settings, now)
            else:
                make_filters = trend_filters if args.compare == "trend" else entry_filters
                changes = filter_entries(candles, marks, make_filters)
            for name, changed in changes.items():
                found = find_trades(symbol, candles, changed, args.cost, CHOSEN_STOP)
                trades_by_change[name] += found
    except KiteLoginNeeded:
        raise SystemExit("Kite login is missing or expired. Run: kite auth login") from None

    trades = trades_by_stop["no stop"]
    if not trades:
        raise SystemExit("No finished trades in this period.")
    split = split_date(first, last)
    name = "daily" if args.size == "day" else f"{args.size}-minute"
    print(f"\n{len(chosen)} shares, {name} candles, {first:%d %b %Y} to {last:%d %b %Y}")
    print(f"Older part ends on {split:%d %b %Y}. Cost per trade: {args.cost}%\n")
    print(report(trades, split).to_string(index=False, na_rep="-"))
    if args.compare != "stop":
        print(f"\nWith a stop loss of {CHOSEN_STOP}, comparing {args.compare} rules:\n")
        print(compare_changes(trades_by_change, split).to_string(index=False, na_rep="-"))
    else:
        print("\nThe same rules with a stop loss:\n")
        print(compare_stops(trades_by_stop, split).to_string(index=False, na_rep="-"))
        print("\n'Stopped %': trades that hit the stop loss.")
        print("'Too early %': stopped trades that would have made a profit without the stop.")
    print("\nA rule is only interesting if 'Average %' is above 0 and above 'Usual move %',")
    print("in the older and in the newer part.")


if __name__ == "__main__":
    main()
