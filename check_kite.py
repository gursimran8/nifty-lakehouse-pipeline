"""Check if the latest Kite candles reached Databricks, to decide if the Yahoo backup is needed.

The Kite upload replaces every file, so the time a file last changed shows when Kite last ran.
On GitHub the answer is also written to the step output "needed", for the next steps.
The share names in Databricks are saved too. The backup fetches exactly those shares, so it adds
no shares that Kite skips, and it works when NSE blocks the list download.

Where it fits:
    Pipeline 2, Yahoo backup: step 1 of 4. Next: fetch_data.py, only if Kite data is missing
    Reads:  the times of the Kite files in the Databricks volume
    Writes: the answer "needed" for GitHub Actions, and the share list in data/lists

Usage:
    python check_kite.py
"""

import os
from datetime import datetime, time

import pandas as pd

from fetch_data import CANDLE_READY_HOUR, IST, SYMBOL_LIST_FILE, last_complete_day
from upload_data import connect

# A complete Kite upload has 497 files. Fewer fresh files means the upload did not finish
MIN_FRESH_FILES = 450


def backup_is_needed(changed_at: list[datetime], now: datetime) -> bool:
    """Return True if too few files changed since the last complete trading day closed."""
    closed_at = datetime.combine(last_complete_day(now), time(CANDLE_READY_HOUR), tzinfo=IST)
    fresh = sum(changed >= closed_at for changed in changed_at)
    print(f"Kite files changed since {closed_at:%d %b %Y %H:%M}: {fresh} of {len(changed_at)}")
    return fresh < MIN_FRESH_FILES


def save_share_list(file_names: list[str]) -> None:
    """Save the shares already in Databricks as the list for fetch_data.py --saved-list."""
    symbols = sorted(name.removesuffix(".parquet") for name in file_names)
    SYMBOL_LIST_FILE.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"Symbol": symbols}).to_csv(SYMBOL_LIST_FILE, index=False)
    print(f"Saved {len(symbols)} share names from Databricks")


def main() -> None:
    client, volume_path = connect()
    files = [
        item
        for item in client.files.list_directory_contents(f"{volume_path}/kite")
        if item.name.endswith(".parquet")
    ]
    changed_at = [datetime.fromtimestamp(item.last_modified / 1000, tz=IST) for item in files]
    needed = backup_is_needed(changed_at, datetime.now(IST))
    print("Yahoo backup is needed." if needed else "Kite data is there. Nothing to do.")

    if output_file := os.environ.get("GITHUB_OUTPUT"):
        with open(output_file, "a", encoding="utf-8") as file:
            file.write(f"needed={str(needed).lower()}\n")
        save_share_list([item.name for item in files])


if __name__ == "__main__":
    main()
