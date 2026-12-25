"""The trend example in both engines. Open Docker Desktop first.

LEAN takes about a minute.
"""

from ssqf import YFinance, backtest

source = YFinance()
prices = source.history("AAPL", start="2020-01-01")
index_fund = source.history("SPY", start="2020-01-01")


def trend(past):
    if len(past) < 50:
        return 0
    return 1 if past.close.iloc[-1] > past.close.tail(50).mean() else 0


for engine in ("simple", "lean"):
    result = backtest(trend, prices, benchmark=index_fund, engine=engine)
    print(f"--- {engine} ---")
    print(result.summary())
    print()
