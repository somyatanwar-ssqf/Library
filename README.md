# ssqf

Python library for our student quant fund. Version 0.1 does two things:

- **Gets daily prices** for US stocks and ETFs from Yahoo Finance or Interactive Brokers (IBKR), in one common format.
- **Backtests** a strategy on those prices, with trading costs.

It cannot place orders yet.

## Set it up (once per computer)

You need Python 3.12 or newer. Open PowerShell in this folder and run these one at a time:

```powershell
python -m venv .venv
```

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

The first line makes a private copy of Python in the `.venv` folder, so this project's packages don't mix with anything else. The second installs the library into it. The `-e` means changes to the code take effect without installing again.

## Run the example

```powershell
.\.venv\Scripts\python.exe examples\trend_backtest.py
```

To run your own script, put its name in place of the example's. In VS Code, choose the Python inside `.venv` as the interpreter and the Run button will work.

## Get prices

```python
from ssqf import YFinance

prices = YFinance().history("AAPL", start="2020-01-01", end="2024-12-31")
```

You get a pandas table with one row per day and the columns `open`, `high`, `low`, `close` and `volume`. Leave out `end` to get everything up to the last finished day.

Yahoo data is free and needs no login. It is unofficial and meant for research.

For IBKR, first open Trader Workstation (TWS) or IB Gateway, log in, and turn on API connections in its settings. Then:

```python
from ssqf import IBKR

with IBKR(paper=True) as ibkr:
    prices = ibkr.history("AAPL", start="2020-01-01")
```

- Your password stays in TWS. This library never asks for it.
- Add `gateway=True` if you use IB Gateway.
- Scripts connected to the same TWS at the same time each need their own number, such as `client_id=2`.

**The IBKR part has not been tried against a real IBKR connection yet.** Its tests use a stand-in.

## Backtest a strategy

A strategy is a function. It gets the prices so far and returns how much of the account to hold, from `0` (all cash) to `1` (fully invested).

```python
from ssqf import YFinance, backtest

source = YFinance()
prices = source.history("AAPL", start="2020-01-01")

def trend(past):
    if len(past) < 50:
        return 0
    return 1 if past.close.iloc[-1] > past.close.tail(50).mean() else 0

result = backtest(trend, prices, cash=100_000,
                  benchmark=source.history("SPY", start="2020-01-01"))

print(result.summary())
result.equity   # account value each day
result.trades   # every trade, with its costs
```

How it works:

- The strategy decides after a day's close, and the trade happens at the **next day's open**. It is never given later prices.
- It trades only when the returned number changes, in whole shares.
- Each trade pays commission and slippage (getting a slightly worse price than the open). Commission follows IBKR's Fixed plan. Slippage is a guess of 0.05%. Change either with `costs=Costs(slippage=0.001)`.

Keep in mind:

- It handles one stock or ETF at a time, with no short selling or borrowing.
- It assumes your trade always fills and doesn't move the price. Cash earns no interest, and taxes are ignored.
- Prices are adjusted for splits and dividends, so old prices and share counts differ from what you would have seen then. Compare prices with each other, not with fixed levels like "buy under $50".
- Trying many strategies and keeping the best one on the same data usually gives results that don't last. Save some years to test on at the end.

## Run the tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Add `-m "not network"` to skip the one that downloads real prices.

## Where things are

| File | What it does |
| --- | --- |
| `src/ssqf/data.py` | The common price format, and the `DataSource` class every source follows |
| `src/ssqf/yahoo.py` | Yahoo Finance prices |
| `src/ssqf/ibkr.py` | IBKR prices, over a read-only connection |
| `src/ssqf/backtest.py` | The backtester |

To add another broker's prices, make a class like `YFinance` with its own `_fetch`. Orders will get their own files, separate from prices.
