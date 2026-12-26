"""Pull tickers and data requests out of post text."""
from __future__ import annotations

import re

CASHTAG = re.compile(r"(?<![A-Za-z0-9])\$([A-Z]{1,5}(?:\.[A-Z])?)\b")
BARE = re.compile(r"\b[A-Z]{3,5}\b")

# Uppercase words that are also tickers; only counted when written as a cashtag.
STOP = {
    "ALL", "ARE", "NOW", "ANY", "CAN", "FOR", "HAS", "ONE", "OUT", "SEE", "TWO", "WELL", "BIG", "CEO", "CFO", "USA",
    "ETF", "IPO", "ATH", "DD", "YOLO", "EPS", "GDP", "CPI", "FED", "SEC", "IMO", "LOL", "NEW", "LOW", "KEY", "COST",
    "REAL", "TECH", "PLAY", "POST", "EVER", "FAST", "LOVE", "GOOD", "BEST", "NEXT", "OPEN", "LIFE", "EDIT", "HOLD",
    "PUMP", "CASH", "MAIN", "WISH", "RACE", "ELSE", "FREE", "TRUE", "PEAK", "PAYS", "AWAY", "SAVE", "DAY", "ON",
}

TOPICS = {
    "short interest": r"short interest|short float|days to cover|borrow (fee|rate)|\bshort squeeze\b|\bctb\b",
    "options flow": r"options? (flow|chain|volume|activity)|open interest|implied vol|\biv\b|gamma|put.?call",
    "insider trades": r"insider (buy|sell|trad|transact|activity)|form 4\b",
    "institutional holdings": r"institutional (own|hold|buy)|\b13f\b|hedge funds? (own|hold|buy)|who owns",
    "earnings": r"earnings|\beps\b|quarterly results|\bguidance\b|beat or miss",
    "revenue & margins": r"revenue|sales (growth|numbers|figures)|gross margin|operating margin|net income|profit margin",
    "valuation": r"\bp/?e\b|price to (earnings|sales|book)|valuation|\bev/ebitda\b|fair value|\bdcf\b|price target",
    "cash flow & debt": r"free cash flow|\bfcf\b|cash burn|runway|\bdebt\b|balance sheet|dilution|share count",
    "dividends & buybacks": r"dividend|payout ratio|buyback|repurchase",
    "price history": r"historical (price|data|chart)|price history|backtest|seasonality",
    "operating metrics": r"deliveries|subscribers|\bmau\b|\bdau\b|user growth|backlog|bookings|market share|units sold",
    "macro": r"\bcpi\b|inflation data|jobs report|rate cut|treasury yield|\bpmi\b",
}
_TOPIC_RE = {k: re.compile(v, re.I) for k, v in TOPICS.items()}

_DATA_WORD = r"(data|charts?|numbers|stats|statistics|figures|breakdown|dashboard|tracker|screener|source|spreadsheet|dataset)"
_REQUEST = re.compile(
    rf"\b(any ?(one|body)|some ?(one|body)|does any|where (can|do) (i|we|you)|is there|are there|how (can|do) (i|we))\b"
    rf".{{0,80}}\b{_DATA_WORD}\b"
    rf"|\b(looking for|need|want|wish (i|we) had|would love|can'?t find)\b.{{0,50}}\b{_DATA_WORD}\b"
    rf"|\b(best|good) (site|source|place|tool|website|app)s? (for|to)\b",
    re.I | re.S,
)


# Tickers that mention counters confuse with ordinary words ("AI", "API", "GLP-1"). Dropped from
# feeds that only give us counts, because there is no text to check them against.
WORDLIKE = STOP | {"AI", "AGI", "API", "YOU", "EU", "ET", "HP", "GLP", "IT", "DTE", "EOD", "RH", "UK", "US", "GO", "SO",
                   "BE", "ME", "UP", "OR", "AM", "PM", "TV", "EV", "PR", "IQ", "OP", "WSB", "MOON", "CAR", "RUN", "MAN"}


def tickers(text: str, universe: set[str] | None = None) -> set[str]:
    """Cashtags always count. Bare capitals count only if they are known tickers and not ordinary words."""
    out = {m.replace(".", "-") for m in CASHTAG.findall(text or "") if not m.endswith(".X")}
    if universe:
        out |= {w for w in BARE.findall(text or "") if w in universe and w not in STOP}
    return out


def topics(text: str) -> list[str]:
    return [k for k, rx in _TOPIC_RE.items() if rx.search(text or "")]


def classify_ask(text: str) -> list[str] | None:
    """Return the data topics a post asks for, or None if it is not asking for data.

    A post is an ask when it explicitly requests data, or is a question about a data topic.
    """
    if not text:
        return None
    found = topics(text)
    if _REQUEST.search(text):
        return found or ["general data"]
    if "?" in text and found:
        return found
    return None
