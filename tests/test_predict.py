"""Tests for predict.py. The most important one: no clue may know anything about tomorrow."""

import numpy as np
import pandas as pd
import pytest

from predict import PARTS, add_to_log, build_table, make_clues, simple_guess


def make_days(count: int = 120, symbol: str = "A", seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, count)))
    opened = np.r_[100, close[:-1]]
    return pd.DataFrame(
        {
            "Date": pd.bdate_range("2026-01-01", periods=count),
            "Open": opened,
            "High": np.maximum(opened, close) * 1.01,
            "Low": np.minimum(opened, close) * 0.99,
            "Close": close,
            "Volume": rng.integers(1000, 9000, count),
            "Symbol": symbol,
        }
    )


def test_clues_do_not_change_when_the_future_changes():
    days = make_days()
    changed = days.copy()
    changed.loc[100:, [*PARTS, "Volume"]] *= 3
    pd.testing.assert_frame_equal(make_clues(days)[:100], make_clues(changed)[:100])


def test_simple_guess_is_the_usual_day_after_the_last_close():
    # Every day opens 1% above the close before it and ends 2% above it
    close = 100 * 1.02 ** np.arange(80)
    before = close / 1.02
    days = pd.DataFrame(
        {"Open": before * 1.01, "High": before * 1.03, "Low": before * 0.99, "Close": close}
    )
    guess = simple_guess(days)
    assert guess.loc[70].tolist() == pytest.approx(days.loc[70, PARTS].tolist())


def test_answers_are_tomorrows_candle_of_the_same_share():
    days = pd.concat([make_days(seed=1), make_days(symbol="B", seed=2)], ignore_index=True)
    clues, answers, guess = build_table(days)
    row = 70
    expected = (days["High"][row + 1] / days["Close"][row] - 1) * 100
    assert answers["High"][row] == pytest.approx(expected)
    # The guess stands on the same row, and is also in percent from today's close
    before = days["Close"].shift()
    usual = (days["High"] / before)[row - 59 : row + 1].median()
    assert guess["High"][row] == pytest.approx((usual - 1) * 100)
    # The last day of share A has no tomorrow, so it must not use share B
    assert 119 not in clues.index


def test_log_keeps_one_line_per_setting(tmp_path):
    def scores(value: float) -> dict:
        table = pd.DataFrame({"Better by %": [value] * 4}, index=PARTS)
        return {"tuning days": table, "learning days": table + 5}

    file = tmp_path / "log.csv"
    add_to_log({"depth": 5}, scores(1), file)
    add_to_log({"depth": 3}, scores(2), file)
    add_to_log({"depth": 3}, scores(2), file)
    log = pd.read_csv(file)
    assert log[["depth", "score", "learning_score"]].to_numpy().tolist() == [[5, 1, 6], [3, 2, 7]]
