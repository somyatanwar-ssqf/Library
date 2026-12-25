"""Prices from Interactive Brokers, through TWS or IB Gateway.

This uses ib_async, a maintained wrapper around IBKR's API. The connection is
read-only: nothing in this file can place an order.
"""

import asyncio
import math
from datetime import datetime

import pandas as pd
from ib_async import IB, StartupFetchNONE, Stock, util

from .data import NEW_YORK, DataError, DataSource

# IBKR's default ports: (paper, gateway) -> port
PORTS = {
    (True, False): 7497,
    (False, False): 7496,
    (True, True): 4002,
    (False, True): 4001,
}


class IBKR(DataSource):
    """Daily prices from a running, logged-in TWS or IB Gateway.

        with IBKR() as ibkr:
            prices = ibkr.history("AAPL", start="2024-01-01")

    paper:     True for the practice account, False for the real one. This only
               picks the port. The account is whichever one TWS is logged in to.
    gateway:   True if you run IB Gateway instead of Trader Workstation.
    port:      set this only if you changed the port in TWS or IB Gateway.
    client_id: every script connected to the same TWS needs its own number.
    """

    def __init__(
        self, paper=True, gateway=False, host="127.0.0.1", port=None, client_id=1
    ):
        self.host = host
        self.port = port or PORTS[bool(paper), bool(gateway)]
        self.client_id = client_id
        self._ib = IB()

    def connect(self):
        """Connect if not connected yet. `history` does this for you."""
        if self._ib.isConnected():
            return
        _allow_notebooks()
        try:
            self._ib.connect(
                self.host,
                self.port,
                clientId=self.client_id,
                timeout=10,
                readonly=True,
                fetchFields=StartupFetchNONE,
            )
        except (OSError, TimeoutError) as error:
            raise DataError(
                f"Could not connect to IBKR at {self.host}:{self.port}. Check that "
                "TWS or IB Gateway is open and logged in, that API connections are "
                "turned on in its settings, that the port matches, and that no "
                f"other script is using client_id={self.client_id}."
            ) from error

    def disconnect(self):
        self._ib.disconnect()

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *exc):
        self.disconnect()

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


def _allow_notebooks():
    """Jupyter already runs an event loop, which ib_async must be told about."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    util.startLoop()
