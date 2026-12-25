"""Prices from Yahoo Finance, through the unofficial yfinance package."""

from datetime import timedelta

import yfinance

from .data import DataError, DataSource


class YFinance(DataSource):
    """Free daily prices with no login. For research, not for live trading."""

    def _fetch(self, symbol, first, last):
        try:
            return yfinance.Ticker(symbol).history(
                start=first,
                end=last + timedelta(days=1),  # yfinance leaves out the end day
                interval="1d",
                auto_adjust=True,
            )
        except Exception as error:
            raise DataError(f"Yahoo request for {symbol!r} failed: {error}") from error
