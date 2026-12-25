"""Place one small practice order and cancel it. Sends no real orders.

First open TWS, log in with paper trading, and allow orders through the API
(see "Place orders" in the README).
"""

from datetime import date, timedelta

from ssqf import IBKRBroker, YFinance

prices = YFinance().history("AAPL", start=date.today() - timedelta(days=10))
limit = round(prices.close.iloc[-1] * 0.97, 2)  # 3% lower, so it should wait

with IBKRBroker(paper=True) as broker:
    order = broker.buy("AAPL", 1, limit=limit)
    print("Placed:", order)
    broker.cancel(order)
    print("After cancelling:", order)
