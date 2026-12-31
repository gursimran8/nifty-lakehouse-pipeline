"""Indicators for the chart page, with the usual default settings of trading charts.

The chart draws them, and backtest.py tries them as entry filters. The dummy scan rules do not
use them.

Where it fits:
    Pipeline 3, live marks: a helper of live_chart.py and backtest.py. It is never started by itself
    Reads:  a table of candles
    Gives:  the same table with SMA, Bollinger Bands, RSI and MACD added
    The daily tables in Databricks do not use it. Their indicators are made in 02_silver.
"""

import pandas as pd

SHORT_AVERAGE = 20
LONG_AVERAGE = 50
BAND_WIDTH = 2  # Bollinger Bands: standard deviations above and below the 20-candle average
RSI_CANDLES = 14
MACD_FAST, MACD_SLOW, MACD_SIGNAL = 12, 26, 9


def rsi(close: pd.Series, candles: int = RSI_CANDLES) -> pd.Series:
    """Return RSI with Wilder's smoothing, where older candles fade out slowly."""
    change = close.diff()
    smooth = {"alpha": 1 / candles, "min_periods": candles, "adjust": False}
    gain = change.clip(lower=0).ewm(**smooth).mean()
    loss = (-change.clip(upper=0)).ewm(**smooth).mean()
    # Written this way, a loss of 0 gives 100 and never a division by zero
    return (100 * gain / (gain + loss)).where(gain + loss > 0)


def add_indicators(candles: pd.DataFrame) -> pd.DataFrame:
    """Add every indicator as a column. A value stays empty until it has enough candles."""
    df = candles.copy()
    close = df["close"]
    df["sma_short"] = close.rolling(SHORT_AVERAGE).mean()
    df["sma_long"] = close.rolling(LONG_AVERAGE).mean()

    spread = BAND_WIDTH * close.rolling(SHORT_AVERAGE).std(ddof=0)
    df["band_upper"] = df["sma_short"] + spread
    df["band_lower"] = df["sma_short"] - spread

    df["rsi"] = rsi(close)

    fast = close.ewm(span=MACD_FAST, min_periods=MACD_SLOW, adjust=False).mean()
    slow = close.ewm(span=MACD_SLOW, min_periods=MACD_SLOW, adjust=False).mean()
    df["macd"] = fast - slow
    df["macd_signal"] = (
        df["macd"].ewm(span=MACD_SIGNAL, min_periods=MACD_SIGNAL, adjust=False).mean()
    )
    df["macd_histogram"] = df["macd"] - df["macd_signal"]
    return df
