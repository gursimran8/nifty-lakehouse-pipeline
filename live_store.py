"""Small local database that connects the live run with the chart page.

`live_run.py` writes and `live_chart.py` reads. They are separate programs, so they need a shared
place. There is one SQLite file per day in data/live. Old files are deleted when a new run starts.

Where it fits:
    Pipeline 3, live marks: step 3 of 4. Before: live_scan.py. Next: live_chart.py
    Reads and writes: one SQLite file per day in data/live
"""

import sqlite3
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path

from fetch_data import DATA_DIR, IST
from live_candles import Candle
from live_scan import Mark

LIVE_DIR = DATA_DIR / "live"

TABLES = """
CREATE TABLE IF NOT EXISTS candles (
    symbol TEXT, minutes INTEGER, start INTEGER, token INTEGER,
    open REAL, high REAL, low REAL, close REAL, volume INTEGER,
    PRIMARY KEY (symbol, minutes, start)
);
CREATE TABLE IF NOT EXISTS marks (
    symbol TEXT, rule TEXT, minutes INTEGER, matched_at INTEGER, token INTEGER,
    marked_at INTEGER, price REAL,
    PRIMARY KEY (symbol, rule, minutes, matched_at)
);
CREATE TABLE IF NOT EXISTS runs (scan_from INTEGER PRIMARY KEY, last_seen INTEGER);
"""


def to_seconds(moment: datetime) -> int:
    return int(moment.timestamp())


def to_moment(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, tz=IST)


class LiveStore:
    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(path, timeout=10)

    @classmethod
    def for_writing(cls, day: date, folder: Path = LIVE_DIR) -> "LiveStore":
        """Open the file of the day, and delete the files of earlier days."""
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*.db*"):
            if not old.name.startswith(day.isoformat()):
                try:
                    old.unlink()
                except PermissionError:
                    print(f"Could not delete {old.name}, because it is open. Next run deletes it.")
        store = cls(folder / f"{day}.db")
        # WAL lets the chart read while the live run writes
        store.db.execute("PRAGMA journal_mode=WAL")
        store.db.execute("PRAGMA synchronous=NORMAL")
        store.db.executescript(TABLES)
        return store

    @classmethod
    def for_reading(cls, day: date, folder: Path = LIVE_DIR) -> "LiveStore | None":
        """Open the file of the day, or return None if there was no live run that day."""
        path = folder / f"{day}.db"
        if not path.exists():
            return None
        store = cls(path)
        ready = store.db.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'runs'")
        if ready.fetchone()[0] == 0:
            store.close()
            return None
        return store

    def close(self) -> None:
        self.db.close()

    # ---------- Write ----------

    def save(
        self,
        names: dict[int, str],
        candles: Iterable[Candle],
        marks: Iterable[Mark],
        scan_from: datetime,
        now: datetime,
    ) -> None:
        """Save everything in one go. A candle that is still running is replaced every time."""
        with self.db:
            self.db.executemany(
                "INSERT OR REPLACE INTO candles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (names[c.token], c.minutes, to_seconds(c.start), c.token)
                    + (c.open, c.high, c.low, c.close, c.volume)
                    for c in candles
                ],
            )
            # A mark never changes, so an existing one is kept
            self.db.executemany(
                "INSERT OR IGNORE INTO marks VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (names[m.token], m.rule, m.minutes, to_seconds(m.matched_at), m.token)
                    + (to_seconds(m.marked_at), m.price)
                    for m in marks
                ],
            )
            self.db.execute(
                "INSERT OR REPLACE INTO runs VALUES (?, ?)",
                (to_seconds(scan_from), to_seconds(now)),
            )

    # ---------- Read ----------

    def candles(self, symbol: str, minutes: int) -> list[Candle]:
        rows = self.db.execute(
            "SELECT token, start, open, high, low, close, volume FROM candles "
            "WHERE symbol = ? AND minutes = ? ORDER BY start",
            (symbol, minutes),
        )
        return [Candle(token, minutes, to_moment(start), *rest) for token, start, *rest in rows]

    def marks(self, symbol: str, minutes: int) -> list[Mark]:
        rows = self.db.execute(
            "SELECT rule, token, matched_at, marked_at, price FROM marks "
            "WHERE symbol = ? AND minutes = ? ORDER BY marked_at",
            (symbol, minutes),
        )
        return [
            Mark(rule, token, minutes, to_moment(matched), to_moment(marked), price)
            for rule, token, matched, marked, price in rows
        ]

    def newest_marks(self, minutes: int, limit: int) -> list[tuple[str, Mark]]:
        """Return the newest marks of all shares, with the share name."""
        rows = self.db.execute(
            "SELECT symbol, rule, token, matched_at, marked_at, price FROM marks "
            "WHERE minutes = ? ORDER BY marked_at DESC, symbol, rule LIMIT ?",
            (minutes, limit),
        )
        return [
            (symbol, Mark(rule, token, minutes, to_moment(matched), to_moment(marked), price))
            for symbol, rule, token, matched, marked, price in rows
        ]

    def runs(self) -> list[tuple[datetime, datetime]]:
        """Return from when to when each live run of the day was scanning."""
        rows = self.db.execute("SELECT scan_from, last_seen FROM runs ORDER BY scan_from")
        return [(to_moment(scan_from), to_moment(last_seen)) for scan_from, last_seen in rows]
