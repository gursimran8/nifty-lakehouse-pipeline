"""Download candles for the latest Nifty 500 shares and save them as Parquet.

Kite (Zerodha) is the main source and needs `kite auth login` once a day.
Yahoo is the backup and needs no login. Each source has its own folder,
so Yahoo data can never overwrite Kite data.

Where it fits:
    Pipeline 1, daily run: step 1 of 3. Next: upload_data.py
    Pipeline 2, Yahoo backup: step 2 of 4, only if Kite data is missing. Next: upload_data.py
    Pipeline 5, minute data, by hand: step 1 of 3, with --minute. Next: upload_data.py
    Reads:  the Nifty 500 list from NSE, and candles from Kite or Yahoo
    Writes: one Parquet file per share in data/kite, data/kite_minute or data/yahoo
    The live files and backtest.py also use its functions to talk to Kite.

Usage:
    python fetch_data.py --limit 5         # quick test with 5 shares from Kite
    python fetch_data.py                   # all Nifty 500 shares, last 2 years
    python fetch_data.py --years 10        # longer history
    python fetch_data.py --minute          # 1-minute candles, last 90 days (Kite only)
    python fetch_data.py --source yahoo --days 30    # backup source, daily candles only
"""

import argparse
import json
import shutil
import subprocess
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

# Official Nifty 500 list. It changes when the index is rebalanced, so it is downloaded on every run
NIFTY500_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"
MIN_EXPECTED_SYMBOLS = 450

# Output folder, and the last good copy of the share list
DATA_DIR = Path("data")
SYMBOL_LIST_FILE = DATA_DIR / "lists" / "nifty500.csv"

# Today's candle is only complete after the market closes at 15:30 IST
IST = timezone(timedelta(hours=5, minutes=30))
CANDLE_READY_HOUR = 16

# Kite allows 3 candle requests per second, and a maximum period per request for each candle size
KITE_MAX_DAYS = {"day": 2000, "minute": 60}
PAUSE_SECONDS = {"kite": 0.35, "yahoo": 0.5}

# Yahoo sometimes leaves a recent daily candle empty. Hourly candles of this many days can fill it
YAHOO_FILL_DAYS = 7

# The backup is only useful if nearly every share has the latest day
YAHOO_MIN_UP_TO_DATE = 0.9

MAX_ATTEMPTS = 3
RETRY_WAIT_SECONDS = 5

PRICE_COLUMNS = ["Open", "High", "Low", "Close"]


class KiteLoginNeeded(Exception):
    """Raised when there is no valid Kite login, so there is no point in retrying."""


# ---------- Share list ----------


def clean_symbols(listing: pd.DataFrame) -> list[str]:
    """Return unique symbols, without the DUMMY placeholders NSE adds during demergers."""
    symbols = listing["Symbol"].dropna().astype(str).str.strip()
    symbols = symbols[~symbols.str.upper().str.startswith("DUMMY")]
    return symbols.drop_duplicates().tolist()


def load_symbols(use_saved_list: bool = False) -> list[str]:
    """Return the latest Nifty 500 symbols, or the last saved list if asked or if NSE fails."""
    if use_saved_list:
        return load_saved_symbols()

    try:
        listing = pd.read_csv(NIFTY500_URL, storage_options={"User-Agent": "Mozilla/5.0"})
        symbols = clean_symbols(listing)
        # A short list means something is wrong with the file, so do not trust it
        if len(symbols) < MIN_EXPECTED_SYMBOLS:
            raise ValueError(f"only {len(symbols)} symbols in the downloaded list")
        SYMBOL_LIST_FILE.parent.mkdir(parents=True, exist_ok=True)
        listing.to_csv(SYMBOL_LIST_FILE, index=False)
        print(f"Loaded {len(symbols)} symbols from the latest Nifty 500 list")
        return symbols
    except Exception as exc:
        print(f"[WARNING] Could not use the latest list: {exc}")
    return load_saved_symbols()


def load_saved_symbols() -> list[str]:
    """Return the symbols from the last saved list."""
    if not SYMBOL_LIST_FILE.exists():
        raise SystemExit("No saved share list found. Stopping.")

    symbols = clean_symbols(pd.read_csv(SYMBOL_LIST_FILE))
    print(f"Using the last saved list with {len(symbols)} symbols")
    return symbols


# ---------- Kite (main source) ----------


def run_kite(*args: str):
    """Run a read-only Kite CLI command and return its JSON output."""
    result = subprocess.run(
        ["kite", "--json", *args], capture_output=True, text=True, encoding="utf-8", timeout=300
    )
    if result.returncode != 0:
        message = (result.stdout.strip() or result.stderr.strip())[:500]
        # Kite CLI mentions this command when the login is missing or expired
        if "kite auth login" in message:
            raise KiteLoginNeeded
        raise RuntimeError(message)
    return json.loads(result.stdout)


def load_kite_tokens() -> dict[str, int]:
    """Return Kite's numeric ID for every NSE share, keyed by symbol."""
    print("Loading Kite share IDs...")
    # The full list is large, so it goes to a temporary folder that is deleted afterwards
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "instruments.json"
        run_kite("market", "instruments", "--out", str(path))
        instruments = json.loads(path.read_text(encoding="utf-8"))
    return {
        item["tradingsymbol"]: item["instrument_token"]
        for item in instruments
        if item["exchange"] == "NSE" and item["instrument_type"] == "EQ"
    }


def download_from_kite(token: int, start: date, end: date, interval: str) -> pd.DataFrame:
    """Download candles from Kite, in parts if the period is longer than one request allows."""
    candles = []
    part_start = start
    while part_start <= end:
        part_end = min(part_start + timedelta(days=KITE_MAX_DAYS[interval] - 1), end)
        response = run_kite(
            "historical", "candles",
            "--instrument-token", str(token),
            "--interval", interval,
            "--from", f"{part_start} 00:00:00",
            "--to", f"{part_end} 23:59:59",
        )  # fmt: skip
        candles.extend(response["candles"])
        part_start = part_end + timedelta(days=1)
        time.sleep(PAUSE_SECONDS["kite"])

    # Each candle is a list: time, open, high, low, close, volume
    df = pd.DataFrame(
        [candle[:6] for candle in candles], columns=["Date", *PRICE_COLUMNS, "Volume"]
    )
    # Keep Indian time without the +0530 part. Daily candles need only the date
    df["Date"] = df["Date"].str[:10] if interval == "day" else df["Date"].str[:19]
    return df


# ---------- Yahoo (backup source) ----------


def request_yahoo(symbol: str, start: date, end: date, interval: str) -> pd.DataFrame:
    """Download candles of one size from Yahoo, without its dividend adjustment."""
    import yfinance as yf

    df = yf.download(
        f"{symbol}.NS",
        start=start.isoformat(),
        end=(end + timedelta(days=1)).isoformat(),  # Yahoo leaves out the end date
        interval=interval,
        auto_adjust=False,
        progress=False,
    )
    time.sleep(PAUSE_SECONDS["yahoo"])
    if df is None or df.empty:
        return pd.DataFrame(columns=["Date", *PRICE_COLUMNS, "Volume"])

    # Flatten MultiIndex columns if yfinance returns (Price, Ticker) pairs
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.columns.name = None
    # Yahoo calls the time column "Date" for daily candles and "Datetime" for hourly ones
    df = df.rename_axis("Date").reset_index()
    return df[["Date", *PRICE_COLUMNS, "Volume"]]


def build_daily_from_hourly(hourly: pd.DataFrame) -> pd.DataFrame:
    """Turn hourly candles into daily ones: first open, highest high, lowest low, last close."""
    hourly = hourly.dropna(subset=PRICE_COLUMNS).sort_values("Date")
    times = pd.to_datetime(hourly["Date"])
    if times.dt.tz is not None:
        times = times.dt.tz_convert(IST).dt.tz_localize(None)
    return (
        hourly.assign(Date=times.dt.normalize())
        .groupby("Date", as_index=False)
        .agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
    )


def fill_missing_days(daily: pd.DataFrame, hourly: pd.DataFrame) -> pd.DataFrame:
    """Add a daily candle built from hourly ones, only for days Yahoo left empty."""
    daily = daily.dropna(subset=PRICE_COLUMNS)
    built = build_daily_from_hourly(hourly)
    built = built[~built["Date"].isin(daily["Date"])]
    return pd.concat([daily, built], ignore_index=True) if len(built) else daily


def download_from_yahoo(symbol: str, start: date, end: date) -> pd.DataFrame:
    """Download daily candles from Yahoo and fill recent days that it left empty."""
    daily = request_yahoo(symbol, start, end, "1d")
    if daily.empty:
        return daily

    # The last close of the day can differ a little from the official close.
    # That is fine for a backup, because the next Kite run replaces it
    recent = daily[daily["Date"] >= pd.Timestamp(end - timedelta(days=YAHOO_FILL_DAYS))]
    has_empty_day = recent[PRICE_COLUMNS].isna().any(axis=None)
    if has_empty_day or daily["Date"].max() < pd.Timestamp(end):
        hourly = request_yahoo(symbol, end - timedelta(days=YAHOO_FILL_DAYS), end, "1h")
        if not hourly.empty:
            daily = fill_missing_days(daily, hourly)
    return daily


# ---------- Clean and save ----------


def clean_candles(df: pd.DataFrame, source: str, end: date) -> pd.DataFrame:
    """Give every file the same columns and types, so Spark can read them together."""
    df = df[["Date", *PRICE_COLUMNS, "Volume"]].dropna(subset=PRICE_COLUMNS)
    df["Date"] = pd.to_datetime(df["Date"]).astype("datetime64[ms]")
    df[PRICE_COLUMNS] = df[PRICE_COLUMNS].astype("float64")
    df["Volume"] = df["Volume"].fillna(0).astype("int64")
    df["source"] = source

    # Leave out today's candles while the market is still open
    df = df[df["Date"] < pd.Timestamp(end) + pd.Timedelta(days=1)]
    return df.drop_duplicates(subset="Date").sort_values("Date").reset_index(drop=True)


def fetch_symbol(
    symbol: str, source: str, tokens: dict[str, int], start: date, end: date, interval: str
) -> pd.DataFrame | None:
    """Return clean candles for one share, retrying on errors, or None if it failed."""
    # Some shares trade under a -BE name for a while (trade-to-trade segment)
    token = tokens.get(symbol) or tokens.get(f"{symbol}-BE")
    if source == "kite" and token is None:
        print("  Not found in Kite's share list")
        return None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            if source == "kite":
                raw = download_from_kite(token, start, end, interval)
            else:
                raw = download_from_yahoo(symbol, start, end)
            if raw.empty:
                raise RuntimeError("no data returned")
            return clean_candles(raw, source, end)
        except KiteLoginNeeded:
            raise
        except Exception as exc:
            print(f"  Attempt {attempt}/{MAX_ATTEMPTS} failed: {exc}")
        if attempt < MAX_ATTEMPTS:
            time.sleep(RETRY_WAIT_SECONDS * attempt)
    return None


def last_complete_day(now: datetime) -> date:
    """Return today if the market has closed, otherwise yesterday."""
    return now.date() if now.hour >= CANDLE_READY_HOUR else now.date() - timedelta(days=1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", choices=["kite", "yahoo"], default="kite")
    parser.add_argument("--years", type=int, default=2, help="years of daily candles (default: 2)")
    parser.add_argument("--minute", action="store_true", help="fetch 1-minute candles")
    parser.add_argument(
        "--days", type=int, help="days of candles, used instead of --years (1-minute default: 90)"
    )
    parser.add_argument(
        "--saved-list", action="store_true", help="use the saved share list, not NSE's latest"
    )
    parser.add_argument("--limit", type=int, help="only fetch the first N shares, for testing")
    args = parser.parse_args()

    if args.minute and args.source != "kite":
        raise SystemExit("1-minute candles are only available from Kite.")
    if args.source == "kite" and shutil.which("kite") is None:
        raise SystemExit("Kite CLI is not installed, or the terminal needs a restart.")

    end = last_complete_day(datetime.now(IST))
    interval = "minute" if args.minute else "day"
    days = args.days or (90 if args.minute else 365 * args.years)
    start = end - timedelta(days=days)
    # 1-minute files go to data/kite_minute, so they never mix with the daily files
    output_dir = DATA_DIR / (f"{args.source}_minute" if args.minute else args.source)
    output_dir.mkdir(parents=True, exist_ok=True)

    symbols = load_symbols(use_saved_list=args.saved_list)
    if args.limit is not None:
        symbols = symbols[: args.limit]
    print(f"Fetching {interval} candles from {args.source} for {len(symbols)} shares")
    print(f"Period: {start} to {end}")

    failed = []
    up_to_date = 0
    try:
        tokens = load_kite_tokens() if args.source == "kite" else {}
        for number, symbol in enumerate(symbols, start=1):
            print(f"[{number}/{len(symbols)}] {symbol}")
            df = fetch_symbol(symbol, args.source, tokens, start, end, interval)
            if df is None or df.empty:
                failed.append(symbol)
                continue
            df.to_parquet(output_dir / f"{symbol}.parquet", index=False)
            last_date = df["Date"].max().date()
            up_to_date += last_date == end
            print(f"  Saved {len(df)} rows, last date {last_date}")
    except KiteLoginNeeded:
        raise SystemExit("Kite login is missing or expired. Run: kite auth login") from None

    # Print a summary of the run
    print(f"\nDone. Saved: {len(symbols) - len(failed)}/{len(symbols)} in {output_dir}")
    if failed:
        print(f"Failed: {', '.join(failed)}")
    print(f"Shares with a candle for {end}: {up_to_date}")

    # Stop the backup loudly instead of uploading old data with a green tick
    if args.source == "yahoo" and up_to_date < YAHOO_MIN_UP_TO_DATE * len(symbols):
        raise SystemExit(f"Too few candles for {end}. Market holiday, or Yahoo is late.")


if __name__ == "__main__":
    main()
