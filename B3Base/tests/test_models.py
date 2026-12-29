"""Contrato canonico de MarketData."""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from b3base.instruments import WDO, get_instrument
from b3base.models import (
    MarketData,
    SchemaError,
    Timeframe,
    validate_ohlcv,
)


def _frame(n: int = 5, tz: str | None = "UTC") -> pd.DataFrame:
    idx = pd.date_range("2026-01-05 12:00", periods=n, freq="5min", tz=tz)
    return pd.DataFrame(
        {
            "open": range(n),
            "high": [v + 1 for v in range(n)],
            "low": [v - 1 for v in range(n)],
            "close": [v + 0.5 for v in range(n)],
            "volume": [100] * n,
        },
        index=idx,
    )


class TestTimeframe:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("5m", "5m"), ("M5", "5m"), ("1h", "1h"), ("60m", "1h"), ("daily", "1d")],
    )
    def test_parse_aliases(self, raw, expected):
        assert Timeframe.parse(raw).code == expected

    def test_parse_idempotent(self):
        tf = Timeframe.parse("15m")
        assert Timeframe.parse(tf) is tf

    def test_rejects_unknown(self):
        with pytest.raises(ValueError, match="timeframe desconhecido"):
            Timeframe.parse("3s")

    def test_is_intraday(self):
        assert Timeframe.parse("5m").is_intraday
        assert not Timeframe.parse("1d").is_intraday
        assert not Timeframe.parse("1wk").is_intraday


class TestValidateOHLCV:
    def test_normalizes_column_case_and_order(self):
        df = _frame().rename(columns=str.upper)[
            ["VOLUME", "CLOSE", "OPEN", "HIGH", "LOW"]
        ]
        out = validate_ohlcv(df)
        assert list(out.columns) == ["open", "high", "low", "close", "volume"]

    def test_rejects_naive_index(self):
        with pytest.raises(SchemaError, match="tz-aware"):
            validate_ohlcv(_frame(tz=None))

    def test_rejects_missing_column(self):
        with pytest.raises(SchemaError, match="colunas obrigatorias ausentes"):
            validate_ohlcv(_frame().drop(columns=["volume"]))

    def test_rejects_duplicate_timestamps(self):
        df = pd.concat([_frame(2), _frame(2)])
        with pytest.raises(SchemaError, match="duplicado"):
            validate_ohlcv(df)

    def test_sorts_unsorted_index(self):
        out = validate_ohlcv(_frame().iloc[::-1])
        assert out.index.is_monotonic_increasing

    def test_converts_non_utc_to_utc(self):
        out = validate_ohlcv(_frame(tz="America/Sao_Paulo"))
        assert str(out.index.tz) == "UTC"


class TestMarketData:
    def test_roundtrip_csv(self, tmp_path):
        md = MarketData("WDO", "5m", _frame(), WDO, "test")
        path = md.to_csv(tmp_path / "x.csv")
        back = MarketData.from_csv(
            path, symbol="WDO", timeframe="5m", instrument=WDO
        )
        # check_freq=False: o indice lido do CSV nao carrega o atributo
        # freq do date_range original; os dados e o fuso sao o que importa.
        pd.testing.assert_frame_equal(md.df, back.df, check_freq=False)

    def test_local_view_converts_timezone(self):
        md = MarketData("WDO", "5m", _frame(), WDO, "test")
        local = md.local()
        assert str(local.index.tz) == "America/Sao_Paulo"
        # o DataFrame canonico segue em UTC
        assert str(md.df.index.tz) == "UTC"

    def test_slice_is_inclusive(self):
        md = MarketData("WDO", "5m", _frame(5), WDO, "test")
        cut = md.slice(start="2026-01-05 12:10", end="2026-01-05 12:15")
        assert len(cut) == 2

    def test_start_end(self):
        md = MarketData("WDO", "5m", _frame(3), WDO, "test")
        assert md.start == pd.Timestamp("2026-01-05 12:00", tz="UTC")
        assert md.end == pd.Timestamp("2026-01-05 12:10", tz="UTC")

    def test_len_and_repr(self):
        md = MarketData("WDO", "5m", _frame(4), WDO, "test")
        assert len(md) == 4
        assert "WDO" in repr(md) and "n=4" in repr(md)


class TestInstrumentSpec:
    def test_wdo_tick_value(self):
        # 0,5 ponto x R$ 10/ponto = R$ 5,00 por tick
        assert WDO.tick_value == pytest.approx(5.00)

    def test_win_tick_value(self):
        win = get_instrument("WIN")
        # 5 pontos x R$ 0,20/ponto = R$ 1,00 por tick
        assert win.tick_value == pytest.approx(1.00)

    def test_points_to_cash(self):
        assert WDO.points_to_cash(10, contracts=3) == pytest.approx(300.0)

    def test_vendor_symbol_lookup(self):
        assert WDO.vendor_symbol("mt5") == "WDO$"
        with pytest.raises(KeyError, match="nao tem simbolo mapeado"):
            WDO.vendor_symbol("yahoo")

    def test_proxies_are_flagged(self):
        usdbrl = get_instrument("USDBRL")
        assert usdbrl.is_proxy and usdbrl.proxy_of == "WDO"
        assert not WDO.is_proxy

    def test_equity_from_ticker(self):
        petr = get_instrument("PETR4.SA")
        assert petr.symbol == "PETR4"
        assert petr.vendor_symbol("yahoo") == "PETR4.SA"
        assert petr.session.open == dt.time(10, 0)

    def test_unknown_symbol_raises(self):
        with pytest.raises(KeyError, match="instrumento desconhecido"):
            get_instrument("XPTO")
