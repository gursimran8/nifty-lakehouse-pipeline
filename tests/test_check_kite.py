"""Tests for check_kite.py. They need no internet and no Databricks login."""

from datetime import datetime

from check_kite import backup_is_needed
from fetch_data import IST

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
