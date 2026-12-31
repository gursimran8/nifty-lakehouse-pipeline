"""Local chart page: candles of one share, with a mark where the dummy scan rules matched.

While `live_run.py` runs in another window, the chart moves by itself. Without it, the page shows
Kite's stored candles.

Needs that day's `kite auth login`. It only reads prices and never places orders.

Where it fits:
    Pipeline 3, live marks: step 4 of 4, the page you look at. Start it in a second window
    Reads:  data/live (today's live candles and marks), and older candles from Kite
    Uses:   indicators.py for the lines, and live_scan.py for the marks of earlier candles
    Shows:  candles, marks, indicators and sliders in the browser. It saves nothing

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
from indicators import (
    LONG_AVERAGE,
    MACD_FAST,
    MACD_SIGNAL,
    MACD_SLOW,
    RSI_CANDLES,
    SHORT_AVERAGE,
    add_indicators,
)
from live_candles import Candle
from live_scan import (
    DAY_MINUTES,
    EXIT,
    Mark,
    candles_from_days,
    candles_from_minutes,
    load_settings,
    scan_stored,
)
from live_store import LiveStore

# Extra candles before the chart begins only prepare the averages
CANDLE_SIZES = {
    "1 minute": {"minutes": 1, "fetch_days": 7, "show_days": 1},
    "5 minutes": {"minutes": 5, "fetch_days": 12, "show_days": 3},
    "Daily": {"minutes": DAY_MINUTES, "fetch_days": 600, "show_days": 120},
}

LIVE_REFRESH_SECONDS, QUIET_REFRESH_SECONDS = 3, 15
LIVE_IF_SEEN_WITHIN = timedelta(seconds=15)
ALL_MATCHES_SHOWN = 100

UP, DOWN = "#1baf7a", "#e34948"
SHORT_COLOR, LONG_COLOR, BAND_COLOR = "#eb6834", "#2a78d6", "#898781"

INDICATORS = ["Volume", "SMA", "Bollinger Bands", "RSI", "MACD"]

# Heights in pixels. These indicators have their own panel below the price
PRICE_HEIGHT, PANEL_GAP = 360, 26
PANEL_HEIGHTS = {"Volume": 60, "RSI": 70, "MACD": 80}
PANEL_TITLES = {
    "Volume": "Volume",
    "RSI": f"RSI {RSI_CANDLES}",
    "MACD": f"MACD {MACD_FAST}, {MACD_SLOW}, {MACD_SIGNAL} (blue) and signal (orange)",
}

MARK_STYLES = {
    "Scan A": {"color": "#2a78d6", "symbol": "triangle-up"},
    "Scan B": {"color": "#eda100", "symbol": "diamond"},
    "Scan A + Scan B": {"color": "#4a3aa7", "symbol": "star"},
    EXIT: {"color": "#0b0b0b", "symbol": "x"},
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


def candle_table(candles: list[Candle]) -> pd.DataFrame:
    """Return the candles as a table, with every indicator worked out."""
    names = ["start", "open", "high", "low", "close", "volume"]
    return add_indicators(
        pd.DataFrame([[getattr(c, name) for name in names] for c in candles], columns=names)
    )


def hover_label(row: pd.Series, chosen: list[str]) -> str:
    """Return the text next to the cursor: prices, volume and the chosen indicators."""

    def number(name: str) -> str:
        return "-" if pd.isna(row[name]) else f"{row[name]:,.2f}"

    lines = [
        f"<b>{row['time']}</b>",
        f"Open {number('open')}   High {number('high')}",
        f"Low {number('low')}   Close {number('close')}",
        f"Volume {row['volume']:,.0f}",
    ]
    if "SMA" in chosen:
        lines.append(
            f"SMA {SHORT_AVERAGE}: {number('sma_short')}   {LONG_AVERAGE}: {number('sma_long')}"
        )
    if "Bollinger Bands" in chosen:
        lines.append(f"Bands {number('band_lower')} to {number('band_upper')}")
    if "RSI" in chosen:
        lines.append(f"RSI {number('rsi')}")
    if "MACD" in chosen:
        lines.append(f"MACD {number('macd')}   Signal {number('macd_signal')}")
    return "<br>".join(lines)


def draw_chart(
    table: pd.DataFrame, marks: pd.DataFrame, time_format: str, chosen: list[str], view: str
) -> go.Figure:
    """Draw the candles with their marks, and the chosen indicators."""
    times = table["start"].dt.strftime(time_format)
    figure = go.Figure()

    def add_line(column: str, name: str, color: str, axis: str = "y", **extra) -> None:
        figure.add_scatter(
            x=times,
            y=table[column],
            name=name,
            mode="lines",
            line={"color": color, "width": 1.5},
            yaxis=axis,
            hoverinfo="skip",  # The label of the candle already shows this value
            **extra,
        )

    if "Bollinger Bands" in chosen:
        add_line("band_upper", "Bollinger Bands", BAND_COLOR, legendgroup="bands")
        add_line(
            "band_lower",
            "Bollinger Bands",
            BAND_COLOR,
            legendgroup="bands",
            showlegend=False,
            fill="tonexty",
            fillcolor="rgba(137, 135, 129, 0.10)",
        )
    figure.add_candlestick(
        x=times,
        open=table["open"],
        high=table["high"],
        low=table["low"],
        close=table["close"],
        increasing={"line": {"color": UP, "width": 1.5}, "fillcolor": UP},
        decreasing={"line": {"color": DOWN, "width": 1.5}, "fillcolor": DOWN},
        name="",
        showlegend=False,
        hoverinfo="text",
        hovertext=[hover_label(row, chosen) for _, row in table.assign(time=times).iterrows()],
    )
    if "SMA" in chosen:
        add_line("sma_short", f"SMA {SHORT_AVERAGE}", SHORT_COLOR)
        add_line("sma_long", f"SMA {LONG_AVERAGE}", LONG_COLOR)

    for rule, style in MARK_STYLES.items():
        rows = marks[marks["rule"] == rule]
        if rows.empty:
            continue
        figure.add_scatter(
            x=rows["marked_at"].dt.strftime(time_format),
            y=rows["price"],
            mode="markers",
            name=rule,
            marker={**style, "size": 13, "line": {"color": "white", "width": 1.5}},
            customdata=rows["matched_at"].dt.strftime(time_format),
            hovertemplate=(
                f"{rule} satisfied<br>Matched candle: %{{customdata}}"
                "<br>Marked candle: %{x}, open %{y:.2f}<extra></extra>"
            ),
        )

    # Panels below the price. All of them share one time axis, so the cursor line crosses them all
    panels = [name for name in PANEL_HEIGHTS if name in chosen]
    axis_of = {name: f"y{number}" for number, name in enumerate(panels, start=2)}
    if "Volume" in chosen:
        rising = table["close"] >= table["open"]
        figure.add_bar(
            x=times,
            y=table["volume"],
            yaxis=axis_of["Volume"],
            marker={"color": rising.map({True: UP, False: DOWN}), "line": {"width": 0}},
            opacity=0.6,
            showlegend=False,
            hoverinfo="skip",
        )
    if "RSI" in chosen:
        add_line("rsi", "RSI", LONG_COLOR, axis_of["RSI"], showlegend=False)
        for level in (30, 70):
            figure.add_hline(
                y=level, yref=axis_of["RSI"], line={"color": BAND_COLOR, "width": 1, "dash": "dot"}
            )
    if "MACD" in chosen:
        histogram = table["macd_histogram"]
        figure.add_bar(
            x=times,
            y=histogram,
            yaxis=axis_of["MACD"],
            marker={"color": (histogram >= 0).map({True: UP, False: DOWN}), "line": {"width": 0}},
            opacity=0.5,
            showlegend=False,
            hoverinfo="skip",
        )
        add_line("macd", "MACD", LONG_COLOR, axis_of["MACD"], showlegend=False)
        add_line("macd_signal", "MACD signal", SHORT_COLOR, axis_of["MACD"], showlegend=False)

    # Stack the panels from the bottom to the top
    total = PRICE_HEIGHT + sum(PANEL_HEIGHTS[name] + PANEL_GAP for name in panels)
    bottom = 0.0
    cursor_line = {
        "showspikes": True,
        "spikemode": "across",
        "spikesnap": "cursor",
        "spikethickness": 1,
        "spikedash": "dot",
        "spikecolor": BAND_COLOR,
    }
    for name in reversed(panels):
        top = bottom + PANEL_HEIGHTS[name] / total
        axis = {"domain": [bottom, top], "side": "right", "nticks": 4, **cursor_line}
        if name == "RSI":
            axis |= {"range": [0, 100], "tickvals": [30, 70]}
        figure.update_layout({f"yaxis{axis_of[name][1:]}": axis})
        figure.add_annotation(
            text=PANEL_TITLES[name],
            x=0,
            xref="paper",
            y=top,
            yref="paper",
            xanchor="left",
            yanchor="bottom",
            showarrow=False,
            font={"size": 12},
        )
        bottom = top + PANEL_GAP / total
    figure.update_layout(
        yaxis={"domain": [bottom, 1], "side": "right", "tickformat": ".2f", **cursor_line},
        xaxis={
            # Text on the time axis leaves no empty gap for nights, weekends and holidays
            "type": "category",
            "categoryorder": "array",
            "categoryarray": times,
            "nticks": 10,
            "rangeslider": {"visible": False},
            "showgrid": False,
            "anchor": axis_of[panels[-1]] if panels else "y",
            **cursor_line,
        },
        height=total + 70,
        margin={"l": 10, "r": 10, "t": 30, "b": 40},
        legend={"orientation": "h", "y": 1, "yanchor": "bottom", "x": 0},
        # The label follows the cursor in every panel, and the time shows on the bottom axis
        hovermode="x",
        hoversubplots="axis",
        hoverdistance=50,
        spikedistance=-1,
        dragmode="pan",
        bargap=0.2,
        barmode="overlay",
        uirevision=view,  # Keeps the zoom when the live chart refreshes
    )
    return figure


# ---------- Levers ----------


def set_levers(settings: dict) -> None:
    """Put every slider on the value from the settings file."""
    for scan, levers in settings.items():
        for name, value in levers.items():
            st.session_state[f"{scan}.{name}"] = value


def show_levers(settings: dict) -> dict:
    """Show the sliders and return the values that the chart has to use."""
    if "scan_a.average_candles" not in st.session_state:
        set_levers(settings)

    st.header("Levers")
    st.caption("Move a slider to see how the marks change. The settings file stays the same.")
    st.subheader("Scan A: breakout")
    scan_a = {
        "average_candles": st.slider("Average: candles", 5, 200, key="scan_a.average_candles"),
        "breakout_candles": st.slider("Breakout: candles", 5, 100, key="scan_a.breakout_candles"),
    }
    st.subheader("Scan B: high volume")
    scan_b = {
        "average_candles": st.slider("Averages: candles", 5, 200, key="scan_b.average_candles"),
        "volume_times": st.slider("Volume: times", 1.0, 5.0, step=0.1, key="scan_b.volume_times"),
    }
    st.subheader("Exit")
    exit_rule = {
        "average_candles": st.slider("Average: candles", 5, 200, key="exit_rule.average_candles")
    }
    st.button("Reset levers", on_click=set_levers, args=(settings,), width="stretch")
    return {"scan_a": scan_a, "scan_b": scan_b, "exit_rule": exit_rule}


def show_rules(settings: dict) -> None:
    """Explain every rule in one line, with the values in use now."""
    a, b = settings["scan_a"], settings["scan_b"]
    st.markdown(
        f"**Scan A, breakout:** close above the {a['average_candles']}-candle average, and at or "
        f"above the highest high of the previous {a['breakout_candles']} candles.  \n"
        f"**Scan B, high volume:** close above the {b['average_candles']}-candle average, with "
        f"volume at least {b['volume_times']:.1f} times its {b['average_candles']}-candle average.  \n"
        f"**Exit:** after an entry, the first close below the "
        f"{settings['exit_rule']['average_candles']}-candle average."
    )


# ---------- Page ----------


def merge_live(
    stored: list[Candle], live: list[Candle], runs: list[tuple[datetime, datetime]]
) -> list[Candle]:
    """Join Kite's stored candles with the live ones. Live wins while a live run was scanning."""
    merged = {c.start: c for c in stored}
    for candle in live:
        covered = any(scan_from <= candle.start for scan_from, _ in runs)
        if covered or candle.minutes == DAY_MINUTES or candle.start not in merged:
            merged[candle.start] = candle
    return [merged[start] for start in sorted(merged)]


def merge_marks(
    worked_out: list[Mark], live: list[Mark], runs: list[tuple[datetime, datetime]]
) -> list[Mark]:
    """Use the saved live marks for the time of a live run, so that a mark never changes."""
    before = [
        mark
        for mark in worked_out
        if not any(scan_from <= mark.marked_at <= last_seen for scan_from, last_seen in runs)
    ]
    return [*before, *live]


def pick_share() -> None:
    """Open the share of the row that was clicked in the list of all shares."""
    rows = st.session_state["all_matches"]["selection"]["rows"]
    if rows and rows[0] < len(st.session_state["listed"]):
        st.session_state["next_share"] = st.session_state["listed"][rows[0]]


def show_all_matches(store: LiveStore, minutes: int, symbols: list[str]) -> None:
    """List the newest live marks of all shares. A click opens that share's chart."""
    st.subheader("Live matches of all shares, newest first")
    newest = [(s, m) for s, m in store.newest_marks(minutes, ALL_MATCHES_SHOWN) if s in symbols]
    if not newest:
        st.write("No live matches yet for this candle size.")
        return
    st.caption("Click the box at the left of a row to open that share.")
    st.session_state["listed"] = [symbol for symbol, _ in newest]
    st.dataframe(
        pd.DataFrame(
            {
                "Share": [symbol for symbol, _ in newest],
                "Rule": [mark.rule for _, mark in newest],
                "Matched candle": [f"{mark.matched_at:%d %b %H:%M}" for _, mark in newest],
                "Marked candle": [f"{mark.marked_at:%d %b %H:%M}" for _, mark in newest],
                "Open price": [f"{mark.price:.2f}" for _, mark in newest],
            }
        ),
        key="all_matches",
        on_select=pick_share,
        selection_mode="single-row",
        hide_index=True,
        width="stretch",
    )


def is_live(store: LiveStore | None, now: datetime) -> bool:
    runs = store.runs() if store else []
    return bool(runs) and now - runs[-1][1] < LIVE_IF_SEEN_WITHIN


def show_share(
    symbol: str,
    token: int,
    size_name: str,
    chosen: list[str],
    symbols: list[str],
    settings: dict,
    was_live: bool,
) -> None:
    """Draw everything below the dropdowns. Only this part of the page refreshes by itself."""
    if "next_share" in st.session_state:
        st.rerun()  # A row was clicked, so the dropdown above has to change too

    now = datetime.now(IST)
    size = CANDLE_SIZES[size_name]
    try:
        candles = load_candles(token, size, now)
    except KiteLoginNeeded:
        st.error("Kite login is missing or expired. Run `kite auth login`, then press R here.")
        return

    store = LiveStore.for_reading(now.date())
    live_marks, runs = [], []
    if store:
        runs = store.runs()
        candles = merge_live(candles, store.candles(symbol, size["minutes"]), runs)
        live_marks = store.marks(symbol, size["minutes"])
    if not candles:
        st.warning("Kite returned no candles for this share.")
        return

    is_daily = size["minutes"] == DAY_MINUTES
    marks = scan_stored(candles, settings, now)
    levers_moved = settings != load_settings()
    # The live run scans 1-minute and 5-minute candles, with the values of the settings file
    if not is_daily and not levers_moved:
        marks = merge_marks(marks, live_marks, runs)
    first_day = sorted({c.start.date() for c in candles})[-size["show_days"] :][0]
    # Work out the indicators on all candles first, so they are ready where the chart begins
    table = candle_table(candles)
    shown = table[table["start"].dt.date >= first_day]
    joined = join_marks([m for m in marks if m.marked_at.date() >= first_day])

    time_format = "%d %b %Y" if is_daily else "%d %b %H:%M"
    last = candles[-1]
    state = "closed" if last.end <= now else "still running"
    live_now = is_live(store, now)
    if live_now != was_live:
        st.rerun()  # The live run started or stopped, so the refresh speed has to change
    status = ":green[**LIVE**]" if live_now else ":gray[Not live]"
    st.write(
        f"{status} **{symbol}**, last price {last.close:,.2f}. "
        f"Last candle: {last.start.strftime(time_format)}, {state}. "
        f"Entry marks: {(joined['rule'] != EXIT).sum()}, exit marks: {(joined['rule'] == EXIT).sum()}."
    )
    show_rules(settings)
    if levers_moved and store and not is_daily:
        st.info("Levers moved: only this chart uses them. The live run keeps the settings file.")
    st.plotly_chart(
        draw_chart(shown, joined, time_format, chosen, f"{symbol} {size_name}"),
        width="stretch",
        key="chart",
        config={"scrollZoom": True, "displaylogo": False},
    )

    if store:
        if not is_daily:
            show_all_matches(store, size["minutes"], symbols)
        store.close()

    st.subheader(f"Matches of {symbol}, newest first")
    if joined.empty:
        st.write("No matches in this period.")
        return
    rows = joined.sort_values("marked_at", ascending=False)
    st.dataframe(
        pd.DataFrame(
            {
                "Rule": rows["rule"],
                "Matched candle": rows["matched_at"].dt.strftime(time_format),
                "Marked candle": rows["marked_at"].dt.strftime(time_format),
                "Open price": rows["price"].map("{:.2f}".format),
            }
        ),
        hide_index=True,
        width="stretch",
    )


def main() -> None:
    st.set_page_config(page_title="Nifty scan chart", layout="wide")
    st.markdown(
        "<style>.block-container {padding-top: 2.5rem}</style>", unsafe_allow_html=True
    )  # Less empty space above the chart
    st.markdown("#### Nifty scan chart")
    st.caption("Dummy scan rules, for learning only. This page never places orders.")

    try:
        tokens = get_tokens()
    except KiteLoginNeeded:
        st.error("Kite login is missing or expired. Run `kite auth login`, then press R here.")
        st.stop()

    # Prefer the Nifty 500 list from the last daily run, otherwise offer every NSE share
    saved = load_saved_symbols() if SYMBOL_LIST_FILE.exists() else tokens
    symbols = sorted(symbol for symbol in saved if symbol in tokens)

    # A share clicked in the list of matches becomes the chosen one
    if "next_share" in st.session_state:
        st.session_state["share"] = st.session_state.pop("next_share")
    elif "share" not in st.session_state and "RELIANCE" in symbols:
        st.session_state["share"] = "RELIANCE"

    left, right, button = st.columns([3, 2, 1], vertical_alignment="bottom")
    symbol = left.selectbox("Share", symbols, key="share")
    size_name = right.selectbox("Candle size", list(CANDLE_SIZES), index=1)
    if button.button("Refresh", width="stretch"):
        get_candles.clear()
    with st.sidebar:
        st.header("Indicators")
        chosen = st.pills(
            "Indicators",
            INDICATORS,
            selection_mode="multi",
            default=INDICATORS,
            label_visibility="collapsed",
        )
        settings = show_levers(load_settings())

    now = datetime.now(IST)
    store = LiveStore.for_reading(now.date())
    live_now = is_live(store, now)
    if store:
        store.close()
    seconds = LIVE_REFRESH_SECONDS if live_now else QUIET_REFRESH_SECONDS
    refreshing = st.fragment(show_share, run_every=seconds)
    refreshing(symbol, tokens[symbol], size_name, chosen, symbols, settings, live_now)


if __name__ == "__main__":
    main()
