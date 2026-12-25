import math

import pandas as pd
import pytest

from ssqf import Costs, backtest

FREE = Costs(per_share=0, minimum=0, maximum_fraction=0, slippage=0)


def bars(opens, closes):
    index = pd.bdate_range("2024-01-01", periods=len(opens), name="date")
    frame = pd.DataFrame({"open": opens, "close": closes}, index=index, dtype=float)
    frame["high"] = frame[["open", "close"]].max(axis=1)
    frame["low"] = frame[["open", "close"]].min(axis=1)
    frame["volume"] = 1000.0
    return frame


def test_decision_at_close_trades_at_next_open():
    prices = bars([10, 20, 40], [15, 30, 50])
    result = backtest(lambda past: 1, prices, cash=1000, costs=FREE)
    trade = result.trades.iloc[0]
    assert (trade.date, trade.price, trade.shares) == (prices.index[1], 20, 50)
    assert result.equity.tolist() == [1000, 1500, 2500]


def test_strategy_only_sees_the_past_and_cannot_change_prices():
    prices = bars([10, 11, 12, 13], [10, 11, 12, 13])
    original = prices.copy()
    seen = []

    def nosy(past):
        seen.append(list(past.index))
        past.loc[:, "open"] = 1.0
        return 1

    backtest(nosy, prices, cash=1000, costs=FREE)
    assert seen == [list(prices.index[:n]) for n in (1, 2, 3)]
    pd.testing.assert_frame_equal(prices, original)


def test_changing_the_future_does_not_change_earlier_results():
    closes = [10, 12, 9, 13, 8, 14, 7, 15]
    prices = bars(closes, closes)
    altered = prices.copy()
    altered.iloc[5:, :4] *= 3

    def follow(past):
        return 1 if past.close.iloc[-1] > past.close.mean() else 0

    a = backtest(follow, prices, cash=1000)
    b = backtest(follow, altered, cash=1000)
    assert len(a.trades) > 1
    assert a.equity.iloc[:5].tolist() == b.equity.iloc[:5].tolist()


def test_costs_by_hand():
    prices = bars([100, 100, 110], [100, 100, 110])
    costs = Costs(per_share=0.01, minimum=1, maximum_fraction=0.01, slippage=0.01)
    result = backtest(lambda past: 1 if len(past) == 1 else 0, prices, 10_000, costs)
    buy, sell = result.trades.iloc[0], result.trades.iloc[1]
    # 99 shares would cost 9,999 plus a 1.00 commission: exactly 10,000.
    assert (buy.shares, buy.price, buy.commission) == (99, 101, 1)
    assert sell.price == pytest.approx(108.9)
    assert result.equity.iloc[-1] == pytest.approx(99 * 108.9 - 1)


def test_commission_minimum_rate_and_cap():
    costs = Costs()
    assert costs.commission(100, 50) == 1.0
    assert costs.commission(1000, 50) == 5.0
    assert costs.commission(10, 0.20) == pytest.approx(0.02)


@pytest.mark.parametrize("cash", [50, 101, 1234.56, 10_000, 1e7])
@pytest.mark.parametrize("price", [0.05, 3.33, 101, 4999])
def test_never_spends_more_than_it_has(cash, price):
    result = backtest(lambda past: 1, bars([price] * 3, [price] * 3), cash)
    trades = result.trades
    spent = (trades.shares * trades.price + trades.commission).sum()
    assert spent <= cash
    one_more = price * 1.0005 + Costs().per_share + 1
    assert cash - spent < 2 * one_more  # and it does not leave much unused


def test_trades_only_when_the_target_changes():
    prices = bars([10, 11, 15, 9, 20], [10, 11, 15, 9, 20])
    result = backtest(lambda past: 0.5, prices, cash=1000, costs=FREE)
    assert result.trades.shares.tolist() == [45]


def test_benchmark_buys_and_holds():
    prices = bars([10, 10, 10], [10, 10, 10])
    index_fund = bars([50, 50, 60], [50, 55, 75])
    result = backtest(lambda p: 0, prices, 1000, FREE, benchmark=index_fund)
    assert result.equity.tolist() == [1000, 1000, 1000]
    assert result.benchmark.tolist() == [1000, 1100, 1500]
    assert "n/a" in result.summary()  # no Sharpe ratio when nothing moves


def test_stats_by_hand():
    prices = bars([100, 100, 100, 100], [100, 120, 90, 108])
    stats = backtest(lambda p: 1, prices, 1000, FREE).stats().strategy
    daily = pd.Series([0.2, -0.25, 0.2])
    assert stats["Total return"] == pytest.approx(0.08)
    assert stats["Worst drop"] == pytest.approx(-0.25)
    assert stats["Sharpe ratio"] == pytest.approx(
        daily.mean() / daily.std() * math.sqrt(252)
    )


@pytest.mark.parametrize("bad", [None, -0.1, 1.5, float("nan"), "all in"])
def test_bad_strategy_answers_are_refused(bad):
    with pytest.raises(ValueError, match="strategy returned"):
        backtest(lambda past: bad, bars([10, 10], [10, 10]))


def test_bad_inputs_are_refused():
    good = bars([10, 10, 10], [10, 10, 10])
    with pytest.raises(ValueError, match="oldest first"):
        backtest(lambda p: 1, good.iloc[::-1])
    with pytest.raises(ValueError, match="missing, zero"):
        backtest(lambda p: 1, good.assign(open=float("nan")))
    with pytest.raises(ValueError, match="same dates"):
        backtest(lambda p: 1, good, benchmark=good.iloc[:2])
    with pytest.raises(ValueError, match="cash"):
        backtest(lambda p: 1, good, cash=0)
