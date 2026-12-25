"""Orders through Interactive Brokers, using TWS or IB Gateway.

This is the only file in the library that can send an order.
"""

import getpass
import math
import time
import warnings
from decimal import Decimal

import pandas as pd
from ib_async import LimitOrder, MarketOrder, Stock

from .data import NEW_YORK
from .ibkr_connection import IBKRConnection
from .orders import DEFAULT_LOG, Broker, Order, OrderError, OrderLimits, OrderLog

# IBKR's words for an order's state, in ours. ValidationError is a warning
# about an order that is still live.
STATUS = {
    "PendingSubmit": "sending",
    "ApiPending": "sending",
    "PreSubmitted": "open",
    "Submitted": "open",
    "ApiUpdate": "open",
    "ValidationError": "open",
    "PendingCancel": "cancelling",
    "Filled": "filled",
    "Cancelled": "cancelled",
    "ApiCancelled": "cancelled",
    "Inactive": "rejected",
}
CANCEL_CONFIRMED = 202  # the code IBKR sends when a cancel went through
DELAYED = 4  # use delayed prices where the account has no live ones

FILL_COLUMNS = [
    "time", "trader", "symbol", "side", "quantity", "price", "commission", "order_id",
]  # fmt: skip


class IBKRBroker(IBKRConnection, Broker):
    """Places orders through a running, logged-in TWS or IB Gateway.

        with IBKRBroker(trader="Somya") as broker:
            order = broker.buy("AAPL", 10, limit=200)
            print(order.status)

    paper:     True for the practice account. Real orders need paper=False.
               Either way, it refuses to continue if TWS is logged in to the
               other kind of account.
    trader:    who is placing the orders. Saved in the log and at IBKR. The
               name of the computer's user if you leave it out.
    limits:    see OrderLimits
    log:       where to keep the order log
    account:   needed only if the login has more than one account
    client_id: use the same number later to cancel an order you placed. Every
               script connected to the same TWS needs its own.

    gateway, host and port work as in IBKR.
    """

    _readonly = False
    _error = OrderError

    def __init__(
        self,
        paper=True,
        trader=None,
        limits=None,
        log=DEFAULT_LOG,
        account=None,
        gateway=False,
        host="127.0.0.1",
        port=None,
        client_id=101,
    ):
        if not isinstance(paper, bool):
            raise ValueError("paper must be True or False")
        super().__init__(paper, gateway, host, port, client_id)
        self.paper = paper
        self.trader = trader or getpass.getuser()
        self.limits = limits or OrderLimits()
        self.log = OrderLog(log)
        self.account = account
        self._ib.RequestTimeout = 15  # seconds to wait for any one answer

    def connect(self):
        """Connect if not connected yet, and check which account it is."""
        if self._ib.isConnected():
            return
        super().connect()
        try:
            self.account = self._check_account()
        except OrderError:
            self.disconnect()
            raise

    def _check_account(self):
        accounts = self._ib.managedAccounts()
        # Practice account numbers start with D, such as DU1234567.
        practice = [name.startswith("D") for name in accounts]
        if self.paper and not (practice and all(practice)):
            raise OrderError(
                "This is set to paper trading, but TWS is not logged in to a "
                "practice account. Log in to TWS with paper trading selected. "
                "Nothing was sent."
            )
        if not self.paper and any(practice):
            raise OrderError(
                "paper=False means real money, but TWS is logged in to a practice "
                "account. Nothing was sent."
            )
        if self.account in accounts:
            return self.account
        if self.account is None and len(accounts) == 1:
            return accounts[0]
        raise OrderError(
            f"Set account= to one of the accounts in this login: {', '.join(accounts)}"
        )

    def _place(self, side, symbol, quantity, limit):
        self.connect()
        contract = Stock(symbol, "SMART", "USD")
        if self._ask(self._ib.qualifyContracts, contract) != [contract]:
            raise OrderError(f"IBKR found no single US stock or ETF called {symbol!r}.")
        self._check_limits(contract, side, quantity, limit)

        details = {
            "orderId": self._ib.client.getReqId(),
            "account": self.account,
            "orderRef": self.trader,  # shows who placed it, in TWS as well
            "tif": "DAY",  # cancelled at the close if it has not filled
        }
        if limit is None:
            request = MarketOrder(side, quantity, **details)
        else:
            request = LimitOrder(side, quantity, Decimal(str(limit)), **details)

        order = Order(
            id=f"{self.client_id}-{request.orderId}",
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit=limit,
            trader=self.trader,
        )
        # Log first, so that no order can go out without a record.
        try:
            self.log.write("place", self.account, order)
        except OSError as error:
            raise OrderError(
                f"The order was not sent, because the log {self.log.path} could "
                "not be written. Close it if it is open in Excel."
            ) from error
        try:
            order._raw = self._ib.placeOrder(contract, request)
        except ConnectionError as error:
            raise OrderError(
                "The connection to IBKR was lost while sending the order. Check "
                "in TWS whether it arrived before you try again."
            ) from error
        return self._wait_while(order, ["sending"], 5)

    def _check_limits(self, contract, side, quantity, limit):
        most = self.limits.max_orders_per_day
        if most is not None and self.log.placed_today(self.account) >= most:
            raise OrderError(
                f"This computer already sent {most} orders today, which is the "
                "limit. Nothing was sent."
            )
        if self.limits.max_value is None:
            return
        # A buy never costs more than its limit. Anything else trades at the
        # market price, or better, so that price is needed to value it.
        price = limit
        if side == "SELL" or limit is None:
            price = max(self._market_price(contract), limit or 0)
        value = quantity * price
        if value > self.limits.max_value:
            raise OrderError(
                f"{side} {quantity} {contract.symbol} is worth about ${value:,.0f}, "
                f"over the limit of ${self.limits.max_value:,.0f} for one order. "
                "Nothing was sent."
            )

    def _market_price(self, contract):
        self._ib.reqMarketDataType(DELAYED)
        [ticker] = self._ask(self._ib.reqTickers, contract)
        for price in (ticker.marketPrice(), ticker.close):
            if price is not None and math.isfinite(price) and price > 0:
                return float(price)
        raise OrderError(
            f"IBKR sent no price for {contract.symbol}, so the order's value could "
            "not be checked. Nothing was sent. A buy with a limit price needs no "
            "such check, and OrderLimits(max_value=None) turns it off."
        )

    def refresh(self, order):
        self._ib.sleep(0.1)  # let waiting messages from IBKR arrive
        return _update(order)

    def wait(self, order, timeout=60):
        return self._wait_while(order, ["sending", "open", "cancelling"], timeout)

    def _wait_while(self, order, statuses, timeout):
        deadline = time.monotonic() + timeout
        while self.refresh(order).status in statuses and time.monotonic() < deadline:
            pass
        return order

    def cancel(self, order):
        """Ask IBKR to cancel `order`, and wait a few seconds for the answer.

        Check `order.status` afterwards, because it may have filled first.
        """
        if self.refresh(order).done:
            return order
        if order.status == "unknown" or not self._ib.isConnected():
            raise OrderError(
                "The connection was lost since this order was placed. Find it "
                "again with open_orders() and cancel that one, or cancel it in TWS."
            )
        request = order._raw.order
        if request.clientId != self.client_id or request.orderId <= 0:
            raise OrderError(
                f"Order {order.id} was placed from another connection, and IBKR "
                "only lets that one cancel it. Use the same client_id, or cancel "
                "it in TWS."
            )
        try:
            self.log.write("cancel", self.account, order)
        except OSError as error:
            # Cancelling lowers risk, so a log problem must not stop it.
            warnings.warn(f"This cancel is not in the log: {error}", stacklevel=2)
        self._ib.cancelOrder(request)
        return self._wait_while(order, ["sending", "open", "cancelling"], 5)

    def open_orders(self):
        """Every order in the account that is still waiting, whoever placed it."""
        self.connect()
        trades = self._ask(self._ib.reqAllOpenOrders)
        orders = [_from_trade(t) for t in trades if t.order.account == self.account]
        return [order for order in orders if not order.done]

    def fills(self):
        """Today's trades in the account, whoever placed them.

        A commission is empty until IBKR reports it, usually within a second.
        """
        self.connect()
        fills = self._ask(self._ib.reqExecutions)
        self._ib.sleep(0.5)  # commissions arrive just after the trades
        rows = [
            (
                fill.execution.time.astimezone(NEW_YORK),
                fill.execution.orderRef,
                fill.contract.symbol,
                "BUY" if fill.execution.side == "BOT" else "SELL",
                float(fill.execution.shares),
                float(fill.execution.price),
                _number(fill.commissionReport.commissionAndFees, float("nan")),
                _order_id(fill.execution),
            )
            for fill in fills
            if fill.execution.acctNumber == self.account
        ]
        table = pd.DataFrame(rows, columns=FILL_COLUMNS)
        return table.sort_values("time", ignore_index=True)

    def _ask(self, request, *args):
        try:
            return request(*args)
        except (TimeoutError, ConnectionError) as error:
            raise OrderError("IBKR did not answer. No order was sent.") from error


def _number(value, missing):
    return missing if value is None else float(value)


def _order_id(item):
    """Orders typed into TWS by hand have no order number, only a permanent one."""
    if item.orderId <= 0:
        return str(item.permId)
    return f"{item.clientId}-{item.orderId}"


def _from_trade(trade):
    request = trade.order
    order = Order(
        id=_order_id(request),
        symbol=trade.contract.symbol,
        side=request.action,
        quantity=float(request.totalQuantity),
        limit=float(request.lmtPrice) if request.orderType == "LMT" else None,
        trader=request.orderRef,
        _raw=trade,
    )
    return _update(order)


def _update(order):
    """Copy the latest state from ib_async's own record of the order."""
    trade = order._raw
    state = trade.orderStatus
    order.status = STATUS.get(state.status, "unknown")
    order.filled = _number(state.filled, 0)
    order.average_price = _number(state.avgFillPrice, 0) or None
    order.commission = sum(
        _number(fill.commissionReport.commissionAndFees, 0) for fill in trade.fills
    )
    if state.status == "ValidationError" and not (trade.serverOrder or state.permId):
        order.status = "sending"  # a warning before IBKR accepted the order
    problems = [entry for entry in trade.log if entry.errorCode]
    if problems:
        order.message = problems[-1].message
    # ib_async calls a refused order cancelled, so look for the reason.
    refused = any(
        entry.status == "Cancelled" and entry.errorCode != CANCEL_CONFIRMED
        for entry in problems
    )
    if order.status == "cancelled" and refused and not order.filled:
        order.status = "rejected"
    return order
