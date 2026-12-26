"""Settings. Everything can be overridden from the environment."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Config:
    data_dir: Path = Path(os.getenv("LOOKVEST_DATA_DIR", "data"))
    report_dir: Path = Path(os.getenv("LOOKVEST_REPORT_DIR", "reports"))
    # Sent with every request. Wikimedia asks for a contact address in here,
    # so set LOOKVEST_UA="your-tool/1.0 (you@example.com)" for scheduled runs.
    user_agent: str = os.getenv("LOOKVEST_UA", "demand-index/0.1 (research script; python-requests)")
    timeout: int = 20
    pause: float = 0.6  # seconds between calls to the same host

    # How many tickers get the slower per-ticker lookups.
    deep_n: int = 40  # Stocktwits streams + Wikipedia (Stocktwits allows ~200 calls/hour)
    trends_n: int = 20  # Google Trends (rate limited hard)
    report_top: int = 30

    subreddits: tuple[str, ...] = (
        "wallstreetbets", "stocks", "investing", "StockMarket", "options", "ValueInvesting", "SecurityAnalysis",
    )

    # Weight of each source in the composite score.
    weights: dict[str, float] = field(default_factory=lambda: {
        "stocktwits": 1.0,
        "reddit": 1.0,
        "wikipedia": 0.8,
        "google_trends": 0.8,
        "yahoo": 0.5,
        "x_own": 1.0,
    })
