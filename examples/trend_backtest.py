"""Hold AAPL while it is above its 50-day average, and compare with SPY."""

from ssqf import YFinance, backtest

source = YFinance()
prices = source.history("AAPL", start="2020-01-01")
index_fund = source.history("SPY", start="2020-01-01")


def trend(past):
    if len(past) < 50:
        return 0
    return 1 if past.close.iloc[-1] > past.close.tail(50).mean() else 0


result = backtest(trend, prices, cash=100_000, benchmark=index_fund)
print(result.summary())
print()
print(result.trades.tail())
