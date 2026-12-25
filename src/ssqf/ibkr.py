"""Prices from Interactive Brokers, through TWS or IB Gateway.

This uses ib_async, a maintained wrapper around IBKR's API. The connection is
read-only: nothing in this file can place an order.
"""

import math
from datetime import datetime

import pandas as pd
from ib_async import Stock

from .data import NEW_YORK, DataError, DataSource
from .ibkr_connection import IBKRConnection


class IBKR(IBKRConnection, DataSource):
    """Daily prices from a running, logged-in TWS or IB Gateway.

        with IBKR() as ibkr:
            prices = ibkr.history("AAPL", start="2024-01-01")

    paper:     True for the practice account, False for the real one. This only
               picks the port. The account is whichever one TWS is logged in to.
    gateway:   True if you run IB Gateway instead of Trader Workstation.
    port:      set this only if you changed the port in TWS or IB Gateway.
    client_id: every script connected to the same TWS needs its own number.
    """

    def _fetch(self, symbol, first, last):
        self.connect()
        contract = Stock(symbol, "SMART", "USD")
        if self._ib.qualifyContracts(contract) != [contract]:
            raise DataError(f"IBKR found no single US stock or ETF called {symbol!r}.")

        # Adjusted prices can only be requested up to now, so ask for
        # everything since `first`. The base class trims the end.
        bars = self._ib.reqHistoricalData(
            contract,
            endDateTime="",
            durationStr=_duration(first),
            barSizeSetting="1 day",
            whatToShow="ADJUSTED_LAST",
            useRTH=True,
        )
        if not bars:
            raise DataError(
                f"IBKR sent no prices for {symbol!r}. The account may not have "
                "market data access for it, or the request timed out. "
                "The log messages above may say why."
            )
        return pd.DataFrame(
            [(b.open, b.high, b.low, b.close, b.volume) for b in bars],
            columns=["open", "high", "low", "close", "volume"],
            index=pd.to_datetime([b.date for b in bars]),
        )


def _duration(first):
    """How far back to ask for. IBKR wants years for anything over 365 days."""
    days = (datetime.now(NEW_YORK).date() - first).days + 1
    return f"{days} D" if days <= 365 else f"{math.ceil(days / 365)} Y"
