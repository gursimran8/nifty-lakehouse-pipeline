"""Build 1-minute and 5-minute candles from Kite's live prices, during market hours.

Needs the laptop on and that day's `kite auth login`. It only reads prices and never places orders.

Where it fits:
    Pipeline 3, live marks: step 1 of 4. Used by live_run.py. Next: live_scan.py
    Reads:  live prices from Kite
    Gives:  closed 1-minute and 5-minute candles

Usage:
    python live_candles.py RELIANCE INFY    # print each candle when it closes, Ctrl+C to stop
"""

import argparse
import json
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, time, timedelta

from fetch_data import IST, KiteLoginNeeded, load_kite_tokens

CANDLE_MINUTES = (1, 5)

# Trades outside these hours belong to the opening and closing sessions, not to the candles
MARKET_OPEN = time(9, 15)
MARKET_CLOSE = time(15, 30)

# Wait a little after the last second of a candle, because some prices arrive late
CLOSE_DELAY = timedelta(seconds=2)


@dataclass
class Candle:
    token: int
    minutes: int
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.minutes)


def candle_start(moment: datetime, minutes: int) -> datetime:
    """Return when the candle that holds this moment began. 10:43:20 gives 10:40 for 5 minutes."""
    return moment.replace(minute=moment.minute - moment.minute % minutes, second=0, microsecond=0)


class CandleBuilder:
    """Turns ticks (single price updates) into candles, for many shares at once."""

    def __init__(self, started_at: datetime | None = None) -> None:
        # Candles that began before this moment would be incomplete, so they are skipped
        self.started_at = started_at
        self.now: datetime | None = None
        self.open_candles: dict[tuple[int, int, datetime], Candle] = {}
        self.newest: dict[tuple[int, int], Candle] = {}  # The last candle that opened, per share
        self.last_volume: dict[int, tuple[datetime, int]] = {}
        self.next_close: datetime | None = None  # When the next open candle has to close

    def add_tick(self, tick: dict) -> list[Candle]:
        """Add one tick and return the candles that have closed by now."""
        if not tick.get("last_trade_time"):
            return []  # This share has not traded yet

        traded_at = datetime.fromtimestamp(tick["last_trade_time"], tz=IST)
        sent_at = datetime.fromtimestamp(tick.get("exchange_time") or tick["last_trade_time"], IST)
        self.now = max(self.now or sent_at, sent_at)
        self.started_at = self.started_at or self.now

        volume = self._new_volume(tick["instrument_token"], traded_at, tick["volume"])
        if MARKET_OPEN <= traded_at.time() < MARKET_CLOSE:
            for minutes in CANDLE_MINUTES:
                self._update(tick, candle_start(traded_at, minutes), minutes, volume)
        return self._take_closed()

    def _new_volume(self, token: int, traded_at: datetime, day_volume: int) -> int:
        """Return the shares traded since the last tick. Kite sends only the total of the day."""
        previous = self.last_volume.get(token)
        self.last_volume[token] = (traded_at, day_volume)
        if previous is None:
            return 0
        previous_time, previous_volume = previous
        if previous_time.date() != traded_at.date():
            return day_volume  # The total starts again from 0 every day
        return max(day_volume - previous_volume, 0)

    def _update(self, tick: dict, start: datetime, minutes: int, volume: int) -> None:
        end = start + timedelta(minutes=minutes)
        # Skip a candle that was already running when the stream began, because it would be
        # incomplete. Skip a candle that has closed too, because a closed candle never changes
        if start < self.started_at or self.now >= end + CLOSE_DELAY:
            return

        token, price = tick["instrument_token"], tick["last_price"]
        candle = self.open_candles.get((token, minutes, start))
        if candle is None:
            candle = Candle(token, minutes, start, price, price, price, price, volume)
            self.open_candles[token, minutes, start] = candle
            self.newest[token, minutes] = candle
            close_at = end + CLOSE_DELAY
            self.next_close = min(self.next_close or close_at, close_at)
            return
        candle.high = max(candle.high, price)
        candle.low = min(candle.low, price)
        candle.close = price
        candle.volume += volume

    def advance(self, now: datetime) -> list[Candle]:
        """Move the clock without a tick, so candles also close when no share is trading."""
        self.now = max(self.now or now, now)
        return self._take_closed()

    def _take_closed(self) -> list[Candle]:
        """Remove and return every candle whose time is over, oldest first."""
        if self.next_close is None or self.now < self.next_close:
            return []  # Quick exit, because this runs on every tick
        closed = [c for c in self.open_candles.values() if self.now >= c.end + CLOSE_DELAY]
        for candle in closed:
            del self.open_candles[candle.token, candle.minutes, candle.start]
        ends = [c.end + CLOSE_DELAY for c in self.open_candles.values()]
        self.next_close = min(ends, default=None)
        return sorted(closed, key=lambda c: (c.end, c.minutes, c.token))


def stream_ticks(tokens: list[int]) -> Iterator[dict]:
    """Yield live ticks from Kite CLI, which prints one JSON line per tick."""
    command = [
        "kite", "--json", "stream", "ticks",
        "--tokens", ",".join(map(str, tokens)),
        "--mode", "full",
        "--limit", "0",
        "--timeout-seconds", "0",
    ]  # fmt: skip
    other_output = []
    with subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8"
    ) as process:
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    message = None
                if isinstance(message, dict) and "instrument_token" in message:
                    yield message
                else:
                    # Not a tick, so probably an error. Keep the last lines for the message below
                    other_output = [*other_output, line.strip()][-20:]
        finally:
            process.terminate()

    text = " ".join(other_output)
    if "kite auth login" in text:
        raise KiteLoginNeeded
    raise RuntimeError(f"The live stream stopped. {text[:500]}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("symbols", nargs="+", help="NSE symbols, for example RELIANCE INFY")
    args = parser.parse_args()

    try:
        all_tokens = load_kite_tokens()
        names = {all_tokens[symbol]: symbol for symbol in args.symbols if symbol in all_tokens}
        missing = [symbol for symbol in args.symbols if symbol not in all_tokens]
        if missing:
            raise SystemExit(f"Not found in Kite's share list: {', '.join(missing)}")

        print(f"Streaming {', '.join(names.values())}. Press Ctrl+C to stop.")
        builder = CandleBuilder(started_at=datetime.now(IST))
        for tick in stream_ticks(list(names)):
            for c in builder.add_tick(tick):
                print(
                    f"{c.start:%H:%M} {c.minutes}m {names[c.token]:<12} O {c.open:.2f} "
                    f"H {c.high:.2f} L {c.low:.2f} C {c.close:.2f} V {c.volume}",
                    flush=True,
                )
    except KiteLoginNeeded:
        raise SystemExit("Kite login is missing or expired. Run: kite auth login") from None
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
