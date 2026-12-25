"""A simple daily backtester for one stock or ETF at a time.

The timeline, which is what keeps a strategy from seeing the future:

    close of day 1   the strategy sees days up to and including day 1
    open of day 2    the resulting trade happens, with costs
    close of day 2   the account is valued, the strategy sees day 2, and so on
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd

from .data import PRICES

TRADING_DAYS = 252


@dataclass(frozen=True)
class Costs:
    """What trading costs. Defaults follow IBKR Pro Fixed pricing for US stocks.

    slippage is the gap between the opening price and the price you really get,
    as a fraction: 0.0005 is 0.05%. It is an assumption, not a measurement.
    """

    per_share: float = 0.005
    minimum: float = 1.0
    maximum_fraction: float = 0.01
    slippage: float = 0.0005

    def __post_init__(self):
        if min(self.per_share, self.minimum, self.maximum_fraction) < 0:
            raise ValueError("commissions cannot be negative")
        if not 0 <= self.slippage < 1:
            raise ValueError("slippage must be from 0 up to 1")

    def commission(self, shares: int, price: float) -> float:
        fee = max(self.minimum, shares * self.per_share)
        return min(fee, self.maximum_fraction * shares * price)


@dataclass
class BacktestResult:
    """equity and benchmark hold the account value at each day's close."""

    equity: pd.Series
    benchmark: pd.Series
    trades: pd.DataFrame

    def stats(self) -> pd.DataFrame:
        """The results as numbers, with the benchmark alongside."""
        return pd.DataFrame(
            {"strategy": _stats(self.equity), "benchmark": _stats(self.benchmark)}
        )

    def summary(self) -> str:
        """The results as text, ready to print."""
        table = self.stats().astype(object)
        for name in table.index:
            style = "{:.2f}" if name == "Sharpe ratio" else "{:.1%}"
            table.loc[name] = [
                "n/a" if math.isnan(v) else style.format(v) for v in table.loc[name]
            ]
        first, last = self.equity.index[[0, -1]]
        return "\n".join(
            [
                f"{first.date()} to {last.date()}",
                f"Final value: {self.equity.iloc[-1]:,.2f} "
                f"(started with {self.equity.iloc[0]:,.2f})",
                table.to_string(),
                f"Trades: {len(self.trades)}, commission: "
                f"{self.trades.commission.sum():,.2f}, slippage: "
                f"{self.trades.slippage.sum():,.2f}",
            ]
        )


def backtest(
    strategy: Callable[[pd.DataFrame], float],
    prices: pd.DataFrame,
    cash: float = 100_000,
    costs: Costs = Costs(),
    benchmark: pd.DataFrame | None = None,
    engine: str = "simple",
    borrow: bool = False,
) -> BacktestResult:
    """Replay `prices` day by day and see how `strategy` would have done.

    strategy:  a function that gets the prices so far and returns the fraction
               of the account to hold: 0 is all cash, 1 is fully invested. It
               trades only when that number changes, in whole shares.
    prices:    from the `history` method of a data source.
    benchmark: prices to compare with, such as SPY. The comparison buys on the
               first possible day and holds. By default it holds `prices` itself.
    engine:    "simple" is this file. "lean" sends the strategy's decisions to
               LEAN, which needs Docker Desktop running. The benchmark always
               uses the simple engine.
    borrow:    only for LEAN. If the price jumps overnight, a purchase can cost
               more than the cash in the account. False buys fewer shares; True
               borrows the difference, free of interest.
    """
    if engine not in ("simple", "lean"):
        raise ValueError(f'engine must be "simple" or "lean", not {engine!r}')
    if borrow and engine != "lean":
        raise ValueError('borrow=True needs engine="lean"')
    _check(prices, "prices")
    if not (math.isfinite(cash) and cash > 0):
        raise ValueError("cash must be more than 0")

    if benchmark is None:
        benchmark = prices
    else:
        _check(benchmark, "benchmark")
        missing = prices.index.difference(benchmark.index)
        if len(missing):
            raise ValueError(
                f"benchmark has no price on {len(missing)} of the days in prices, "
                f"the first being {missing[0].date()}. Fetch both for the same dates."
            )
        benchmark = benchmark.loc[prices.index]

    if engine == "lean":
        from . import lean

        decisions = _decide(strategy, prices)
        equity, trades = lean.simulate(decisions, prices, cash, costs, borrow)
    else:
        equity, trades = _simulate(strategy, prices, cash, costs)
    held, _ = _simulate(lambda past: 1, benchmark, cash, costs)
    return BacktestResult(equity, held, trades)


def _decide(strategy, prices):
    """The strategy's answer at each close but the last, seeing only the past.

    The copy holds no later rows, and changing it cannot affect the backtest.
    """
    return [
        _weight(strategy(prices.iloc[:seen].copy()), prices.index[seen - 1])
        for seen in range(1, len(prices))
    ]


def _simulate(strategy, prices, cash, costs):
    opens = prices["open"].tolist()
    closes = prices["close"].tolist()
    shares = 0
    target = 0.0
    equity = [cash]  # the first day is only watched, so nothing is held yet
    trades = []

    # Each decision is made at yesterday's close.
    for today, wanted in enumerate(_decide(strategy, prices), start=1):
        # Today's open: trade.
        if wanted != target:
            target = wanted
            change = _shares_for(target, shares, cash, opens[today], costs) - shares
            if change:
                price = opens[today] * (1 + math.copysign(costs.slippage, change))
                fee = costs.commission(abs(change), price)
                cash -= change * price + fee
                shares += change
                trades.append(
                    {
                        "date": prices.index[today],
                        "side": "buy" if change > 0 else "sell",
                        "shares": abs(change),
                        "price": price,
                        "commission": fee,
                        "slippage": abs(change) * opens[today] * costs.slippage,
                    }
                )

        # Today's close: value the account.
        equity.append(cash + shares * closes[today])

    columns = ["date", "side", "shares", "price", "commission", "slippage"]
    return (
        pd.Series(equity, index=prices.index, name="equity", dtype=float),
        pd.DataFrame(trades, columns=columns),
    )


def _shares_for(target, held, cash, price, costs):
    """Whole shares to own so the position is `target` of the account."""
    wanted = math.floor(target * (cash + held * price) / price)
    if wanted <= held:
        return wanted
    # Buying: leave enough cash for slippage and commission.
    price *= 1 + costs.slippage
    buy = min(wanted - held, math.floor(cash / price))
    while buy > 0 and buy * price + costs.commission(buy, price) > cash:
        over = buy * price + costs.commission(buy, price) - cash
        buy -= max(1, math.floor(over / (price + costs.per_share)))
    return held + max(buy, 0)


def _weight(value, day):
    try:
        weight = float(value)
    except (TypeError, ValueError):
        weight = math.nan
    if not 0 <= weight <= 1:
        raise ValueError(
            f"On {day.date()} the strategy returned {value!r}. It must return a "
            "number from 0 (all cash) to 1 (fully invested)."
        )
    return weight


def _check(prices, name):
    absent = [c for c in PRICES if c not in prices.columns]
    if absent:
        raise ValueError(f"{name} is missing the columns {absent}")
    if len(prices) < 2:
        raise ValueError(f"{name} needs at least 2 days")
    if not (prices.index.is_monotonic_increasing and prices.index.is_unique):
        raise ValueError(f"{name} must have one row per day, oldest first")
    values = prices[PRICES]
    if not ((values > 0) & (values < math.inf)).all(axis=None):
        raise ValueError(f"{name} has missing, zero or negative values")


def _stats(equity):
    daily = equity.pct_change().iloc[1:]
    growth = equity.iloc[-1] / equity.iloc[0]
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    spread = daily.std()
    return pd.Series(
        {
            "Total return": growth - 1,
            # Stretching a few months to a full year would mislead.
            "Yearly return": growth ** (1 / years) - 1 if years >= 1 else math.nan,
            "Yearly volatility": spread * math.sqrt(TRADING_DAYS),
            "Sharpe ratio": (
                daily.mean() / spread * math.sqrt(TRADING_DAYS)
                if spread > 0
                else math.nan
            ),
            "Worst drop": (equity / equity.cummax() - 1).min(),
        }
    )
