"""Run the dummy scan rules on closed candles, and mark the open of the next candle.

The rules check only closed candles, so a mark never disappears later. The mark goes on the next
candle, because its open is the first price where an entry was really possible.

Where it fits:
    Pipeline 3, live marks: step 2 of 4. Used by live_run.py. Next: live_store.py
    Reads:  closed candles, and the rule values in scan_settings.yml
    Gives:  entry marks (Scan A, Scan B) and exit marks
    live_chart.py and backtest.py use the same rules.

Usage:
    python live_scan.py RELIANCE            # marks of the latest trading day, from Kite's candles
    python live_scan.py RELIANCE --days 10  # use more days of candles
"""

import argparse
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import yaml

from fetch_data import IST, KiteLoginNeeded, download_from_kite, load_kite_tokens
from live_candles import CANDLE_MINUTES, MARKET_CLOSE, MARKET_OPEN, Candle, candle_start

SETTINGS_FILE = Path(__file__).with_name("scan_settings.yml")
LOCAL_SETTINGS_FILE = Path(__file__).with_name("scan_settings.local.yml")

# A daily candle runs from 9:15 to 15:30, which is 375 minutes
DAY_MINUTES = 375

EXIT = "Exit"


@dataclass
class Match:
    """A closed candle that satisfied a rule."""

    rule: str
    candle: Candle


@dataclass
class Mark:
    """Where the chart shows a match: the open of the next candle."""

    rule: str
    token: int
    minutes: int
    matched_at: datetime
    marked_at: datetime
    price: float


def load_settings() -> dict:
    """Return the private local settings if they exist, otherwise the dummy ones."""
    path = LOCAL_SETTINGS_FILE if LOCAL_SETTINGS_FILE.exists() else SETTINGS_FILE
    return yaml.safe_load(path.read_text(encoding="utf-8"))


# ---------- Rules ----------


def average(values: Iterable[float]) -> float:
    values = list(values)
    return sum(values) / len(values)


def scan_a(candles: list[Candle], average_candles: int, breakout_candles: int) -> bool:
    """Close above its average, and at or above the highest high of the previous candles."""
    if len(candles) < max(average_candles, breakout_candles + 1):
        return False
    close = candles[-1].close
    previous = candles[-breakout_candles - 1 : -1]
    return close > average(c.close for c in candles[-average_candles:]) and close >= max(
        c.high for c in previous
    )


def scan_b(candles: list[Candle], average_candles: int, volume_times: float) -> bool:
    """Close above its average, with volume well above the average volume."""
    if len(candles) < average_candles:
        return False
    recent, last = candles[-average_candles:], candles[-1]
    return last.close > average(c.close for c in recent) and (
        last.volume >= volume_times * average(c.volume for c in recent)
    )


def exit_rule(candles: list[Candle], average_candles: int) -> bool:
    """Close below its average."""
    if len(candles) < average_candles:
        return False
    return candles[-1].close < average(c.close for c in candles[-average_candles:])


# ---------- Scanner ----------


class Scanner:
    """Remembers the last candles of every share, finds matches and places their marks."""

    def __init__(self, settings: dict) -> None:
        self.settings = settings
        self.needed = max(
            settings["scan_a"]["average_candles"],
            settings["scan_a"]["breakout_candles"] + 1,
            settings["scan_b"]["average_candles"],
            settings["exit_rule"]["average_candles"],
        )
        self.history = defaultdict(lambda: deque(maxlen=self.needed))
        self.waiting: list[Match] = []
        # Shares with an entry mark and no exit yet. Only these can get an exit mark
        self.in_trade: set[tuple[int, int]] = set()

    def add_closed(self, candle: Candle) -> list[Match]:
        """Check the rules on one closed candle. Each match then waits for the next candle."""
        history = self.history[candle.token, candle.minutes]
        history.append(candle)
        candles = list(history)
        key = (candle.token, candle.minutes)

        matches = []
        if key in self.in_trade and exit_rule(candles, **self.settings["exit_rule"]):
            # An exit and a new entry on the same candle would contradict each other
            self.in_trade.remove(key)
            matches.append(Match(EXIT, candle))
        else:
            if scan_a(candles, **self.settings["scan_a"]):
                matches.append(Match("Scan A", candle))
            if scan_b(candles, **self.settings["scan_b"]):
                matches.append(Match("Scan B", candle))
        self.waiting.extend(matches)
        return matches

    def place_marks(self, newest: dict[tuple[int, int], Candle]) -> list[Mark]:
        """Mark the next candle of every waiting match, if that candle has opened."""
        marks, still_waiting = [], []
        for match in self.waiting:
            matched = match.candle
            following = newest.get((matched.token, matched.minutes))
            if following is None or following.start <= matched.start:
                still_waiting.append(match)
                continue
            if match.rule != EXIT:
                self.in_trade.add((matched.token, matched.minutes))
            marks.append(
                Mark(
                    match.rule,
                    matched.token,
                    matched.minutes,
                    matched.start,
                    following.start,
                    following.open,
                )
            )
        self.waiting = still_waiting
        return marks


# ---------- Stored candles ----------


def candles_from_minutes(token: int, df: pd.DataFrame) -> list[Candle]:
    """Turn stored 1-minute candles into 1-minute and 5-minute candles, oldest first."""
    built: dict[tuple[int, datetime], Candle] = {}
    for row in df.itertuples():
        moment = pd.Timestamp(row.Date).to_pydatetime().replace(tzinfo=IST)
        if not MARKET_OPEN <= moment.time() < MARKET_CLOSE:
            continue
        for minutes in CANDLE_MINUTES:
            start = candle_start(moment, minutes)
            candle = built.get((minutes, start))
            if candle is None:
                built[minutes, start] = Candle(
                    token, minutes, start, row.Open, row.High, row.Low, row.Close, row.Volume
                )
                continue
            candle.high = max(candle.high, row.High)
            candle.low = min(candle.low, row.Low)
            candle.close = row.Close
            candle.volume += row.Volume
    return sorted(built.values(), key=lambda c: (c.end, c.minutes))


def candles_from_days(token: int, df: pd.DataFrame) -> list[Candle]:
    """Turn stored daily candles into daily candles that begin at 9:15, oldest first."""
    return [
        Candle(
            token,
            DAY_MINUTES,
            datetime.combine(pd.Timestamp(row.Date).date(), MARKET_OPEN, tzinfo=IST),
            row.Open,
            row.High,
            row.Low,
            row.Close,
            row.Volume,
        )
        for row in df.sort_values("Date").itertuples()
    ]


def scan_stored(candles: list[Candle], settings: dict, now: datetime) -> list[Mark]:
    """Run stored candles through the scanner one by one, as if they were live.

    A candle that is still running can receive a mark, but the rules are not checked on it.
    """
    scanner = Scanner(settings)
    marks = []
    for candle in candles:
        marks.extend(scanner.place_marks({(candle.token, candle.minutes): candle}))
        if candle.end <= now:
            scanner.add_closed(candle)
    return marks


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("symbol", help="NSE symbol, for example RELIANCE")
    parser.add_argument("--days", type=int, default=7, help="days of candles (default: 7)")
    args = parser.parse_args()

    now = datetime.now(IST)
    try:
        token = load_kite_tokens().get(args.symbol)
        if token is None:
            raise SystemExit(f"Not found in Kite's share list: {args.symbol}")
        start = now.date() - timedelta(days=args.days)
        df = download_from_kite(token, start, now.date(), "minute")
    except KiteLoginNeeded:
        raise SystemExit("Kite login is missing or expired. Run: kite auth login") from None

    candles = candles_from_minutes(token, df)
    if not candles:
        raise SystemExit("Kite returned no candles for this period.")

    # The earlier days only prepare the averages. Show the marks of the latest day
    day = candles[-1].start.date()
    marks = [m for m in scan_stored(candles, load_settings(), now) if m.marked_at.date() == day]
    print(f"\n{args.symbol}, {day:%d %b %Y}")
    for minutes in CANDLE_MINUTES:
        chosen = [m for m in marks if m.minutes == minutes]
        print(f"\n{minutes}-minute candles: {len(chosen)} marks")
        for m in chosen:
            print(
                f"  {m.rule}: matched {m.matched_at:%H:%M}, "
                f"mark at {m.marked_at:%H:%M}, open {m.price:.2f}"
            )


if __name__ == "__main__":
    main()
