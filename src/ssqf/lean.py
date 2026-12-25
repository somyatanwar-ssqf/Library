"""Runs a backtest in LEAN, QuantConnect's open source engine, through Docker.

The strategy itself runs here, in our own Python. LEAN receives its daily
decisions and the prices, and works out the trades and the account value.
"""

import json
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from dataclasses import asdict
from pathlib import Path

import pandas as pd

IMAGE = "quantconnect/lean:latest"
TIMEOUT = 600  # seconds
# LEAN sees every stock under this made-up name, so that none of its own
# sample data, such as AAPL's past splits, gets mixed in with our prices.
TICKER = "ssqf"
ALGORITHM = Path(__file__).with_name("_lean_algorithm.py")


class LeanError(Exception):
    """LEAN could not run, or did not finish the backtest."""


def simulate(decisions, prices, cash, costs, borrow=False):
    """Trade on `decisions` (one per day, except the last) inside LEAN."""
    _check_docker()
    with tempfile.TemporaryDirectory(
        prefix="ssqf-lean-", ignore_cleanup_errors=True
    ) as name:
        folder = Path(name)
        _write_job(folder, decisions, prices, cash, costs, borrow)
        log = _run(folder)
        results = folder / "job" / "results.json"
        if not results.exists():
            raise LeanError(f"LEAN did not finish the backtest. It said:\n{_tail(log)}")
        return _read(json.loads(results.read_text()), prices)


def _check_docker():
    if shutil.which("docker") is None:
        raise LeanError("Docker is not installed. LEAN needs Docker Desktop.")
    if _docker("version").returncode:
        raise LeanError("Docker is not running. Open Docker Desktop and try again.")
    if _docker("image", "inspect", IMAGE).returncode:
        raise LeanError(
            f"The LEAN image is not on this computer. Download it once with "
            f"`docker pull {IMAGE}`. It is many gigabytes."
        )


def _docker(*args, timeout=60):
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _write_job(folder, decisions, prices, cash, costs, borrow):
    days = [str(day.date()) for day in prices.index]
    job = folder / "job"
    job.mkdir()
    (job / "job.json").write_text(
        json.dumps(
            {
                "ticker": TICKER,
                "first": days[0],
                "last": days[-1],
                "cash": cash,
                "costs": asdict(costs),
                "borrow": borrow,
                "decisions": dict(zip(days, decisions, strict=False)),
            }
        )
    )
    shutil.copy(ALGORITHM, job / "algorithm.py")

    # LEAN's format for daily prices: a zipped CSV in ten-thousandths of a dollar.
    daily = folder / "equity" / "usa" / "daily"
    daily.mkdir(parents=True)
    for extra in ("map_files", "factor_files"):
        (folder / "equity" / "usa" / extra).mkdir()
    lines = []
    for row in prices.itertuples():
        scaled = [round(p * 10_000) for p in (row.open, row.high, row.low, row.close)]
        numbers = ",".join(str(n) for n in [*scaled, int(row.volume)])
        lines.append(f"{row.Index:%Y%m%d} 00:00,{numbers}")
    with zipfile.ZipFile(daily / f"{TICKER}.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{TICKER}.csv", "\n".join(lines) + "\n")


def _run(folder):
    container = f"ssqf-lean-{uuid.uuid4().hex[:12]}"
    command = [
        "run",
        "--rm",
        "--name", container,
        "--pull", "never",
        "--network", "none",
        "--mount", f"type=bind,source={folder / 'job'},target=/ssqf",
        "--mount", f"type=bind,source={folder / 'equity'},target=/Lean/Data/equity,readonly",
        IMAGE,
        "--data-folder", "/Lean/Data",
        "--algorithm-language", "Python",
        "--algorithm-type-name", "SsqfAlgorithm",
        "--algorithm-location", "/ssqf/algorithm.py",
        "--results-destination-folder", "/ssqf",
        "--close-automatically", "true",
    ]  # fmt: skip
    try:
        done = _docker(*command, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        _docker("kill", container)
        raise LeanError(f"LEAN took more than {TIMEOUT} seconds.") from None
    return done.stdout + done.stderr


def _tail(log):
    lines = [line for line in log.splitlines() if line.strip()]
    errors = [line for line in lines if "ERROR" in line]
    return "\n".join((errors or lines)[-15:])


def _read(results, prices):
    if results["problems"]:
        raise LeanError("LEAN refused an order: " + results["problems"][0])
    equity = pd.Series(results["equity"], name="equity", dtype=float)
    equity.index = pd.to_datetime(equity.index)
    if not equity.index.equals(prices.index):
        missing = prices.index.difference(equity.index)
        raise LeanError(
            f"LEAN skipped {len(missing)} of the {len(prices)} days"
            + (f", the first being {missing[0].date()}." if len(missing) else ".")
        )
    equity.index = prices.index

    trades = []
    for fill in results["fills"]:
        day = pd.Timestamp(fill["date"])
        shares = abs(fill["quantity"])
        trades.append(
            {
                "date": day,
                "side": "buy" if fill["quantity"] > 0 else "sell",
                "shares": shares,
                "price": fill["price"],
                "commission": fill["commission"],
                "slippage": shares * abs(fill["price"] - prices.at[day, "open"]),
            }
        )
    columns = ["date", "side", "shares", "price", "commission", "slippage"]
    return equity, pd.DataFrame(trades, columns=columns)
