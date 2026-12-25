import asyncio
import socket
from datetime import date, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from ib_async import BarData

import ssqf.data
import ssqf.ibkr
from ssqf import IBKR, DataError, DataSource, YFinance
from ssqf.data import COLUMNS, NEW_YORK


class Canned(DataSource):
    def __init__(self, frame):
        self.frame = frame

    def _fetch(self, symbol, first, last):
        return self.frame


def raw(index):
    return pd.DataFrame(
        {"Open": 1, "High": 2, "Low": 1, "Close": 2, "Volume": 9, "Dividends": 0},
        index=index,
    )


def set_clock(monkeypatch, *when):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(*when, tzinfo=tz)

    monkeypatch.setattr(ssqf.data, "datetime", Clock)
    monkeypatch.setattr(ssqf.ibkr, "datetime", Clock)


def test_common_format_keeps_the_new_york_date():
    index = pd.date_range("2024-01-02", periods=3, tz="America/New_York")
    out = Canned(raw(index)).history("X", "2024-01-02", "2024-01-03")
    assert list(out.columns) == COLUMNS
    assert out.index.tolist() == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-03")]
    assert (out.dtypes == float).all()


@pytest.mark.parametrize("hour, days", [(12, 1), (17, 2)])
def test_unfinished_day_is_left_out(monkeypatch, hour, days):
    set_clock(monkeypatch, 2024, 1, 3, hour)
    frame = raw(pd.to_datetime(["2024-01-02", "2024-01-03"]))
    assert len(Canned(frame).history("X", "2024-01-01")) == days


def test_missing_prices_are_dropped_with_a_warning():
    frame = raw(pd.to_datetime(["2024-01-02", "2024-01-03"])).astype(float)
    frame.iloc[0, 0] = float("nan")
    with pytest.warns(UserWarning, match="2024-01-02"):
        assert len(Canned(frame).history("X", "2024-01-01", "2024-01-05")) == 1


def test_bad_requests():
    with pytest.raises(DataError):
        Canned(pd.DataFrame()).history("X", "2024-01-01")
    with pytest.raises(ValueError, match="after end"):
        Canned(pd.DataFrame()).history("X", "2024-02-01", "2024-01-01")


class FakeIB:
    """Stands in for a real connection. It proves our side only."""

    def __init__(self, known=True, bars=()):
        self.known, self.bars, self.request = known, bars, None

    def isConnected(self):
        return True

    def qualifyContracts(self, contract):
        return [contract if self.known else None]

    def reqHistoricalData(self, contract, **request):
        self.request = request
        return self.bars


def ibkr_with(fake):
    source = IBKR()
    source._ib = fake
    return source


def test_ibkr_bars_become_the_common_format(monkeypatch):
    set_clock(monkeypatch, 2024, 1, 10, 17)
    price = Decimal("10.5")
    bars = [
        BarData(date=date(2024, 1, d), open=price, high=price, low=price,
                close=price, volume=Decimal(100))
        for d in (2, 3, 4)
    ]  # fmt: skip
    fake = FakeIB(bars=bars)
    out = ibkr_with(fake).history("AAPL", "2024-01-03", "2024-01-03")
    assert out.index.tolist() == [pd.Timestamp("2024-01-03")]
    assert out.iloc[0].tolist() == [10.5, 10.5, 10.5, 10.5, 100]
    assert (out.dtypes == float).all()
    assert fake.request["endDateTime"] == ""  # required for adjusted prices
    assert fake.request["durationStr"] == "8 D"


def test_ibkr_long_requests_use_years():
    today = datetime.now(NEW_YORK).date()
    assert ssqf.ibkr._duration(today - timedelta(days=364)) == "365 D"
    assert ssqf.ibkr._duration(today - timedelta(days=365)) == "2 Y"


def test_ibkr_unknown_symbol_and_no_data():
    with pytest.raises(DataError, match="no single"):
        ibkr_with(FakeIB(known=False)).history("NOPE", "2024-01-01")
    with pytest.raises(DataError, match="sent no prices"):
        ibkr_with(FakeIB()).history("AAPL", "2024-01-01")


def test_ibkr_ports():
    assert IBKR().port == 7497
    assert IBKR(paper=False, gateway=True).port == 4001
    assert IBKR(port=5000).port == 5000


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_ibkr_not_running_gives_a_helpful_error():
    with pytest.raises(DataError, match="open and logged in"):
        IBKR(port=closed_port()).connect()


def test_ibkr_connect_works_inside_a_running_loop_like_jupyter():
    async def cell():
        with pytest.raises(DataError, match="open and logged in"):
            IBKR(port=closed_port()).connect()

    asyncio.run(cell())


@pytest.mark.network
def test_yfinance_for_real():
    out = YFinance().history("AAPL", "2024-01-02", "2024-01-09")
    assert list(out.columns) == COLUMNS
    assert len(out) == 6
    assert out.index[-1] == pd.Timestamp("2024-01-09")
    with pytest.raises(DataError):
        YFinance().history("ZZZZNOTREAL", "2024-01-02", "2024-01-09")
