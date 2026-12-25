"""Runs inside LEAN's Docker container, not in our own Python.

It reads job.json, written by lean.py, and trades on the decisions in it. LEAN
does the rest: replaying the days, filling the orders and keeping the account.
"""

import json
import math
from datetime import datetime, timedelta

from AlgorithmImports import *

FOLDER = "/ssqf"


def commission(costs, shares, price):
    """The same sum as Costs.commission, which cannot be imported in here."""
    fee = max(costs["minimum"], shares * costs["per_share"])
    return min(fee, costs["maximum_fraction"] * shares * price)


class OurFees(FeeModel):
    def __init__(self, costs):
        super().__init__()
        self.costs = costs

    def get_order_fee(self, parameters):
        shares = float(parameters.order.absolute_quantity)
        side = 1 if parameters.order.quantity > 0 else -1
        slippage = side * self.costs["slippage"]
        price = float(parameters.security.open) * (1 + slippage)
        fee = commission(self.costs, shares, price)
        return OrderFee(CashAmount(fee, "USD"))


class OurSlippage:
    def __init__(self, fraction):
        self.fraction = fraction

    def get_slippage_approximation(self, asset, order):
        return float(asset.open) * self.fraction


class SsqfAlgorithm(QCAlgorithm):
    def initialize(self):
        with open(f"{FOLDER}/job.json") as file:
            job = json.load(file)
        self.costs = job["costs"]
        self.decisions = job["decisions"]
        self.target = 0.0
        self.equity = {}
        self.fills = []
        self.problems = []

        first = datetime.fromisoformat(job["first"])
        last = datetime.fromisoformat(job["last"]) + timedelta(days=1)
        self.set_start_date(first.year, first.month, first.day)
        self.set_end_date(last.year, last.month, last.day)
        self.set_cash(job["cash"])

        # The prices are already adjusted, so LEAN must not adjust them again.
        stock = self.add_equity(
            job["ticker"],
            Resolution.DAILY,
            fill_forward=False,
            data_normalization_mode=DataNormalizationMode.RAW,
        )
        stock.set_fee_model(OurFees(self.costs))
        stock.set_slippage_model(OurSlippage(self.costs["slippage"]))
        self.stock = stock.symbol
        self.set_benchmark(lambda time: 1)  # the default needs SPY data

    def on_data(self, data):
        if not data.bars.contains_key(self.stock):
            return
        bar = data.bars[self.stock]
        day = bar.time.strftime("%Y-%m-%d")
        self.equity[day] = float(self.portfolio.total_portfolio_value)

        wanted = self.decisions.get(day)
        if wanted is None or wanted == self.target:
            return
        self.target = wanted
        change = self.shares_to_trade(wanted, float(bar.close))
        if change:
            self.market_on_open_order(self.stock, change)

    def shares_to_trade(self, target, close):
        """Sized on tonight's close, because tomorrow's open is not known yet."""
        held = int(self.portfolio[self.stock].quantity)
        value = float(self.portfolio.total_portfolio_value)
        change = math.floor(target * value / close) - held
        if change <= 0:
            return change
        # Buying: leave enough cash for slippage and commission.
        price = close * (1 + self.costs["slippage"])
        cash = float(self.portfolio.cash)
        change = min(change, math.floor(cash / price))
        while change > 0 and change * price + commission(self.costs, change, price) > cash:
            change -= 1
        return max(change, 0)

    def on_order_event(self, event):
        if event.status == OrderStatus.FILLED:
            self.fills.append(
                {
                    "date": self.securities[self.stock]
                    .get_last_data()
                    .time.strftime("%Y-%m-%d"),
                    "quantity": int(event.fill_quantity),
                    "price": float(event.fill_price),
                    "commission": float(event.order_fee.value.amount),
                }
            )
        elif event.status == OrderStatus.INVALID:
            self.problems.append(str(event))

    def on_end_of_algorithm(self):
        with open(f"{FOLDER}/results.json", "w") as file:
            json.dump(
                {
                    "equity": self.equity,
                    "fills": self.fills,
                    "problems": self.problems,
                },
                file,
            )
