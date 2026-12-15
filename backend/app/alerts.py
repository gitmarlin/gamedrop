"""When a watched price is far enough below its recent average to mention.

Thresholds: environment variables, then the `alerts` block of the watchlist
file, then the defaults. With fewer than `min_samples` prices inside the
window the average is not used. The baseline is then the snapshot's compare-at
price when it has one, else the earliest recorded price. If neither exists the
alert stays quiet — a single reading is not news.
"""

import os
from datetime import datetime, timedelta

import yaml

from .config_files import resolve_config

DEFAULT_DROP_PERCENT = 15.0
DEFAULT_WINDOW_DAYS = 30
DEFAULT_MIN_SAMPLES = 3
DEFAULT_COOLDOWN_DAYS = 7

_ENV = {
    "drop_percent": "DROP_PERCENT",
    "window_days": "DROP_WINDOW_DAYS",
    "min_samples": "DROP_MIN_SAMPLES",
    "cooldown_days": "ALERT_COOLDOWN_DAYS",
}


def alert_settings() -> dict:
    """The four knobs, with environment values winning over the file."""
    file_cfg: dict = {}
    path = resolve_config("WATCHLIST_PATH", "watchlist.yaml")
    if path is not None:
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            if isinstance(loaded, dict) and isinstance(loaded.get("alerts"), dict):
                file_cfg = loaded["alerts"]
        except Exception:
            file_cfg = {}

    def number(key: str, default: float, whole: bool) -> float:
        raw = os.environ.get(_ENV[key])
        if raw is None or not str(raw).strip():
            raw = file_cfg.get(key, default)
        value = float(raw)
        return int(value) if whole else value

    return {
        "drop_percent": number("drop_percent", DEFAULT_DROP_PERCENT, False),
        "window_days": int(number("window_days", DEFAULT_WINDOW_DAYS, True)),
        "min_samples": int(number("min_samples", DEFAULT_MIN_SAMPLES, True)),
        "cooldown_days": int(number("cooldown_days", DEFAULT_COOLDOWN_DAYS, True)),
    }


def baseline_price(
    samples: list[tuple[datetime, float]],
    *,
    at: datetime,
    window_days: int,
    min_samples: int,
    compare_at: float | None,
) -> float | None:
    """The price a drop is measured against, or None when there is no baseline."""
    cutoff = at - timedelta(days=window_days)
    windowed = [price for recorded, price in samples if recorded >= cutoff]
    if len(windowed) >= min_samples:
        return sum(windowed) / len(windowed)
    if compare_at is not None and compare_at > 0:
        return float(compare_at)
    if samples:
        return min(samples, key=lambda row: row[0])[1]
    return None


def is_significant_drop(price: float, baseline: float, percent: float) -> bool:
    """True when `price` is at least `percent` below `baseline`."""
    if baseline <= 0 or percent <= 0:
        return False
    # A tenth of a cent absorbs binary noise on an exact percentage.
    return price <= baseline * (1 - percent / 100) + 0.001


def cooldown_elapsed(updated_at: datetime | None, *, now: datetime, days: int) -> bool:
    """True once a same-price alert is old enough to send again."""
    if updated_at is None:
        return False
    return now - updated_at >= timedelta(days=days)
