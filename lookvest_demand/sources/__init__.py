"""Each source returns long-format rows: source, ticker, metric, value."""
import pandas as pd

SIGNAL_COLS = ["source", "ticker", "metric", "value"]
ASK_COLS = ["source", "ticker", "topic", "text", "url", "created_at"]


def signals(rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=SIGNAL_COLS)


def asks(rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=ASK_COLS)
