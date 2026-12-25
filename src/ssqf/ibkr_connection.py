"""Connecting to TWS or IB Gateway. Shared by IBKR prices and IBKR orders."""

import asyncio

from ib_async import IB, StartupFetchNONE, util

from .data import DataError

# IBKR's default ports: (paper, gateway) -> port
PORTS = {
    (True, False): 7497,
    (False, False): 7496,
    (True, True): 4002,
    (False, True): 4001,
}


class IBKRConnection:
    """Opens and closes one connection. Read-only unless a subclass changes it."""

    _readonly = True
    _error = DataError

    def __init__(
        self, paper=True, gateway=False, host="127.0.0.1", port=None, client_id=1
    ):
        self.host = host
        self.port = port or PORTS[bool(paper), bool(gateway)]
        self.client_id = client_id
        self._ib = IB()

    def connect(self):
        """Connect if not connected yet. The other methods do this for you."""
        if self._ib.isConnected():
            return
        _allow_notebooks()
        try:
            self._ib.connect(
                self.host,
                self.port,
                clientId=self.client_id,
                timeout=10,
                readonly=self._readonly,
                fetchFields=StartupFetchNONE,
            )
        except (OSError, TimeoutError) as error:
            raise self._error(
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


def _allow_notebooks():
    """Jupyter already runs an event loop, which ib_async must be told about."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    util.startLoop()
