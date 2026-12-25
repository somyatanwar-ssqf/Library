"""The common order format, the safety limits and the order log.

Nothing here knows about a particular broker. To add another one, subclass
Broker the way IBKRBroker does.
"""

import csv
import math
import operator
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .data import NEW_YORK

LOG_COLUMNS = [
    "time", "trader", "account", "action", "order_id",
    "side", "symbol", "quantity", "limit",
]  # fmt: skip
DEFAULT_LOG = Path.home() / ".ssqf" / "orders.csv"


class OrderError(Exception):
    """An order was stopped before it was sent, or the broker can't be reached."""


@dataclass
class Order:
    """One order, as last reported by the broker.

    It does not change by itself. `refresh`, `wait` and `cancel` update it.

    status is one of:
        sending     sent, but the broker has not confirmed it
        open        accepted, and waiting to fill
        cancelling  a cancel was asked for but is not confirmed, so it can still fill
        filled      completely filled
        cancelled   ended early. `filled` says how much was traded before that
        rejected    refused by the broker. `message` says why
        unknown     the connection was lost, so check TWS
    """

    id: str
    symbol: str
    side: str
    quantity: float
    limit: float | None
    status: str = "sending"
    filled: float = 0
    average_price: float | None = None
    commission: float = 0
    trader: str = ""
    message: str = ""
    _raw: Any = field(default=None, repr=False, compare=False)

    @property
    def done(self):
        """True once nothing more can happen to the order."""
        return self.status in ("filled", "cancelled", "rejected")


@dataclass(frozen=True)
class OrderLimits:
    """Checks made before an order is sent. Set one to None to turn it off.

    max_value:          the most one order may be worth, in dollars
    max_orders_per_day: counted from the order log on this computer
    """

    max_value: float | None = 10_000
    max_orders_per_day: int | None = 20


class OrderLog:
    """A CSV file with a line for every order and cancel request sent."""

    def __init__(self, path=DEFAULT_LOG):
        self.path = Path(path)

    def write(self, action, account, order):
        now = datetime.now(NEW_YORK).isoformat(timespec="seconds")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            if file.tell() == 0:
                writer.writerow(LOG_COLUMNS)
            limit = "" if order.limit is None else order.limit
            writer.writerow([
                now, order.trader, account, action, order.id,
                order.side, order.symbol, order.quantity, limit,
            ])  # fmt: skip

    def placed_today(self, account):
        """How many orders this computer sent for `account` today."""
        if not self.path.exists():
            return 0
        today = datetime.now(NEW_YORK).date().isoformat()
        # utf-8-sig, because Excel adds a marker when it saves the file.
        with open(self.path, newline="", encoding="utf-8-sig") as file:
            return sum(
                row["action"] == "place"
                and row["account"] == account
                and row["time"].startswith(today)
                for row in csv.DictReader(file)
            )


class Broker(ABC):
    """Somewhere to send orders for US stocks and ETFs."""

    def buy(self, symbol, quantity, limit=None) -> Order:
        """Buy whole shares. Without `limit`, it is a market order."""
        return self._order("BUY", symbol, quantity, limit)

    def sell(self, symbol, quantity, limit=None) -> Order:
        """Sell whole shares. Without `limit`, it is a market order."""
        return self._order("SELL", symbol, quantity, limit)

    def _order(self, side, symbol, quantity, limit):
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol must be text, such as 'AAPL'")
        try:
            shares = operator.index(quantity)
        except TypeError:
            raise ValueError(
                f"quantity must be a whole number of shares, not {quantity!r}"
            ) from None
        if isinstance(quantity, bool) or shares < 1:
            raise ValueError(f"quantity must be 1 or more, not {quantity!r}")
        if limit is not None:
            limit = float(limit)
            if not math.isfinite(limit) or limit <= 0:
                raise ValueError(f"limit must be a price above zero, not {limit}")
        return self._place(side, symbol.strip().upper(), shares, limit)

    @abstractmethod
    def _place(self, side, symbol, quantity, limit) -> Order:
        """Check the limits, log the order, send it, and return it."""

    @abstractmethod
    def refresh(self, order) -> Order:
        """Update `order` with the latest news from the broker."""

    @abstractmethod
    def wait(self, order, timeout=60) -> Order:
        """Wait until `order` is done, or `timeout` seconds have passed."""

    @abstractmethod
    def cancel(self, order) -> Order:
        """Ask the broker to cancel `order`."""

    @abstractmethod
    def open_orders(self) -> list[Order]:
        """Every order in the account that is still waiting."""

    @abstractmethod
    def fills(self):
        """Today's trades in the account, as a pandas table."""
