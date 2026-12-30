"""Tests for check_kite.py. They need no internet and no Databricks login."""

from datetime import datetime

import check_kite
import fetch_data
from check_kite import backup_is_needed, save_share_list
from fetch_data import IST, load_symbols

EVENING = datetime(2026, 12, 30, 19, 47, tzinfo=IST)


def test_no_backup_when_kite_ran_today():
    changed_at = [datetime(2026, 12, 30, 16, 45, tzinfo=IST)] * 497
    assert not backup_is_needed(changed_at, EVENING)


def test_backup_when_laptop_was_off():
    changed_at = [datetime(2026, 12, 29, 16, 45, tzinfo=IST)] * 497
    assert backup_is_needed(changed_at, EVENING)


def test_backup_when_kite_upload_stopped_halfway():
    today = [datetime(2026, 12, 30, 16, 45, tzinfo=IST)] * 200
    yesterday = [datetime(2026, 12, 29, 16, 45, tzinfo=IST)] * 297
    assert backup_is_needed(today + yesterday, EVENING)


def test_shares_come_from_databricks_when_nse_blocks_the_list(tmp_path, monkeypatch):
    list_file = tmp_path / "lists" / "nifty500.csv"
    monkeypatch.setattr(check_kite, "SYMBOL_LIST_FILE", list_file)
    monkeypatch.setattr(fetch_data, "SYMBOL_LIST_FILE", list_file)
    # NSE sent a web page instead of the list, as on 30 Dec 2026
    page = tmp_path / "blocked.html"
    page.write_text("<html>\n<p>a, b, c</p>\n<p>a, b, c, d, e, f</p>\n</html>", encoding="utf-8")
    monkeypatch.setattr(fetch_data, "NIFTY500_URL", page.as_uri())

    save_share_list(["M&M.parquet", "ABB.parquet"])

    assert load_symbols() == ["ABB", "M&M"]
