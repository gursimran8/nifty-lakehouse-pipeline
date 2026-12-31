"""Live run: read Kite's live prices, build candles, run the dummy scans and save the marks.

Start it before 9:15 on a trading day, after `kite auth login`, and leave the window open.
`live_chart.py` shows the result. It only reads prices and never places orders.

Where it fits:
    Pipeline 3, live marks: this is the program to start first. It uses the other live files:
    live_candles.py (prices to candles) -> live_scan.py (rules to marks) -> live_store.py (save)
    Reads:  live prices from Kite, and the last days of candles for the averages
    Writes: today's candles and marks in data/live
    Next:   live_chart.py shows them

Usage:
    python live_run.py                          # all Nifty 500 shares
    python live_run.py --symbols RELIANCE INFY  # only some shares, for a quick test
"""

import argparse
import queue
import threading
import time as clock
from datetime import date, datetime, timedelta

from fetch_data import IST, KiteLoginNeeded, fetch_symbol, load_kite_tokens, load_symbols
from live_candles import (
    CANDLE_MINUTES,
    MARKET_CLOSE,
    MARKET_OPEN,
    Candle,
    CandleBuilder,
    candle_start,
    stream_ticks,
)
from live_scan import DAY_MINUTES, Mark, Scanner, candles_from_minutes, load_settings
from live_store import LiveStore

# Enough days to fill the averages, also after a long weekend
HISTORY_DAYS = 7

# Kite needs a few seconds to publish a finished candle in its history
HISTORY_DELAY = timedelta(seconds=10)

SAVE_EVERY_SECONDS = 1
STOP_AFTER_CLOSE = timedelta(minutes=1)


def first_scan_time(now: datetime) -> datetime:
    """Return the start of the first candle that the live scan covers.

    Before 9:15 that is the first candle of the day. Later it is the next full 5-minute candle.
    Everything before it comes from Kite's history, so there is no gap between the two.
    """
    market_open = datetime.combine(now.date(), MARKET_OPEN, tzinfo=IST)
    if now <= market_open:
        return market_open
    return candle_start(now, max(CANDLE_MINUTES)) + timedelta(minutes=max(CANDLE_MINUTES))


class LiveRun:
    """Takes ticks, and collects the candles and marks that have to be saved."""

    def __init__(self, started_at: datetime) -> None:
        self.day = started_at.date()
        self.scan_from = first_scan_time(started_at)
        self.builder = CandleBuilder(started_at)
        self.scanners: dict[int, Scanner] = {}
        self.early: dict[int, list[Candle]] = {}  # Closed before the share's history was ready
        self.days: dict[int, Candle] = {}
        self.closed: list[Candle] = []
        self.marks: list[Mark] = []

    def add_history(self, token: int, scanner: Scanner) -> None:
        """Start scanning a share. Candles that closed in the meantime are checked first."""
        for candle in self.early.pop(token, []):
            self.marks += scanner.place_marks({(token, candle.minutes): candle})
            scanner.add_closed(candle)
        self.scanners[token] = scanner
        self._place_marks(token)

    def add_tick(self, tick: dict) -> None:
        self._update_day(tick)
        self._handle_closed(self.builder.add_tick(tick))
        self._place_marks(tick["instrument_token"])

    def advance(self, now: datetime) -> None:
        self._handle_closed(self.builder.advance(now))

    def take_updates(self) -> tuple[list[Candle], list[Mark]]:
        """Return what changed since the last save: closed and running candles, and new marks."""
        candles = [*self.closed, *self.builder.open_candles.values(), *self.days.values()]
        marks = self.marks
        self.closed, self.marks, self.days = [], [], {}
        return candles, marks

    def _handle_closed(self, candles: list[Candle]) -> None:
        self.closed += candles
        for candle in candles:
            if candle.start < self.scan_from:
                continue  # Kite's history covers this one
            scanner = self.scanners.get(candle.token)
            if scanner is None:
                self.early.setdefault(candle.token, []).append(candle)
                continue
            scanner.add_closed(candle)
            self._place_marks(candle.token)

    def _place_marks(self, token: int) -> None:
        if scanner := self.scanners.get(token):
            self.marks += scanner.place_marks(self.builder.newest)

    def _update_day(self, tick: dict) -> None:
        """Keep today's daily candle. Kite sends the day's open, high and low in every tick."""
        if not tick.get("last_trade_time"):
            return
        traded_at = datetime.fromtimestamp(tick["last_trade_time"], tz=IST)
        # Before the market opens, Kite still sends the values of the previous day
        if traded_at.date() != self.day or traded_at.time() < MARKET_OPEN:
            return
        self.days[tick["instrument_token"]] = Candle(
            tick["instrument_token"],
            DAY_MINUTES,
            datetime.combine(self.day, MARKET_OPEN, tzinfo=IST),
            tick["open"],
            tick["high"],
            tick["low"],
            tick["last_price"],
            tick["volume"],
        )


def scanner_from_history(candles: list[Candle], settings: dict, until: datetime) -> Scanner:
    """Return a scanner that already knows the last candles before the live scan begins."""
    scanner = Scanner(settings)
    for minutes in CANDLE_MINUTES:
        past = [c for c in candles if c.minutes == minutes and c.end <= until]
        for candle in past:
            # The marks are not needed here, because the chart page works out the past by itself.
            # All candles count, so the scanner knows if an earlier entry still waits for its exit
            scanner.place_marks({(candle.token, minutes): candle})
            scanner.add_closed(candle)
    return scanner


# ---------- Background work ----------


def read_ticks(tokens: list[int], events: queue.Queue) -> None:
    """Put every live tick into the queue."""
    try:
        for tick in stream_ticks(tokens):
            tick.pop("depth", None)  # Large, and not needed for candles
            events.put(("tick", tick))
    except Exception as exc:
        events.put(("error", exc))


def read_history(
    shares: dict[str, int], settings: dict, scan_from: datetime, today: date, events: queue.Queue
) -> None:
    """Load the last candles of every share, one by one, because Kite limits the speed."""
    try:
        if scan_from.time() > MARKET_OPEN:
            wait = (scan_from + HISTORY_DELAY - datetime.now(IST)).total_seconds()
            print(f"Market is open. Scanning starts with the {scan_from:%H:%M} candle.")
            clock.sleep(max(wait, 0))

        start = today - timedelta(days=HISTORY_DAYS)
        for number, (symbol, token) in enumerate(shares.items(), start=1):
            df = fetch_symbol(symbol, "kite", {symbol: token}, start, today, "minute")
            # Without history the scanner simply waits until it has seen enough live candles
            candles = [] if df is None else candles_from_minutes(token, df)
            events.put(("history", (token, scanner_from_history(candles, settings, scan_from))))
            if number % 50 == 0 or number == len(shares):
                print(f"History loaded: {number}/{len(shares)} shares")
    except Exception as exc:
        events.put(("error", exc))


# ---------- Main ----------


def run(shares: dict[str, int]) -> None:
    now = datetime.now(IST)
    names = {token: symbol for symbol, token in shares.items()}
    live = LiveRun(now)
    store = LiveStore.for_writing(now.date())
    stop_at = datetime.combine(now.date(), MARKET_CLOSE, tzinfo=IST) + STOP_AFTER_CLOSE

    events: queue.Queue = queue.Queue()
    history_args = (shares, load_settings(), live.scan_from, now.date(), events)
    threading.Thread(target=read_ticks, args=(list(names), events), daemon=True).start()
    threading.Thread(target=read_history, args=history_args, daemon=True).start()
    print(f"Streaming {len(shares)} shares. Press Ctrl+C to stop.")

    last_save = clock.monotonic()
    ticks = marks_today = 0
    minute = now.minute
    try:
        while True:
            now = datetime.now(IST)
            try:
                kind, value = events.get(timeout=SAVE_EVERY_SECONDS)
            except queue.Empty:
                live.advance(now)  # Quiet moment, so let the candles close by the laptop's clock
            else:
                if kind == "error":
                    raise value
                if kind == "history":
                    live.add_history(*value)
                else:
                    live.add_tick(value)
                    ticks += 1

            finished = now >= stop_at
            if finished:
                live.advance(now)
            if finished or clock.monotonic() - last_save >= SAVE_EVERY_SECONDS:
                candles, marks = live.take_updates()
                store.save(names, candles, marks, live.scan_from, now)
                marks_today += len(marks)
                last_save = clock.monotonic()
            if finished:
                print("Market closed. Live run finished.")
                return
            if now.minute != minute:
                minute = now.minute
                print(
                    f"{now:%H:%M} ticks: {ticks}, marks: {marks_today}, waiting: {events.qsize()}"
                )
                ticks = 0
    finally:
        store.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--symbols", nargs="+", help="only these NSE symbols")
    args = parser.parse_args()

    if datetime.now(IST).time() >= MARKET_CLOSE:
        raise SystemExit(
            "The market has closed for today. Start this before 9:15 on a trading day."
        )

    try:
        tokens = load_kite_tokens()
        symbols = args.symbols or load_symbols()
        # Some shares trade under a -BE name for a while (trade-to-trade segment)
        found = {symbol: tokens.get(symbol) or tokens.get(f"{symbol}-BE") for symbol in symbols}
        missing = [symbol for symbol, token in found.items() if token is None]
        if missing:
            print(f"Not found in Kite's share list: {', '.join(missing)}")
        shares = {symbol: token for symbol, token in found.items() if token is not None}
        if not shares:
            raise SystemExit("No shares to stream.")
        run(shares)
    except KiteLoginNeeded:
        raise SystemExit("Kite login is missing or expired. Run: kite auth login") from None
    except RuntimeError as exc:
        raise SystemExit(f"{exc} Start the live run again.") from None
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
