"""Predicted candle: guess the next trading day's daily candle, and measure how good the guess is.

For learning only. It is not a trading signal.

The days are split in three:
    learning days, until 2022   the model learns from these
    tuning days, 2023 and 2024  we change the levers in predict_settings.yml and look at these
    test days, from 2025        looked at only once, at the very end, with --final

Usage:
    python predict.py --download 100   # get 10 years of daily candles of 100 shares, once a day
    python predict.py                  # train the model and compare it with the simple guess
    python predict.py --final          # the final test, only when the tuning is finished
"""

import argparse
import random
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import yaml

from fetch_data import (
    DATA_DIR,
    IST,
    fetch_symbol,
    last_complete_day,
    load_kite_tokens,
    load_symbols,
)
from indicators import add_indicators

# One file for all shares. The data folder is ignored by Git
DAYS_FILE = DATA_DIR / "predict" / "days.parquet"
SETTINGS_FILE = Path(__file__).with_name("predict_settings.yml")
PARTS = ["Open", "High", "Low", "Close"]
USUAL_DAYS = 60  # For the simple guess

# Every tuning run adds one line here, so no result gets lost
LOG_FILE = Path(__file__).with_name("docs") / "tuning_log.csv"

TUNING_STARTS, TEST_STARTS = "2023-01-01", "2025-01-01"


def download_days(count: int) -> None:
    """Save 10 years of daily candles of some shares in one file."""
    tokens = load_kite_tokens()
    symbols = [symbol for symbol in load_symbols() if symbol in tokens and symbol != "RELIANCE"]
    # A fixed random choice, so the shares stay the same every time
    chosen = ["RELIANCE", *random.Random(1).sample(sorted(symbols), count - 1)]

    end = last_complete_day(datetime.now(IST))
    tables = []
    for number, symbol in enumerate(chosen, start=1):
        df = fetch_symbol(symbol, "kite", tokens, end - timedelta(days=3650), end, "day")
        if df is not None:
            tables.append(df.assign(Symbol=symbol))
        if number % 10 == 0:
            print(f"Downloaded {number}/{count}")

    DAYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    pd.concat(tables).to_parquet(DAYS_FILE, index=False)
    print(f"Saved {DAYS_FILE}, {DAYS_FILE.stat().st_size / 1_000_000:.1f} MB")


def simple_guess(days: pd.DataFrame) -> pd.DataFrame:
    """Guess: tomorrow is like the usual day of the last 60 days, measured from today's close.

    The usual day is the middle one (median). For example, if a share usually opens 0.1% higher,
    the guess for the open is 0.1% above today's close.
    """
    before = days["Close"].shift()
    usual = days[PARTS].div(before, axis=0).rolling(USUAL_DAYS).median()
    # Today's guess is about tomorrow, so move it down by one row
    return usual.mul(days["Close"], axis=0).shift()


def make_clues(days: pd.DataFrame) -> pd.DataFrame:
    """Return what the model may look at, for one share. Every value is known at today's close.

    All clues are in percent or are ratios, so cheap and expensive shares look the same.
    """
    names = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
    table = add_indicators(days.rename(columns=names))
    close, before = table["close"], table["close"].shift()
    day_range = table["high"] - table["low"]

    clues = pd.DataFrame(index=days.index)
    for length in (1, 2, 5, 10, 20):
        clues[f"change_{length}"] = (close / close.shift(length) - 1) * 100
    clues["gap"] = (table["open"] / before - 1) * 100
    clues["day_range"] = day_range / close * 100
    clues["usual_range"] = (day_range / close).rolling(20).mean() * 100
    clues["close_in_range"] = (close - table["low"]) / day_range.where(day_range > 0)
    clues["from_sma_20"] = (close / table["sma_short"] - 1) * 100
    clues["from_sma_50"] = (close / table["sma_long"] - 1) * 100
    clues["rsi"] = table["rsi"]
    clues["macd"] = table["macd_histogram"] / close * 100
    clues["volume_ratio"] = table["volume"] / table["volume"].rolling(20).mean()
    clues["weekday"] = days["Date"].dt.day_of_week
    return clues


def make_answers(days: pd.DataFrame) -> pd.DataFrame:
    """Return tomorrow's candle for one share, in percent from today's close."""
    tomorrow = days[PARTS].shift(-1)
    return tomorrow.div(days["Close"], axis=0).sub(1) * 100


def build_table(days: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Return clues, answers and the simple guess for all shares, one row per share and day."""
    clues, answers, guesses = [], [], []
    for _, share in days.groupby("Symbol"):
        clues.append(make_clues(share))
        answers.append(make_answers(share))
        # Move the guess back to today's row, and write it in percent like the answers
        guess = simple_guess(share).shift(-1)
        guesses.append(guess.div(share["Close"], axis=0).sub(1) * 100)
    clues, answers, guesses = pd.concat(clues), pd.concat(answers), pd.concat(guesses)

    # What the whole market did today helps every share
    clues["market_1"] = clues["change_1"].groupby(days["Date"]).transform("mean")
    clues["market_5"] = clues["change_5"].groupby(days["Date"]).transform("mean")
    complete = clues.notna().all(axis=1) & answers.notna().all(axis=1) & guesses.notna().all(axis=1)
    return clues[complete], answers[complete], guesses[complete]


def train(clues: pd.DataFrame, answers: pd.DataFrame, settings: dict) -> dict:
    """Train one model for each part of the candle."""
    from sklearn.ensemble import HistGradientBoostingRegressor

    models = {}
    for part in PARTS:
        print(f"Learning: {part}")
        models[part] = HistGradientBoostingRegressor(
            loss="absolute_error",
            learning_rate=settings["learning_rate"],
            max_iter=settings["trees"],
            max_depth=settings["depth"],
            min_samples_leaf=settings["min_days"],
            early_stopping=False,
            random_state=1,
        ).fit(clues, answers[part])
    return models


def predict(models: dict, clues: pd.DataFrame) -> pd.DataFrame:
    """Return the predicted candle, in percent from today's close."""
    candle = pd.DataFrame({p: models[p].predict(clues) for p in PARTS}, index=clues.index)
    # The high can never be below the open or close, and the low can never be above them
    candle["High"] = candle.max(axis=1)
    candle["Low"] = candle.min(axis=1)
    return candle


def compare(guess: pd.DataFrame, model: pd.DataFrame, answers: pd.DataFrame) -> pd.DataFrame:
    """Return the average error of the simple guess and of the model."""
    table = pd.DataFrame(
        {
            "Simple guess %": (guess - answers).abs().mean(),
            "Model %": (model - answers).abs().mean(),
        }
    )
    table["Better by %"] = (1 - table["Model %"] / table["Simple guess %"]) * 100
    return table.round({"Simple guess %": 3, "Model %": 3, "Better by %": 1})


def add_to_log(settings: dict, scores: dict[str, pd.DataFrame], file: Path = LOG_FILE) -> None:
    """Save the settings and scores of this run, and show the last runs together."""
    tuning, learning = scores["tuning days"]["Better by %"], scores["learning days"]["Better by %"]
    row = {
        **settings,
        **{part.lower(): tuning[part] for part in PARTS},
        "score": round(tuning.mean(), 2),
        "learning_score": round(learning.mean(), 2),
    }
    log = pd.DataFrame([row])
    if file.exists():
        log = pd.concat([pd.read_csv(file), log], ignore_index=True)
        # The same settings always give the same result, so keep them only once
        log = log.drop_duplicates(subset=list(settings), keep="last")
    file.parent.mkdir(exist_ok=True)
    log.to_csv(file, index=False)

    log["gap"] = (log["learning_score"] - log["score"]).round(2)
    log["best"] = log["score"].eq(log["score"].max()).map({True: "<- best", False: ""})
    print("\nYour runs so far, the newest one last:")
    print(log.tail(10).to_string(index=False))
    print("\nscore: average of open, high, low and close on the tuning days. Higher is better.")
    print("gap:   learning_score minus score. Smaller means the model memorises less.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--download", type=int, metavar="SHARES", help="get new candles first")
    parser.add_argument("--final", action="store_true", help="the final test, only once")
    args = parser.parse_args()

    if args.download:
        download_days(args.download)
    if not DAYS_FILE.exists():
        raise SystemExit("No candles yet. Run: python predict.py --download 100")

    settings = yaml.safe_load(SETTINGS_FILE.read_text(encoding="utf-8"))
    days = pd.read_parquet(DAYS_FILE).sort_values(["Symbol", "Date"]).reset_index(drop=True)
    clues, answers, guess = build_table(days)
    date = days.loc[clues.index, "Date"]

    # For the final test, the model may also learn from the tuning days
    learn_until = TEST_STARTS if args.final else TUNING_STARTS
    learning = (date >= f"{settings['learn_from']}-01-01") & (date < learn_until)
    checking = date >= TEST_STARTS if args.final else (date >= TUNING_STARTS) & (date < TEST_STARTS)
    # The answer of the last learning day lies in the next period, so leave that day out
    learning &= date < date[learning].max()

    print(f"\nLearning from {learning.sum():,} days, checking on {checking.sum():,} days")
    models = train(clues[learning], answers[learning], settings)

    name = "TEST" if args.final else "tuning"
    scores = {}
    for title, chosen in ((f"{name} days", checking), ("learning days", learning)):
        model = predict(models, clues[chosen])
        print(f"\nAverage error on the {title}:")
        scores[title] = compare(guess[chosen], model, answers[chosen])
        print(scores[title].to_string())
        if chosen is checking:
            real_up = answers.loc[chosen, "Close"] > 0
            right = ((model["Close"] > 0) == real_up).mean() * 100
            always = max(real_up.mean(), 1 - real_up.mean()) * 100
            print(f"Up or down was right: {right:.1f}%. Always saying the same: {always:.1f}%")
    if not args.final:
        add_to_log(settings, scores)


if __name__ == "__main__":
    main()
