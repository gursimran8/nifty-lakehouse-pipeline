"""Tests for indicators.py, with prices whose answers are easy to work out by hand."""

import pandas as pd
import pytest

from indicators import add_indicators, rsi


def indicators(closes: list[float]) -> pd.DataFrame:
    return add_indicators(pd.DataFrame({"close": [float(close) for close in closes]}))


def test_averages_stay_empty_until_there_are_enough_candles():
    df = indicators(list(range(1, 51)))
    assert df["sma_short"].first_valid_index() == 19
    assert df["sma_short"][19] == pytest.approx(10.5)
    assert df["sma_long"][49] == pytest.approx(25.5)


def test_flat_prices_give_closed_bands_and_zero_macd():
    last = indicators([100] * 60).iloc[-1]
    assert last["band_upper"] == last["band_lower"] == 100
    assert last["macd"] == last["macd_signal"] == last["macd_histogram"] == 0


def test_bollinger_bands_are_two_deviations_away():
    # Half the closes are 99 and half are 101, so one standard deviation is exactly 1
    last = indicators([99, 101] * 10).iloc[-1]
    assert (last["band_lower"], last["band_upper"]) == pytest.approx((98, 102))


def test_rsi_limits():
    assert rsi(pd.Series(range(100, 130), dtype=float)).iloc[-1] == 100
    assert rsi(pd.Series(range(130, 100, -1), dtype=float)).iloc[-1] == 0


def test_rsi_with_wilder_smoothing():
    # 14 changes with an average gain of 1 and loss of 0, then one fall of 13
    closes = [100.0 + i for i in range(16)] + [102.0]
    # New average gain 13/14, new average loss 13/14, so RSI is 50
    assert rsi(pd.Series(closes)).iloc[-1] == pytest.approx(50)
