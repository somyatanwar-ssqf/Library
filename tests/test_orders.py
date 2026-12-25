"""Order tests. FakeTWS answers in place of IBKR, so nothing leaves this computer.

Everything else, including ib_async's own order tracking, is the real code. It
proves our side only, not how IBKR behaves.
"""

import csv
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from ib_async import CommissionReport, Contract, Execution, Order, OrderState, util

import ssqf.ibkr_orders
from ssqf import IBKRBroker, OrderError, OrderLimits


class FakeTWS:
    """Takes the place of ib_async's network client."""

    def __init__(self, ib, reply="accept"):
        self.wrapper, self.reply = ib.wrapper, reply
        self.sent, self.cancelled = [], []
        self.next_id = 1
        self.online = True

    def isConnected(self):
        return self.online

    isReady = isConnected

    def startupError(self, code, text):
        pass

    def getReqId(self):
        self.next_id += 1
        return self.next_id

    def updateReqId(self, least):
        self.next_id = max(self.next_id, least)

    def placeOrder(self, number, contract, order):
        self.sent.append((contract, order))
        if self.reply != "silent":
            # Answer once placeOrder has returned, as a network would.
            util.getLoop().call_soon(getattr(self, self.reply), number, order)

    def cancelOrder(self, number, details=None):
        self.cancelled.append(number)
        self.wrapper.error(number, 202, "Order Canceled", "")

    def status(self, number, status, filled=0, left=10, price=0):
        self.wrapper.orderStatus(
            number, status, Decimal(filled), Decimal(left), Decimal(price),
            900 + number, 0, None, self.wrapper.clientId, "",
        )  # fmt: skip

    def accept(self, number, order):
        self.status(number, "Submitted")

    def reject(self, number, order):
        self.wrapper.error(number, 201, "Order rejected - reason: no funds", "")
        self.status(number, "Cancelled")

    def warn_then_reject(self, number, order):
        self.wrapper.error(number, 10349, "Order TIF was set to DAY", "")
        self.reject(number, order)

    def fill(self, number, order):
        self.status(number, "Submitted")
        execution = Execution(
            execId="e1", orderId=number, clientId=self.wrapper.clientId,
            shares=Decimal(10), price=Decimal("99.5"), permId=900 + number,
        )  # fmt: skip
        self.wrapper.execDetails(-1, Contract(), execution)
        self.wrapper.commissionReport(CommissionReport("e1", Decimal("1.05"), "USD"))
        self.status(number, "Filled", 10, 0, "99.5")


@pytest.fixture
def make(tmp_path, monkeypatch):
    def broker(reply="accept", accounts="DU1", price=100.0, **settings):
        settings = {"trader": "Ana", "log": tmp_path / "log" / "orders.csv"} | settings
        out = IBKRBroker(**settings)
        out._ib.wrapper.clientId = out.client_id
        out._ib.wrapper.managedAccounts(accounts)
        fake = out._ib.client = FakeTWS(out._ib, reply)
        fake.online = False

        def connect(*args, **kwargs):
            fake.online, fake.connection = True, kwargs

        monkeypatch.setattr(out._ib, "connect", connect)
        monkeypatch.setattr(out._ib, "disconnect", lambda: setattr(fake, "online", False))
        monkeypatch.setattr(out._ib, "qualifyContracts", lambda c: [c])
        ticker = type("T", (), {"marketPrice": lambda self: price, "close": None})()
        monkeypatch.setattr(out._ib, "reqTickers", lambda c: [ticker])
        monkeypatch.setattr(out._ib, "reqMarketDataType", lambda kind: None)
        return out, fake

    return broker


def log_rows(broker):
    with open(broker.log.path, newline="") as file:
        return list(csv.DictReader(file))


def test_limit_order_is_sent_as_asked_and_logged(make):
    broker, tws = make()
    order = broker.buy("aapl", 10, limit=200.1)
    [(contract, sent)] = tws.sent
    assert (contract.symbol, contract.exchange, contract.currency) == ("AAPL", "SMART", "USD")
    assert (sent.action, sent.orderType, sent.tif) == ("BUY", "LMT", "DAY")
    assert (sent.totalQuantity, sent.lmtPrice) == (10, Decimal("200.1"))
    assert (sent.account, sent.orderRef) == ("DU1", "Ana")
    assert order.status == "open" and not order.done
    [row] = log_rows(broker)
    assert (row["trader"], row["action"], row["side"]) == ("Ana", "place", "BUY")
    assert row["order_id"] == order.id


def test_market_order_fills(make):
    broker, tws = make("fill")
    order = broker.wait(broker.sell("AAPL", 10))
    assert tws.sent[0][1].orderType == "MKT"
    assert (order.status, order.filled, order.average_price) == ("filled", 10, 99.5)
    assert order.commission == 1.05
    assert broker.cancel(order).status == "filled" and tws.cancelled == []


@pytest.mark.parametrize("reply", ["reject", "warn_then_reject"])
def test_rejection_says_why(make, reply):
    order = make(reply)[0].buy("AAPL", 1, limit=5)
    assert order.status == "rejected" and "no funds" in order.message


def test_cancel(make):
    broker, tws = make()
    order = broker.cancel(broker.buy("AAPL", 10, limit=5))
    assert order.status == "cancelled" and len(tws.cancelled) == 1
    assert [row["action"] for row in log_rows(broker)] == ["place", "cancel"]


def test_wait_gives_up_and_partial_fills_show(make):
    broker, tws = make()
    order = broker.buy("AAPL", 10, limit=5)
    tws.status(tws.sent[0][1].orderId, "Submitted", 4, 6, 5)
    order = broker.wait(order, timeout=0.2)
    assert (order.status, order.filled) == ("open", 4)


def test_lost_connection_is_unknown_not_finished(make):
    broker, tws = make()
    order = broker.buy("AAPL", 10, limit=5)
    broker._ib.wrapper.connectionClosed()
    assert broker.wait(order).status == "unknown" and not order.done
    with pytest.raises(OrderError, match="open_orders"):
        broker.cancel(order)


@pytest.mark.parametrize(
    "paper, accounts",
    [(True, "U1"), (True, "DU1,U1"), (True, ""), (False, "DU1")],
)
def test_wrong_kind_of_account_is_refused(make, paper, accounts):
    broker, tws = make(paper=paper, accounts=accounts)
    with pytest.raises(OrderError, match="Nothing was sent"):
        broker.buy("AAPL", 1, limit=5)
    assert tws.sent == [] and not tws.online


def test_live_needs_paper_false(make):
    assert IBKRBroker().port == 7497
    with pytest.raises(ValueError):
        IBKRBroker(paper=None)
    broker, tws = make(paper=False, accounts="U1")
    broker.buy("AAPL", 1, limit=5)
    assert tws.sent[0][1].account == "U1" and broker.port == 7496


def test_several_accounts_need_a_choice(make):
    with pytest.raises(OrderError, match="DU1, DU2"):
        make(accounts="DU1,DU2")[0].connect()
    broker, _ = make(accounts="DU1,DU2", account="DU2")
    broker.connect()
    assert broker.account == "DU2"


def test_value_limit(make):
    broker, tws = make(limits=OrderLimits(max_value=1000))
    broker.buy("AAPL", 10, limit=100)
    for send in (
        lambda: broker.buy("AAPL", 11, limit=100),
        lambda: broker.buy("AAPL", 11),
        lambda: broker.sell("AAPL", 11, limit=1),  # would sell at about 100
        lambda: broker.sell("AAPL", 2, limit=600),
    ):
        with pytest.raises(OrderError, match="over the limit"):
            send()
    assert len(tws.sent) == 1


@pytest.mark.parametrize("price", [None, float("nan")])
def test_no_market_price(make, price):
    broker, tws = make(price=price)
    with pytest.raises(OrderError, match="no price"):
        broker.buy("AAPL", 1)
    broker.buy("AAPL", 1, limit=5)
    broker.limits = OrderLimits(max_value=None)
    broker.buy("AAPL", 1)
    assert len(tws.sent) == 2


def test_daily_limit_counts_earlier_scripts(make):
    limits = OrderLimits(max_orders_per_day=2)
    make(limits=limits)[0].buy("AAPL", 1, limit=5)
    broker, tws = make(limits=limits)
    broker.cancel(broker.buy("AAPL", 1, limit=5))  # a cancel does not count
    with pytest.raises(OrderError, match="2 orders today"):
        broker.buy("AAPL", 1, limit=5)
    assert len(tws.sent) == 1


def test_no_log_no_order_but_cancelling_still_works(make, monkeypatch):
    broker, tws = make()
    order = broker.buy("AAPL", 1, limit=5)

    def locked(*args):
        raise PermissionError("open in Excel")

    monkeypatch.setattr(broker.log, "write", locked)
    with pytest.raises(OrderError, match="not sent"):
        broker.buy("AAPL", 1, limit=5)
    assert len(tws.sent) == 1
    with pytest.warns(UserWarning, match="not in the log"):
        assert broker.cancel(order).status == "cancelled"


@pytest.mark.parametrize(
    "symbol, quantity, limit",
    [("", 1, 5), ("A", 0, 5), ("A", -1, 5), ("A", 1.5, 5), ("A", True, 5),
     ("A", 1, 0), ("A", 1, float("nan"))],
)  # fmt: skip
def test_bad_requests(make, symbol, quantity, limit):
    broker, tws = make()
    with pytest.raises(ValueError):
        broker.buy(symbol, quantity, limit=limit)
    assert tws.sent == []


def test_open_orders_include_other_people(make):
    broker, tws = make()
    mine = broker.buy("AAPL", 1, limit=5)

    def answer():
        for number, client, account in ((7, 55, "DU1"), (8, 55, "OTHER")):
            order = Order(
                orderId=number, clientId=client, permId=number, action="SELL",
                totalQuantity=Decimal(3), orderType="MKT", orderRef="Ben",
                account=account,
            )  # fmt: skip
            tws.wrapper.openOrder(
                number, Contract(symbol="MSFT"), order, OrderState(status="Submitted")
            )
        tws.wrapper.openOrderEnd()

    tws.reqAllOpenOrders = answer
    [theirs] = broker.open_orders()
    assert (theirs.id, theirs.trader, theirs.symbol) == ("55-7", "Ben", "MSFT")
    assert theirs.limit is None and theirs.status == "open"
    with pytest.raises(OrderError, match="another connection"):
        broker.cancel(theirs)
    assert mine.id.startswith("101-")


def test_fills_table(make):
    broker, tws = make()
    assert not broker.__class__._readonly

    def answer(number, wanted):
        for account in ("DU1", "OTHER"):
            execution = Execution(
                execId=account, orderId=7, clientId=55, side="SLD", orderRef="Ben",
                shares=Decimal(3), price=Decimal("9.5"), acctNumber=account,
                time=datetime(2026, 1, 5, 15, tzinfo=UTC),
            )  # fmt: skip
            tws.wrapper.execDetails(number, Contract(symbol="MSFT"), execution)
        tws.wrapper.execDetailsEnd(number)

    tws.reqExecutions = answer
    [row] = broker.fills().itertuples(index=False)
    assert (row.trader, row.symbol, row.side) == ("Ben", "MSFT", "SELL")
    assert (row.quantity, row.price, row.time.hour) == (3, 9.5, 10)
    assert row.commission != row.commission  # not reported yet


def test_silence_leaves_the_order_sending(make, monkeypatch):
    monkeypatch.setattr(ssqf.ibkr_orders.time, "monotonic", iter(range(0, 99, 3)).__next__)
    assert make("silent")[0].buy("AAPL", 1, limit=5).status == "sending"


def test_connection_can_send_orders_but_prices_cannot(make):
    broker, tws = make()
    broker.connect()
    assert tws.connection["readonly"] is False
    assert ssqf.IBKR._readonly is True
