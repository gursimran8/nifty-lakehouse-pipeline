"""Local chart page: candles of one share, with a mark where the dummy scan rules matched.

Needs that day's `kite auth login`. It only reads prices and never places orders.

Usage:
    streamlit run live_chart.py
"""

from datetime import date, datetime, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from fetch_data import (
    IST,
    SYMBOL_LIST_FILE,
    KiteLoginNeeded,
    download_from_kite,
    load_kite_tokens,
    load_saved_symbols,
)
from live_candles import Candle
from live_scan import (
    DAY_MINUTES,
    Mark,
    candles_from_days,
    candles_from_minutes,
    load_settings,
    scan_stored,
)

# Extra candles before the chart begins only prepare the averages
CANDLE_SIZES = {
    "1 minute": {"minutes": 1, "fetch_days": 7, "show_days": 1},
    "5 minutes": {"minutes": 5, "fetch_days": 12, "show_days": 3},
    "Daily": {"minutes": DAY_MINUTES, "fetch_days": 400, "show_days": 120},
}

UP, DOWN = "#1baf7a", "#e34948"
MARK_STYLES = {
    "Scan A": {"color": "#2a78d6", "symbol": "triangle-up"},
    "Scan B": {"color": "#eda100", "symbol": "diamond"},
    "Scan A + Scan B": {"color": "#4a3aa7", "symbol": "star"},
}


# ---------- Data ----------


@st.cache_data(ttl="12h", show_spinner="Loading the share list from Kite...")
def get_tokens() -> dict[str, int]:
    return load_kite_tokens()


@st.cache_data(ttl="1m", show_spinner="Loading candles from Kite...")
def get_candles(token: int, interval: str, days: int, today: date) -> pd.DataFrame:
    return download_from_kite(token, today - timedelta(days=days), today, interval)


def load_candles(token: int, size: dict, now: datetime) -> list[Candle]:
    """Return the candles of the chosen size, oldest first."""
    if size["minutes"] == DAY_MINUTES:
        return candles_from_days(token, get_candles(token, "day", size["fetch_days"], now.date()))
    df = get_candles(token, "minute", size["fetch_days"], now.date())
    return [c for c in candles_from_minutes(token, df) if c.minutes == size["minutes"]]


def join_marks(marks: list[Mark]) -> pd.DataFrame:
    """Return one row per marked candle, so two rules on one candle do not hide each other."""
    columns = ["marked_at", "matched_at", "price", "rule"]
    rows = pd.DataFrame([[getattr(m, name) for name in columns] for m in marks], columns=columns)
    if rows.empty:
        return rows
    return rows.groupby(["marked_at", "matched_at", "price"], as_index=False)["rule"].agg(
        " + ".join
    )


# ---------- Chart ----------


def draw_chart(candles: list[Candle], marks: pd.DataFrame, time_format: str) -> go.Figure:
    """Draw the candles, and each mark at the open price of its candle."""
    figure = go.Figure(
        go.Candlestick(
            x=[c.start.strftime(time_format) for c in candles],
            open=[c.open for c in candles],
            high=[c.high for c in candles],
            low=[c.low for c in candles],
            close=[c.close for c in candles],
            increasing={"line": {"color": UP, "width": 1.5}, "fillcolor": UP},
            decreasing={"line": {"color": DOWN, "width": 1.5}, "fillcolor": DOWN},
            name="",
            showlegend=False,
        )
    )
    for rule, style in MARK_STYLES.items():
        chosen = marks[marks["rule"] == rule]
        if chosen.empty:
            continue
        figure.add_scatter(
            x=chosen["marked_at"].dt.strftime(time_format),
            y=chosen["price"],
            mode="markers",
            name=rule,
            marker={**style, "size": 13, "line": {"color": "white", "width": 1.5}},
            customdata=chosen["matched_at"].dt.strftime(time_format),
            hovertemplate=(
                f"Strategy satisfied: {rule}<br>Matched candle: %{{customdata}}"
                "<br>Marked candle: %{x}, open %{y:.2f}<extra></extra>"
            ),
        )
    # Text on the time axis leaves no empty gap for nights, weekends and holidays
    figure.update_xaxes(type="category", nticks=10, rangeslider_visible=False, showgrid=False)
    figure.update_yaxes(tickformat=".2f", side="right")
    figure.update_layout(
        height=560,
        margin={"l": 10, "r": 10, "t": 30, "b": 10},
        legend={"orientation": "h", "y": 1.06, "x": 0},
        dragmode="pan",
    )
    return figure


# ---------- Page ----------


def main() -> None:
    st.set_page_config(page_title="Nifty scan chart", layout="wide")
    st.title("Nifty scan chart")
    st.caption("Dummy scan rules, for learning only. This page never places orders.")

    now = datetime.now(IST)
    try:
        tokens = get_tokens()
        # Prefer the Nifty 500 list from the last daily run, otherwise offer every NSE share
        saved = load_saved_symbols() if SYMBOL_LIST_FILE.exists() else tokens
        symbols = sorted(symbol for symbol in saved if symbol in tokens)

        left, right, button = st.columns([3, 2, 1], vertical_alignment="bottom")
        default = symbols.index("RELIANCE") if "RELIANCE" in symbols else 0
        symbol = left.selectbox("Share", symbols, index=default)
        size_name = right.selectbox("Candle size", list(CANDLE_SIZES), index=1)
        if button.button("Refresh", width="stretch"):
            get_candles.clear()

        size = CANDLE_SIZES[size_name]
        candles = load_candles(tokens[symbol], size, now)
    except KiteLoginNeeded:
        st.error("Kite login is missing or expired. Run `kite auth login`, then press R here.")
        st.stop()

    if not candles:
        st.warning("Kite returned no candles for this share.")
        st.stop()

    marks = scan_stored(candles, load_settings(), now)
    first_day = sorted({c.start.date() for c in candles})[-size["show_days"] :][0]
    shown = [c for c in candles if c.start.date() >= first_day]
    joined = join_marks([m for m in marks if m.marked_at.date() >= first_day])

    is_daily = size["minutes"] == DAY_MINUTES
    time_format = "%d %b %Y" if is_daily else "%d %b %H:%M"
    last = shown[-1]
    state = "closed" if last.end <= now else "still running"
    st.write(
        f"**{symbol}**, last price {last.close:,.2f}. "
        f"Last candle: {last.start.strftime(time_format)}, {state}. Marks: {len(joined)}."
    )
    st.plotly_chart(
        draw_chart(shown, joined, time_format),
        width="stretch",
        config={"scrollZoom": True, "displaylogo": False},
    )

    st.subheader("Matches, newest first")
    if joined.empty:
        st.write("No matches in this period.")
        return
    table = joined.sort_values("marked_at", ascending=False)
    st.dataframe(
        pd.DataFrame(
            {
                "Rule": table["rule"],
                "Matched candle": table["matched_at"].dt.strftime(time_format),
                "Marked candle": table["marked_at"].dt.strftime(time_format),
                "Open price": table["price"].map("{:.2f}".format),
            }
        ),
        hide_index=True,
        width="stretch",
    )


if __name__ == "__main__":
    main()
