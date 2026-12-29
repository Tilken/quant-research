"""Adaptadores: Yahoo (offline + rede) e fallback gracioso do MT5."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from b3base.adapters import (
    AdapterChain,
    AdapterUnavailable,
    LookbackExceeded,
    MT5Adapter,
    MT5Config,
    SymbolNotSupported,
    TimeframeNotSupported,
    YahooAdapter,
    contract_symbol,
)
from b3base.adapters.mt5 import _normalize_mt5_rates, _strip_contract_suffix
from b3base.adapters.yahoo import YAHOO_MAX_LOOKBACK_DAYS, _normalize_yahoo_frame

SAMPLES = Path(__file__).resolve().parents[1] / "data" / "samples"


# ---------------------------------------------------------------- Yahoo offline
class TestYahooSymbols:
    def test_resolves_usdbrl(self):
        spec = YahooAdapter().resolve_instrument("USDBRL")
        assert spec.vendor_symbol("yahoo") == "USDBRL=X"
        assert spec.is_proxy

    def test_resolves_ibov(self):
        assert YahooAdapter().yahoo_ticker("IBOV") == "^BVSP"

    def test_resolves_sa_equity(self):
        assert YahooAdapter().yahoo_ticker("VALE3.SA") == "VALE3.SA"

    @pytest.mark.parametrize("symbol", ["WDO", "WIN", "DOL", "IND"])
    def test_b3_futures_rejected_with_pointer_to_proxy(self, symbol):
        with pytest.raises(SymbolNotSupported, match="nao publica o contrato futuro"):
            YahooAdapter().resolve_instrument(symbol)

    def test_unknown_symbol_rejected(self):
        with pytest.raises(SymbolNotSupported):
            YahooAdapter().resolve_instrument("XPTO")


class TestYahooLimits:
    """Os limites reais do Yahoo, aplicados antes de gastar a requisicao."""

    def test_documented_limits(self):
        assert YAHOO_MAX_LOOKBACK_DAYS["1m"] == 7
        assert YAHOO_MAX_LOOKBACK_DAYS["5m"] == 60
        assert YAHOO_MAX_LOOKBACK_DAYS["15m"] == 60
        assert YAHOO_MAX_LOOKBACK_DAYS["1h"] == 730
        assert YAHOO_MAX_LOOKBACK_DAYS["1d"] is None

    def test_max_lookback_timedelta(self):
        assert YahooAdapter().max_lookback("1h") == dt.timedelta(days=730)
        assert YahooAdapter().max_lookback("1d") is None

    def test_strict_mode_raises_on_excess(self):
        with pytest.raises(LookbackExceeded, match="60 dias"):
            YahooAdapter(strict_lookback=True)._resolve_period(
                YahooAdapter().supported_timeframes()[2],  # 5m
                "2020-01-01",
                None,
            )

    def test_permissive_mode_clamps_with_warning(self):
        adapter = YahooAdapter(strict_lookback=False)
        tf = next(t for t in adapter.supported_timeframes() if t.code == "5m")
        with pytest.warns(UserWarning, match="encurtado"):
            start, _, clamped = adapter._resolve_period(tf, "2020-01-01", None)
        assert clamped
        assert (pd.Timestamp.now("UTC").tz_localize(None) - start).days <= 60

    def test_daily_has_no_clamp(self):
        adapter = YahooAdapter()
        tf = next(t for t in adapter.supported_timeframes() if t.code == "1d")
        start, _, clamped = adapter._resolve_period(tf, "1990-01-01", None)
        assert not clamped
        assert start.year == 1990

    def test_unsupported_timeframe(self):
        with pytest.raises((TimeframeNotSupported, ValueError)):
            YahooAdapter().fetch("USDBRL", "3s")


class TestYahooNormalization:
    def _raw(self, tz=None):
        idx = pd.date_range("2026-01-05", periods=3, freq="D", tz=tz)
        cols = pd.MultiIndex.from_product(
            [["Open", "High", "Low", "Close", "Volume"], ["^BVSP"]],
            names=["Price", "Ticker"],
        )
        return pd.DataFrame(
            np.arange(15, dtype=float).reshape(3, 5), index=idx, columns=cols
        )

    def test_flattens_multiindex(self):
        out = _normalize_yahoo_frame(
            self._raw(), ticker="^BVSP", session_timezone="America/Sao_Paulo"
        )
        assert list(out.columns) == ["open", "high", "low", "close", "volume"]

    def test_daily_anchored_to_exchange_midnight(self):
        """A data da sessao nao pode deslocar ao converter de fuso.

        Regressao: ancorar em 00:00 UTC fazia 05/01 virar 04/01 em BRT e
        jogava a barra no pregao anterior.
        """
        out = _normalize_yahoo_frame(
            self._raw(), ticker="^BVSP", session_timezone="America/Sao_Paulo"
        )
        local = out.index.tz_convert("America/Sao_Paulo")
        assert [d.day for d in local] == [5, 6, 7]
        assert str(out.index.tz) == "UTC"

    def test_intraday_index_converted_to_utc(self):
        out = _normalize_yahoo_frame(
            self._raw(tz="America/Sao_Paulo"),
            ticker="^BVSP",
            session_timezone="America/Sao_Paulo",
        )
        assert str(out.index.tz) == "UTC"


# ------------------------------------------------------------------ Yahoo rede
@pytest.mark.network
class TestYahooLive:
    """Requer internet. Rode com: pytest -m network"""

    def test_usdbrl_daily(self):
        data = YahooAdapter().fetch("USDBRL", "1d", start="2024-01-01")
        assert len(data) > 200
        assert list(data.df.columns) == ["open", "high", "low", "close", "volume"]
        assert str(data.df.index.tz) == "UTC"
        assert data.is_proxy
        assert 1.0 < float(data.df["close"].iloc[-1]) < 20.0

    def test_ibov_daily(self):
        data = YahooAdapter().fetch("IBOV", "1d", start="2024-01-01")
        assert len(data) > 200
        assert float(data.df["close"].iloc[-1]) > 50_000

    def test_ohlc_coherent(self):
        df = YahooAdapter().fetch("USDBRL", "1d", start="2025-01-01").df
        assert (df["high"] >= df["low"]).all()
        assert (df["high"] >= df["close"]).all()
        assert (df["low"] <= df["open"]).all()


# ----------------------------------------------------------------- amostras
@pytest.mark.skipif(
    not (SAMPLES / "usdbrl_1d.csv").exists(),
    reason="amostras ausentes; rode examples/download_samples.py",
)
class TestSavedSamples:
    def test_usdbrl_sample_is_real_data(self):
        df = pd.read_csv(SAMPLES / "usdbrl_1d.csv", index_col=0, parse_dates=[0])
        assert len(df) > 5_000
        assert df.index.is_monotonic_increasing
        assert not df.index.duplicated().any()
        assert df["close"].between(1.0, 20.0).all()

    def test_ibov_sample_is_real_data(self):
        df = pd.read_csv(SAMPLES / "ibov_1d.csv", index_col=0, parse_dates=[0])
        assert len(df) > 6_000
        assert df["close"].min() > 1_000


# ------------------------------------------------------------------- MT5
class TestMT5Scaffold:
    def test_never_raises_when_unavailable(self):
        adapter = MT5Adapter()
        assert adapter.is_available() in (True, False)

    def test_health_lists_requirements(self):
        adapter = MT5Adapter()
        health = adapter.health()
        if not health.available:
            assert health.requirements
            joined = " ".join(health.requirements).lower()
            assert "metatrader" in joined
            assert "market watch" in joined

    def test_fetch_raises_actionable_error(self):
        adapter = MT5Adapter()
        if adapter.is_available():
            pytest.skip("MT5 conectado neste ambiente")
        with pytest.raises(AdapterUnavailable, match="nao conectado"):
            adapter.fetch("WDO", "5m")

    def test_resolves_wdo_to_contract_not_proxy(self):
        spec = MT5Adapter().resolve_instrument("WDO")
        assert spec.symbol == "WDO" and not spec.is_proxy

    def test_rejects_proxy_symbols(self):
        with pytest.raises(SymbolNotSupported, match="proxy"):
            MT5Adapter().resolve_instrument("USDBRL")

    def test_broker_symbol_continuous(self):
        assert MT5Adapter().broker_symbol("WDO") == "WDO$"
        assert MT5Adapter().broker_symbol("WIN") == "WIN$"

    def test_broker_symbol_passes_through_expiry(self):
        assert MT5Adapter().broker_symbol("WDOZ26") == "WDOZ26"

    def test_symbol_overrides(self):
        adapter = MT5Adapter(symbol_overrides={"WDO": "WDO$N"})
        assert adapter.broker_symbol("WDO") == "WDO$N"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("WDO", "WDO"), ("WDO$", "WDO"), ("WDOZ26", "WDO"), ("WINQ25", "WIN")],
    )
    def test_strip_contract_suffix(self, raw, expected):
        assert _strip_contract_suffix(raw) == expected

    def test_contract_symbol_builder(self):
        assert contract_symbol("WDO", 2026, 12) == "WDOZ26"
        assert contract_symbol("WIN", 2026, 10) == "WINV26"

    def test_win_rejects_odd_expiry_month(self):
        # WIN so vence em meses pares
        with pytest.raises(ValueError, match="nao vence no mes"):
            contract_symbol("WIN", 2026, 9)

    def test_config_hides_password_in_repr(self):
        cfg = MT5Config(login=123, password="segredo", server="XP-Demo")
        assert "segredo" not in repr(cfg)
        assert "***" in repr(cfg)

    def test_config_from_env(self, monkeypatch):
        monkeypatch.setenv("B3BASE_MT5_LOGIN", "555")
        monkeypatch.setenv("B3BASE_MT5_PASSWORD", "pw")
        monkeypatch.setenv("B3BASE_MT5_SERVER", "Clear-Demo")
        cfg = MT5Config.from_env()
        assert cfg.login == 555 and cfg.has_credentials

    def test_normalize_rates_prefers_real_volume(self):
        rates = np.array(
            [(1_767_000_000, 5000.0, 5010.0, 4990.0, 5005.0, 100, 2, 4_000)],
            dtype=[
                ("time", "<i8"), ("open", "<f8"), ("high", "<f8"),
                ("low", "<f8"), ("close", "<f8"), ("tick_volume", "<u8"),
                ("spread", "<i4"), ("real_volume", "<u8"),
            ],
        )
        out = _normalize_mt5_rates(rates)
        assert list(out.columns) == ["open", "high", "low", "close", "volume"]
        assert str(out.index.tz) == "UTC"
        assert out["volume"].iloc[0] == 4_000

    def test_normalize_rates_falls_back_to_tick_volume(self):
        rates = np.array(
            [(1_767_000_000, 5000.0, 5010.0, 4990.0, 5005.0, 100, 2, 0)],
            dtype=[
                ("time", "<i8"), ("open", "<f8"), ("high", "<f8"),
                ("low", "<f8"), ("close", "<f8"), ("tick_volume", "<u8"),
                ("spread", "<i4"), ("real_volume", "<u8"),
            ],
        )
        assert _normalize_mt5_rates(rates)["volume"].iloc[0] == 100


class TestAdapterChain:
    def test_falls_back_to_yahoo_when_mt5_down(self):
        chain = AdapterChain([MT5Adapter(), YahooAdapter()])
        if chain.adapters[0].is_available():
            pytest.skip("MT5 conectado neste ambiente")
        picked = chain.pick("USDBRL", "1d")
        assert picked.name == "yahoo"

    def test_health_reports_each_member(self):
        chain = AdapterChain([MT5Adapter(), YahooAdapter()])
        assert "yahoo=" in chain.health().detail
        assert "mt5=" in chain.health().detail

    def test_raises_when_nothing_serves_symbol(self):
        chain = AdapterChain([MT5Adapter()])
        if chain.adapters[0].is_available():
            pytest.skip("MT5 conectado neste ambiente")
        with pytest.raises(AdapterUnavailable, match="nenhum adaptador"):
            chain.pick("USDBRL", "1d")

    def test_empty_chain_rejected(self):
        with pytest.raises(ValueError):
            AdapterChain([])
