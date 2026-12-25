# ssqf

Python library for our student quant fund. Version 0.2 does three things:

- **Gets daily prices** for US stocks and ETFs from Yahoo Finance or Interactive Brokers (IBKR), in one common format.
- **Backtests** a strategy on those prices, with trading costs.
- **Places orders** through IBKR, on a practice account unless you say otherwise.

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

### Run it in LEAN

[LEAN](https://github.com/QuantConnect/Lean) is the open source engine behind QuantConnect. Add `engine="lean"` to run the same backtest there:

```python
result = backtest(trend, prices, engine="lean")
```

You need [Docker Desktop](https://www.docker.com/products/docker-desktop/) open, and the LEAN image downloaded once with `docker pull quantconnect/lean:latest` (about 14 GB to download, 42 GB on disk). No QuantConnect account is needed, and LEAN runs with no internet access. `examples/lean_backtest.py` runs both engines. Seven years of prices take about a minute in LEAN.

Your strategy runs in our Python, and LEAN gets its daily decisions along with the prices. LEAN then fills the orders and keeps the account. So LEAN checks our trading and accounting, but not whether the strategy itself is a good idea.

Expect small differences between the two:

- **How many shares.** The simple engine picks the number of shares using the opening price it trades at. LEAN picks it the evening before, using the closing price, as you would have to in real life. If the price then jumps overnight and the cash falls short, LEAN buys fewer shares. Add `borrow=True` to let it borrow the difference instead, with no interest charged.
- **Everything else is set to match:** the trading days, commission, slippage and prices.

LEAN's own statistics are not shown, because it works out some of them, such as the Sharpe ratio, differently. The benchmark always uses the simple engine.

## Place orders

**This has not been tried against a real IBKR connection yet, not even a practice one.** Its tests use a stand-in. Try it on a practice account first, with `examples\paper_order.py`.

Open TWS or IB Gateway and log in with **paper trading** selected. In TWS, go to File > Global Configuration > API > Settings, turn on "Enable ActiveX and Socket Clients" and turn **off** "Read-Only API". Then:

```python
from ssqf import IBKRBroker

with IBKRBroker(trader="Somya") as broker:
    order = broker.buy("AAPL", 10, limit=200)   # pay at most $200 a share
    broker.wait(order, timeout=60)              # give it up to a minute to fill
    print(order.status, order.filled, order.average_price)

    if not order.done:
        broker.cancel(order)
        print(order.status)
```

| Call | What it does |
| --- | --- |
| `broker.buy(symbol, quantity, limit=...)` | Buys. Leave out `limit` for a market order, which takes whatever the price is |
| `broker.sell(symbol, quantity, limit=...)` | Sells, in the same way |
| `broker.refresh(order)` | Gets the latest status. An order does not update by itself |
| `broker.wait(order, timeout=60)` | Waits until the order is finished or the time is up |
| `broker.cancel(order)` | Asks to cancel. Check `order.status` after, because it may have filled first |
| `broker.open_orders()` | Every order in the account that is still waiting, whoever placed it |
| `broker.fills()` | Today's trades in the account, as a table |

`order.status` is `sending`, `open`, `cancelling`, `filled`, `cancelled`, `rejected` or `unknown`. If it is `rejected`, `order.message` says why. If it is `unknown`, the connection was lost and the order may still be live, so check TWS.

**Real money** needs `IBKRBroker(paper=False)`. The library also checks the account number after connecting. It stops if you asked for practice and TWS is logged in to the real account, or the other way round.

**Limits.** Because everyone shares one account, an order is stopped before it is sent if it is worth more than $10,000, or if this computer already sent 20 orders that day. Change them with `limits=OrderLimits(max_value=5_000, max_orders_per_day=10)`. They catch typing mistakes and runaway scripts. They are not a security control, since anyone can change them.

**Who placed what.** Every order and cancel request is written to `.ssqf\orders.csv` in your user folder before it is sent. That file covers only this computer. The trader's name also goes to IBKR with the order, so `open_orders()` and `fills()` show it for everyone.

Keep in mind:

- Selling more shares than the fund holds opens a short position. The library does not stop this.
- Orders last until the market closes that day, and trade only in regular hours.
- To cancel an order from a later script, find it with `open_orders()` and connect with the same `client_id` that placed it. TWS can cancel any order.
- If a script stops with an error while sending, check TWS before running it again, or you may buy twice.

## Run the tests

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Add `-m "not network and not lean"` to skip the ones that download real prices or need Docker.

## Where things are

| File | What it does |
| --- | --- |
| `src/ssqf/data.py` | The common price format, and the `DataSource` class every source follows |
| `src/ssqf/yahoo.py` | Yahoo Finance prices |
| `src/ssqf/ibkr.py` | IBKR prices, over a read-only connection |
| `src/ssqf/backtest.py` | The backtester |
| `src/ssqf/orders.py` | The common order format, the limits, the log, and the `Broker` class every broker follows |
| `src/ssqf/ibkr_orders.py` | IBKR orders. The only file that can send one |
| `src/ssqf/ibkr_connection.py` | Connecting to TWS, shared by IBKR prices and orders |
| `src/ssqf/lean.py` | Runs a backtest in LEAN through Docker |
| `src/ssqf/_lean_algorithm.py` | The part that runs inside LEAN |

To add another broker's prices, make a class like `YFinance` with its own `_fetch`. To add its orders, make a class like `IBKRBroker`.
