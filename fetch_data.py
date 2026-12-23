from pathlib import Path
import pandas as pd
import yfinance as yf

# List of 10 Nifty 500 NSE symbols to download
SYMBOLS = [
    "RELIANCE.NS",
    "TCS.NS",
    "HDFCBANK.NS",
    "ICICIBANK.NS",
    "INFY.NS",
    "SBIN.NS",
    "BHARTIARTL.NS",
    "ITC.NS",
    "LT.NS",
    "AXISBANK.NS",
]

# Output directory for Parquet files
DATA_DIR = Path("data")

# Download settings: 2 years of daily candles
PERIOD = "2y"
INTERVAL = "1d"


def fetch_and_save_symbol(symbol: str, output_dir: Path) -> bool:
    """Download daily OHLCV candles for one symbol and save them as Parquet."""
    print(f"Downloading {symbol}...")

    try:
        # Fetch 2 years of daily candle data from Yahoo Finance
        df = yf.download(
            symbol,
            period=PERIOD,
            interval=INTERVAL,
            auto_adjust=True,
            progress=False,
        )
    except Exception as exc:
        print(f"  [ERROR] Failed to download {symbol}: {exc}. Skipping.")
        return False

    # Skip if the response is missing or has no rows
    if df is None or df.empty:
        print(f"  [EMPTY] No data returned for {symbol}. Skipping.")
        return False

    # Flatten MultiIndex columns if yfinance returns (Price, Ticker) pairs
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df.columns.name = None

    # Convert the Date index into a regular column for clean Parquet storage
    df = df.reset_index()

    # Build the output file path (e.g., data/RELIANCE.parquet)
    ticker_name = symbol.removesuffix(".NS")
    output_path = output_dir / f"{ticker_name}.parquet"

    try:
        # Save the DataFrame as a Parquet file
        df.to_parquet(output_path, index=False)
    except Exception as exc:
        print(f"  [ERROR] Failed to save {symbol} to {output_path}: {exc}. Skipping.")
        return False

    print(f"  [SAVED] {len(df)} rows -> {output_path}")
    return True


def main() -> None:
    # Create the data folder if it does not already exist
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    succeeded = 0
    failed = 0

    # Loop through each symbol and download/save it independently
    for symbol in SYMBOLS:
        if fetch_and_save_symbol(symbol, DATA_DIR):
            succeeded += 1
        else:
            failed += 1

    # Print a summary of the run
    print(f"\nDone. Succeeded: {succeeded}/{len(SYMBOLS)}, Failed/Empty: {failed}/{len(SYMBOLS)}")


if __name__ == "__main__":
    main()
