"""Emenda de contratos individuais: vencimentos, rolagem, ajuste e download via MT5."""

from __future__ import annotations

import datetime as dt
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("b3base")

from b3base.adapters import MT5Adapter  # noqa: E402
from b3base.calendars import B3HolidayCalendar  # noqa: E402

from quant_core.b3 import cli, load_research_bars, simulate_day_trade  # noqa: E402
from quant_core.b3.contracts import contract_expiry, splice_contracts  # noqa: E402

BRT = "America/Sao_Paulo"
CAL = B3HolidayCalendar()
WIN_CODES = ("WINZ22", "WING23", "WINJ23", "WINM23")


@pytest.mark.parametrize(
    "code,expected",
    [
        ("WINZ22", "2022-12-14"),
        ("WING23", "2023-02-15"),
        ("WINJ23", "2023-04-12"),
        ("WING24", "2024-02-14"),  # quarta-feira de cinzas: ha pregao, a partir das 13h
        ("WINV25", "2025-10-15"),
        ("WINZ26", "2026-12-16"),
        ("WDOF23", "2023-01-02"),
        ("WDOK23", "2023-05-02"),
        ("WDOV23", "2023-10-02"),
        ("WDOF27", "2027-01-04"),
    ],
)
def test_expiry_calendar(code, expected):
    assert contract_expiry(code) == dt.date.fromisoformat(expected)


def test_invalid_contract_codes_are_refused():
    for bad in ("WINF23", "WIN$", "WINZ2", "PETR4"):
        with pytest.raises(ValueError):
            contract_expiry(bad)


def _market(codes=WIN_CODES, start="2022-08-15", end="2023-05-31", freq="5min"):
    """Contratos do mesmo indice, cada um com seu premio fixo e a liquidez que troca
    de vencimento 2 pregoes antes do vencimento."""
    days = CAL.trading_days(dt.date.fromisoformat(start), dt.date.fromisoformat(end))
    idx = pd.DatetimeIndex(np.concatenate([pd.date_range(f"{d} 09:00", f"{d} 18:20", freq=freq) for d in days]))
    rng = np.random.default_rng(4)
    spot_close = 110_000 + 5.0 * np.cumsum(rng.integers(-12, 13, len(idx)))
    spot_open = np.concatenate(([110_000.0], spot_close[:-1]))
    dates = pd.Index(idx.date)
    out, moves = {}, {}
    for k, code in enumerate(codes):
        expiry = contract_expiry(code)
        moves[code] = max(d for d in days if d < CAL.previous_trading_day(expiry))
        prior = moves.get(codes[k - 1], dt.date.min) if k else dt.date.min
        liquid = (dates >= prior) & (dates < moves[code])
        premium = 1_500.0 * k
        df = pd.DataFrame(
            {
                "open": spot_open + premium,
                "high": np.maximum(spot_open, spot_close) + premium + 10,
                "low": np.minimum(spot_open, spot_close) + premium - 10,
                "close": spot_close + premium,
                "volume": np.where(liquid, 900.0, 40.0),
            },
            index=idx,
        )
        out[code] = df[(dates <= expiry) & (dates >= expiry - dt.timedelta(days=130))]
    return out, moves


def test_splice_rolls_one_session_after_liquidity_moves():
    raw, moves = _market()
    series, everything, report = splice_contracts(raw, "WIN")
    local = pd.Series(series["contract"].to_numpy(), index=series.index.tz_convert(BRT).date)
    by_day = local.groupby(level=0).agg(["nunique", "first"])

    assert (by_day["nunique"] == 1).all()
    # ate o vencimento de WINV22 (13/10, por causa do feriado) o contrato principal
    # nao foi baixado, entao esses pregoes ficam de fora
    assert by_day.index[0] == contract_expiry("WINV22") == dt.date(2022, 10, 13)
    assert list(dict.fromkeys(by_day["first"])) == list(WIN_CODES)
    for old, new in zip(WIN_CODES, WIN_CODES[1:]):
        first_new = by_day.index[by_day["first"] == new][0]
        # a liquidez troca em moves[old]; so da para saber no pregao seguinte
        assert first_new == CAL.next_trading_day(moves[old])
        assert first_new <= contract_expiry(old)
    assert [r.split()[-1] for r in report.rolls] == ["+1500"] * 3
    assert report.missing_sessions == [] and report.source_tz == BRT
    assert set(everything["contract"]) == set(WIN_CODES)


def test_never_trades_a_contract_on_its_expiry_day_even_if_it_is_the_most_liquid():
    raw, _ = _market()
    for k, code in enumerate(WIN_CODES):  # o mais antigo e sempre o mais liquido, ate o fim
        raw[code]["volume"] = 900.0 - 100.0 * k
    series, _, _ = splice_contracts(raw, "WIN")
    days = series.index.tz_convert(BRT).date
    for code in WIN_CODES[:-1]:
        used = days[series["contract"] == code]
        assert used.max() == CAL.previous_trading_day(contract_expiry(code))


def test_missing_contract_leaves_a_reported_hole_not_an_illiquid_series():
    raw, _ = _market()
    del raw["WING23"]
    series, _, report = splice_contracts(raw, "WIN")
    days = pd.Index(series.index.tz_convert(BRT).date)
    hole = (days >= contract_expiry("WINZ22")) & (days < contract_expiry("WING23"))
    assert not hole.any()
    assert len(report.missing_sessions) > 30


def test_roll_adjustment_is_causal_and_does_not_change_day_trade_pnl(tmp_path):
    raw, _ = _market()
    series, _, _ = splice_contracts(raw, "WIN")
    series.to_parquet(tmp_path / "WIN.parquet")
    real = load_research_bars("WIN", "5m", store=tmp_path, adjust_rolls=False)
    adj = load_research_bars("WIN", "5m", store=tmp_path)

    # ajustada, a serie e o indice que gerou os contratos: sem salto de 1.500 pontos
    spot = raw["WINZ22"].tz_localize(BRT).tz_convert("UTC")["close"]
    both = adj.index.intersection(spot.index)
    pd.testing.assert_series_equal(adj.loc[both, "close"], spot.loc[both], check_freq=False, check_names=False, check_index_type=False)
    assert real["close"].diff().abs().max() > 1_400 > adj["close"].diff().abs().max()

    # causal: cortar o futuro nao muda o passado
    cut = {k: v[v.index < "2023-02-01"] for k, v in raw.items()}
    early, _, _ = splice_contracts({k: v for k, v in cut.items() if len(v)}, "WIN")
    pd.testing.assert_frame_equal(early, series.loc[: early.index[-1]], check_freq=False)

    pos = pd.Series(np.random.default_rng(0).choice([-1.0, 0.0, 1.0], len(adj)), index=adj.index)
    a = simulate_day_trade(real, pos, "5m", symbol="WIN")
    b = simulate_day_trade(adj, pos, "5m", symbol="WIN")
    assert a.net_pnl_brl == pytest.approx(b.net_pnl_brl, abs=1e-6)


def test_wdo_leaves_the_contract_before_its_ptax_day():
    """No ultimo dia de negociacao o contrato que vence trava na PTAX; o novo segue o mercado."""
    codes = ("WDOH26", "WDOJ26", "WDOK26", "WDOM26")
    days = CAL.trading_days(dt.date(2026, 2, 2), dt.date(2026, 5, 22))
    idx = pd.DatetimeIndex(np.concatenate([pd.date_range(f"{d} 09:00", f"{d} 18:20", freq="1min") for d in days]))
    dates = pd.Index(idx.date)
    spot = 5_400 + 0.5 * np.cumsum(np.random.default_rng(8).integers(-4, 5, len(idx)))
    raw, last_trading = {}, {}
    for k, code in enumerate(codes):
        expiry = contract_expiry(code)
        last_trading[code] = CAL.previous_trading_day(expiry)
        price = spot + 40.0 * k
        pinned = (dates == last_trading[code]) & (idx.hour >= 13)
        if pinned.any():
            price = np.where(pinned, spot[pinned.argmax()], price)
        volume = np.where(pinned, 5.0, 900.0 - 100.0 * k)  # o mais antigo lidera ate travar
        df = pd.DataFrame({c: price for c in ("open", "high", "low", "close")}, index=idx).assign(volume=volume)
        raw[code] = df[(dates < expiry) & (dates >= expiry - dt.timedelta(days=75))]

    series, _, report = splice_contracts(raw, "WDO")
    used = pd.Series(series.index.tz_convert(BRT).date, index=series["contract"].to_numpy())
    for code in codes[:-1]:
        assert used[code].max() == CAL.previous_trading_day(last_trading[code])
    assert [r.split()[-1] for r in report.rolls] == ["+40"] * 3
    adjusted = series["close"] - series["roll_offset"]
    assert np.allclose(adjusted, spot[: len(adjusted)])
    assert report.missing_sessions == [] and report.short_sessions == []


class _FakeMT5:
    """Servidor sem serie continua (so vencimentos), que entrega o historico aos poucos e
    recusa pedidos maiores que o "Max. barras no grafico", como o terminal real."""

    TIMEFRAME_M1 = 1

    def __init__(self, contracts: dict[str, pd.DataFrame]) -> None:
        self.data = contracts
        self.calls: dict[str, int] = {}
        self.hidden: list[str] = []

    def initialize(self, **_):
        return True

    def shutdown(self):
        return None

    def terminal_info(self):
        return SimpleNamespace(maxbars=100_000)

    def last_error(self):
        return (-2, "Terminal: Invalid params")

    def symbols_get(self, group):
        assert group == "WIN*"
        names = [*self.data, "WINZ22G23", "WINFUT", "WING23C110000"]
        return tuple(SimpleNamespace(name=n, visible=(n == "WINM23")) for n in names)

    def symbol_select(self, name, enable):
        if not enable:
            self.hidden.append(name)
        return name in self.data

    def copy_rates_range(self, name, _tf, start, end):
        if (end - start).total_seconds() / 60 > 100_000:
            return None
        return self._records(self.data[name].loc[start:end])

    def copy_rates_from_pos(self, name, _tf, pos, count):
        if count > 100_000:
            return None
        if pos == 0:
            self.calls[name] = self.calls.get(name, 0) + 1
        k = self.calls[name]
        df = self.data[name]
        if k == 1:
            return None  # primeira chamada: o terminal ainda esta baixando
        if k == 2:
            df = df.iloc[len(df) // 2 :]
        return self._records(df.iloc[max(len(df) - pos - count, 0) : max(len(df) - pos, 0)])

    @staticmethod
    def _records(df):
        rec = np.zeros(len(df), dtype=[("time", "<i8"), *((c, "<f8") for c in ("open", "high", "low", "close")), ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")])
        rec["time"] = df.index.as_unit("s").asi8
        for c in ("open", "high", "low", "close"):
            rec[c] = df[c]
        rec["tick_volume"], rec["real_volume"] = 1, df["volume"]
        return rec


def test_sync_mt5_downloads_and_splices_contracts(tmp_path, monkeypatch, capsys):
    raw, _ = _market()
    fake = _FakeMT5(raw)
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    monkeypatch.setattr(cli.time, "sleep", lambda _s: None)
    args = ["sync-mt5", "--symbol", "WIN", "--start", "2021-01-01", "--store", str(tmp_path)]
    assert cli.main(args) == 0

    out = capsys.readouterr().out
    assert "rolagens             3" in out and "WINZ22->WING23 +1500" in out
    expected, _, _ = splice_contracts(raw, "WIN")
    got = pd.read_parquet(tmp_path / "WIN.parquet")
    pd.testing.assert_frame_equal(got, expected, check_freq=False, check_index_type=False, check_dtype=False)
    assert (tmp_path / "WIN_contratos.parquet").exists()
    assert sorted(fake.hidden) == ["WING23", "WINJ23", "WINZ22"]  # WINM23 ja estava visivel
    assert cli.main(args) == 1  # nao sobrescreve sem --force


def test_adapter_pages_long_histories_without_gaps(monkeypatch):
    raw, _ = _market(codes=("WINZ22",), freq="1min")
    want = raw["WINZ22"]
    assert len(want) > 40_000
    fake = _FakeMT5(raw)
    fake.calls["WINZ22"] = 2  # historico ja baixado
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    adapter = MT5Adapter()
    got = adapter.fetch("WINZ22", "1m", limit=100_000).df
    pd.testing.assert_index_equal(got.index.tz_localize(None), want.index, exact=False, check_names=False)
    assert (got["close"].to_numpy() == want["close"].to_numpy()).all()
    assert len(adapter.fetch("WINZ22", "1m", limit=12_345).df) == 12_345


def test_sync_mt5_reports_why_the_terminal_returned_nothing(tmp_path, monkeypatch, capsys):
    raw, _ = _market()
    fake = _FakeMT5(raw)
    fake.copy_rates_from_pos = lambda *_a: None
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    monkeypatch.setattr(cli.time, "sleep", lambda _s: None)
    assert cli.main(["sync-mt5", "--symbol", "WIN", "--start", "2021-01-01", "--store", str(tmp_path)]) == 1
    assert "[-2] Terminal: Invalid params" in capsys.readouterr().err


def test_adapter_lists_only_plain_contracts(monkeypatch):
    raw, _ = _market()
    monkeypatch.setitem(sys.modules, "MetaTrader5", _FakeMT5(raw))
    assert sorted(MT5Adapter().contracts("WIN")) == sorted(WIN_CODES)
