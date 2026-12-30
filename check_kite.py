"""Check if the latest Kite candles reached Databricks, to decide if the Yahoo backup is needed.

The Kite upload replaces every file, so the time a file last changed shows when Kite last ran.
On GitHub the answer is also written to the step output "needed", for the next steps.

Usage:
    python check_kite.py
"""

import os
from datetime import datetime, time

from fetch_data import CANDLE_READY_HOUR, IST, last_complete_day
from upload_data import connect

# A complete Kite upload has 497 files. Fewer fresh files means the upload did not finish
MIN_FRESH_FILES = 450


def backup_is_needed(changed_at: list[datetime], now: datetime) -> bool:
    """Return True if too few files changed since the last complete trading day closed."""
    closed_at = datetime.combine(last_complete_day(now), time(CANDLE_READY_HOUR), tzinfo=IST)
    fresh = sum(changed >= closed_at for changed in changed_at)
    print(f"Kite files changed since {closed_at:%d %b %Y %H:%M}: {fresh} of {len(changed_at)}")
    return fresh < MIN_FRESH_FILES


def main() -> None:
    client, volume_path = connect()
    changed_at = [
        datetime.fromtimestamp(item.last_modified / 1000, tz=IST)
        for item in client.files.list_directory_contents(f"{volume_path}/kite")
        if item.name.endswith(".parquet")
    ]
    needed = backup_is_needed(changed_at, datetime.now(IST))
    print("Yahoo backup is needed." if needed else "Kite data is there. Nothing to do.")

    if output_file := os.environ.get("GITHUB_OUTPUT"):
        with open(output_file, "a", encoding="utf-8") as file:
            file.write(f"needed={str(needed).lower()}\n")


if __name__ == "__main__":
    main()
