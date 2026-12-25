import json
import subprocess
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from ssqf import Costs, LeanError, backtest, lean
from test_backtest import bars

UP_DOWN = [100, 101, 103, 102, 105, 104, 107]


def strategy(past):
    return 1 if len(past) in (2, 3, 6) else 0


@pytest.fixture
def docker(monkeypatch):
    """A stand-in for Docker. `answer` is what LEAN would have written."""
    seen = {}

    def fake(*args, timeout=60):
        if args[0] == "run":
            mount = next(a for a in args if a.endswith("target=/ssqf"))
            job = Path(mount.split("source=")[1].rsplit(",target=")[0])
            seen["args"] = args
            seen["job"] = json.loads((job / "job.json").read_text())
            daily = job.parent / "equity/usa/daily/ssqf.zip"
            with zipfile.ZipFile(daily) as archive:
                seen["csv"] = archive.read("ssqf.csv").decode()
            if "answer" in seen:
                (job / "results.json").write_text(json.dumps(seen["answer"]))
        code = 1 if args[0] == seen.get("fails") else 0
        return subprocess.CompletedProcess(args, code, "ERROR:: it broke", "")

    monkeypatch.setattr(lean, "_docker", fake)
    monkeypatch.setattr(lean.shutil, "which", lambda name: name)
    return seen


def test_job_and_results(docker):
    prices = bars([10, 20, 40.5], [15, 30, 50])
    days = [str(d.date()) for d in prices.index]
    docker["answer"] = {
        "equity": dict(zip(days, [1000, 1400, 2300])),
        "fills": [{"date": days[1], "quantity": 40, "price": 20.5, "commission": 1.0}],
        "problems": [],
    }
    result = backtest(lambda past: 0.5, prices, 1000, engine="lean")

    assert docker["job"]["decisions"] == {days[0]: 0.5, days[1]: 0.5}
    assert docker["csv"].splitlines()[2] == "20240103 00:00,405000,500000,405000,500000,1000"
    assert docker["job"]["borrow"] is False
    assert "never" in docker["args"]  # no surprise download
    assert result.equity.tolist() == [1000, 1400, 2300]
    trade = result.trades.iloc[0]
    assert (trade.side, trade.shares, trade.slippage) == ("buy", 40, 20)
    assert "Trades: 1" in result.summary()


def test_problems_are_explained(docker):
    prices = bars([10, 10, 10], [10, 10, 10])
    with pytest.raises(LeanError, match="it broke"):
        backtest(strategy, prices, engine="lean")
    docker["answer"] = {"equity": {"2024-01-01": 1}, "fills": [], "problems": []}
    with pytest.raises(LeanError, match="skipped 2 of the 3"):
        backtest(strategy, prices, engine="lean")
    docker["answer"]["problems"] = ["no money"]
    with pytest.raises(LeanError, match="no money"):
        backtest(strategy, prices, engine="lean")
    docker["fails"] = "version"
    with pytest.raises(LeanError, match="Open Docker Desktop"):
        backtest(strategy, prices, engine="lean")
    docker["fails"] = "image"
    with pytest.raises(LeanError, match="docker pull"):
        backtest(strategy, prices, engine="lean")


def test_unknown_engine():
    prices = bars([10, 10], [10, 10])
    with pytest.raises(ValueError, match="engine"):
        backtest(strategy, prices, engine="zipline")
    with pytest.raises(ValueError, match="borrow"):
        backtest(strategy, prices, borrow=True)


@pytest.mark.lean
def test_real_lean_matches_ours_when_sizing_cannot_differ():
    """Each open equals the previous close, so both engines size trades alike."""
    prices = bars([UP_DOWN[0], *UP_DOWN[:-1]], UP_DOWN)
    # Real trading days: LEAN knows the market is shut on 1 January.
    prices.index = pd.bdate_range("2024-01-02", periods=len(prices), name="date")
    costs = Costs(slippage=0.001)
    ours = backtest(strategy, prices, costs=costs)
    theirs = backtest(strategy, prices, costs=costs, engine="lean")
    assert len(ours.trades) == 3
    pd.testing.assert_frame_equal(theirs.trades, ours.trades, check_dtype=False)
    pd.testing.assert_series_equal(theirs.equity, ours.equity)


@pytest.mark.lean
@pytest.mark.parametrize("borrow", [False, True])
def test_real_lean_borrows_only_when_allowed(borrow):
    prices = bars([100, 110, 110, 121, 121], [100, 110, 110, 121, 121])
    prices.index = pd.bdate_range("2024-01-02", periods=5, name="date")

    def buy_twice(past):
        return 0 if len(past) == 2 else 1

    result = backtest(buy_twice, prices, 10_000, engine="lean", borrow=borrow)
    trades = result.trades
    flow = trades.shares * trades.price
    flow = flow.where(trades.side == "sell", -flow) - trades.commission
    lowest = 10_000 + flow.cumsum().min()
    assert trades.side.tolist() == ["buy", "sell", "buy"]
    assert (lowest < 0) == borrow
    if not borrow:
        ours = backtest(buy_twice, prices, 10_000)
        pd.testing.assert_frame_equal(trades, ours.trades, check_dtype=False)
        pd.testing.assert_series_equal(result.equity, ours.equity)
