"""The common price format, and the interface every data source follows.

To add another source, subclass DataSource and implement `_fetch`.
"""

import warnings
from abc import ABC, abstractmethod
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pandas as pd

COLUMNS = ["open", "high", "low", "close", "volume"]
PRICES = COLUMNS[:4]

NEW_YORK = ZoneInfo("America/New_York")
# The US market closes at 16:00. Wait a little for the closing price to settle.
DAY_IS_FINAL_AFTER = time(16, 15)


class DataError(Exception):
    """Prices could not be fetched, or are not usable."""


class DataSource(ABC):
    """Somewhere to get daily US stock and ETF prices from."""

    def history(self, symbol, start, end=None) -> pd.DataFrame:
        """Daily prices for `symbol`, from `start` to `end`, both included.

        Returns one row per trading day, oldest first, with the columns open,
        high, low, close and volume. Prices are adjusted for splits and
        dividends. Today's row is left out until the US market has closed.
        """
        now = datetime.now(NEW_YORK)
        first = pd.Timestamp(start).date()
        last = now.date() if end is None else pd.Timestamp(end).date()
        if first > last:
            raise ValueError(f"start ({first}) is after end ({last})")

        bars = clean(self._fetch(symbol, first, last), symbol)
        bars = bars.loc[pd.Timestamp(first) : pd.Timestamp(last)]
        if now.time() < DAY_IS_FINAL_AFTER:
            bars = bars[bars.index < pd.Timestamp(now.date())]
        if bars.empty:
            raise DataError(f"No prices for {symbol!r} from {first} to {last}.")
        return bars

    @abstractmethod
    def _fetch(self, symbol: str, first: date, last: date) -> pd.DataFrame:
        """Get adjusted daily bars indexed by date. Extra days are fine."""


def clean(bars: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Put bars in the common format, or raise DataError."""
    if bars.empty:
        raise DataError(f"No prices for {symbol!r}. Is the symbol right?")

    bars = bars.rename(columns=str.lower)[COLUMNS].astype(float)
    # A daily bar belongs to a date, so drop the time zone and time of day.
    index = pd.DatetimeIndex(bars.index)
    bars.index = index.tz_localize(None).normalize().rename("date")
    bars = bars.sort_index()

    missing = bars[PRICES].isna().any(axis=1)
    if missing.any():
        days = ", ".join(str(d.date()) for d in bars.index[missing][:5])
        warnings.warn(
            f"{symbol}: dropped {missing.sum()} day(s) with missing prices ({days})",
            stacklevel=3,
        )
        bars = bars[~missing]
    if bars.index.has_duplicates:
        raise DataError(f"{symbol}: the source returned the same day twice.")
    if (bars[PRICES] <= 0).any(axis=None):
        raise DataError(f"{symbol}: the source returned a price of zero or less.")
    return bars
