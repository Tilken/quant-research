"""B3 (Fase 2): simulador day trade, pipeline com MarketProfile e importacao de dados."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("b3base")

from b3base.adapters import NoDataReturned  # noqa: E402
from b3base.calendars import B3HolidayCalendar  # noqa: E402
from b3base.costs import BROKER_TIPICO, apply_costs_and_tax, breakeven_points  # noqa: E402
from b3base.instruments import get_instrument  # noqa: E402

from quant_core.b3 import (  # noqa: E402
    B3Account,
    B3DataError,
    B3DayTradeProfile,
    load_price_csv,
    load_research_bars,
    prepare_bars,
    resample_bars,
    save_bars,
    simulate_day_trade,
)
from quant_core.b3.cli import fetch_mt5_history, main  # noqa: E402
from quant_core.domain import StrategyKind, StrategyMeta  # noqa: E402
from quant_core.strategies.base_helpers import shift_and_clip  # noqa: E402
from quant_core.validation import (  # noqa: E402
    ValidationPolicy,
    check_signal_causality,
    check_signal_lag,
    validate_strategy,
)

BRT = "America/Sao_Paulo"


def _index(days: list[dt.date], freq: str = "5min", start: str = "09:00", end: str = "18:20") -> pd.DatetimeIndex:
    parts = [pd.date_range(f"{d} {start}", f"{d} {end}", freq=freq, tz=BRT) for d in days]
    idx = parts[0].append(parts[1:]) if len(parts) > 1 else parts[0]
    return pd.DatetimeIndex(idx.tz_convert("UTC"), name="timestamp")


def _days(start: str, end: str) -> list[dt.date]:
    return B3HolidayCalendar().trading_days(dt.date.fromisoformat(start), dt.date.fromisoformat(end))


def _bars(index: pd.DatetimeIndex, close: np.ndarray, open_: np.ndarray | None = None) -> pd.DataFrame:
    close = np.asarray(close, dtype=np.float64)
    if open_ is None:
        open_ = np.concatenate(([close[0]], close[:-1]))
    open_ = np.asarray(open_, dtype=np.float64)
    return pd.DataFrame(
        {
            "open": open_,
            "high": np.maximum(open_, close) + 10.0,
            "low": np.minimum(open_, close) - 10.0,
            "close": close,
            "volume": 1_000.0,
        },
        index=index,
    )


def _random_win(days: list[dt.date], seed: int = 1, vol: float = 60.0) -> pd.DataFrame:
    idx = _index(days)
    steps = np.random.default_rng(seed).normal(0.0, vol, len(idx))
    return _bars(idx, 130_000.0 + np.round(np.cumsum(steps) / 5.0) * 5.0)


# ------------------------------------------------------------------ simulador


def test_single_win_trade_matches_hand_calculation():
    idx = _index([dt.date(2024, 3, 4)])[:5]
    df = _bars(idx, close=[100_100, 100_200, 100_350, 100_300, 100_250], open_=[100_000, 100_100, 100_200, 100_350, 100_300])
    pos = pd.Series([0.0, 1.0, 1.0, 0.0, 0.0], index=idx)
    res = simulate_day_trade(df, pos, "5m", symbol="WIN", collect_trades=True)
    # compra na abertura do 2o candle (100.100), vende na abertura do 4o (100.350)
    assert res.gross_pnl_brl == pytest.approx(250 * 0.20)
    be = breakeven_points(get_instrument("WIN"), config=BROKER_TIPICO)
    assert res.costs_brl == pytest.approx(be["total_cost_brl"]) == pytest.approx(3.55)
    assert res.net_pnl_brl == pytest.approx(46.45)
    assert (res.n_trades, res.n_forced_exits, res.contracts_traded) == (1, 0, 2)
    assert (res.trades[0].entry_price, res.trades[0].exit_price) == (100_100, 100_350)


def test_overnight_gap_never_becomes_pnl_and_every_session_ends_flat():
    days = _days("2024-03-04", "2024-03-08")
    idx = _index(days)
    per_day = len(idx) // len(days)
    flat = np.repeat(100_000.0 + 3_000.0 * np.arange(len(days)), per_day)  # so ha gap
    df = _bars(idx, close=flat, open_=flat)
    res = simulate_day_trade(df, pd.Series(1.0, index=idx), "5m", symbol="WIN")
    assert res.gross_pnl_brl == 0.0
    assert res.n_trades == len(days)
    assert res.n_bars == len(days)
    assert res.net_pnl_brl == pytest.approx(-3.55 * len(days))


def test_flatten_time_and_forced_exit_when_data_ends_early():
    day = [dt.date(2024, 3, 4)]
    full = _index(day)
    df = _bars(full, 100_000.0 + 5.0 * np.arange(len(full)))
    res = simulate_day_trade(df, pd.Series(1.0, index=full), "5m", symbol="WIN", collect_trades=True)
    assert res.n_forced_exits == 0
    assert pd.Timestamp(res.trades[0].exit_time).tz_convert(BRT).time() == dt.time(17, 45)

    cut = _index(day, end="15:00")
    df = _bars(cut, 100_000.0 + 5.0 * np.arange(len(cut)))
    res = simulate_day_trade(df, pd.Series(1.0, index=cut), "5m", symbol="WIN", collect_trades=True)
    assert res.n_forced_exits == 1
    assert res.trades[0].exit_price == df["close"].iloc[-1]


@pytest.mark.parametrize("symbol,price", [("WIN", 130_000.0), ("WDO", 5_000.0)])
def test_ledger_matches_b3base_trade_by_trade_accounting(symbol: str, price: float):
    """Duas contabilidades independentes: vetorizada aqui, trade a trade no B3Base."""
    idx = _index(_days("2024-01-02", "2024-06-28"))
    rng = np.random.default_rng(3)
    tick = get_instrument(symbol).tick_size
    close = price + np.round(np.cumsum(rng.normal(0, price * 4e-4, len(idx))) / tick) * tick
    gap = np.round(rng.normal(0, price * 1e-4, len(idx)) / tick) * tick
    df = _bars(idx, close, np.concatenate(([price], close[:-1])) + gap)
    pos = pd.Series(np.repeat(rng.choice([-1, -0.67, -0.34, 0, 0.34, 0.67, 1], len(idx) // 7 + 1), 7)[: len(idx)], index=idx)
    account = B3Account(capital_brl=1e7, max_contracts=3)
    res = simulate_day_trade(df, pos, "5m", symbol=symbol, account=account, collect_trades=True)
    ref = apply_costs_and_tax(res.lots, broker=account.broker)

    assert len(res.lots) > 1_000
    assert ref.trades["is_day_trade"].all()
    assert res.gross_pnl_brl == pytest.approx(ref.gross_pnl, abs=1e-6)
    assert res.costs_brl == pytest.approx(ref.total_costs, abs=1e-6)
    assert res.net_pnl_brl == pytest.approx(ref.net_before_tax, abs=1e-6)
    assert res.tax_brl == pytest.approx(ref.total_tax, abs=1e-6)
    assert sum(t.net_return_pct for t in res.trades) / 100 * 1e7 == pytest.approx(res.net_pnl_brl, abs=1e-4)
    assert res.bar_returns.sum() * 1e7 == pytest.approx(res.net_pnl_brl, abs=1e-6)


def test_tax_is_charged_only_on_profit_after_loss_offset():
    days = [dt.date(2024, 1, 10), dt.date(2024, 2, 7), dt.date(2024, 3, 6)]
    idx = _index(days, end="09:10")  # 3 candles por dia
    moves = {0: -1_000.0, 1: 3_000.0, 2: -500.0}
    open_, close = [], []
    for k in range(3):
        base = 100_000.0
        open_ += [base, base, base + moves[k]]
        close += [base, base + moves[k], base + moves[k]]
    res = simulate_day_trade(
        _bars(idx, close, open_), pd.Series([0, 1, 0] * 3, index=idx, dtype=float), "5m", symbol="WIN"
    )
    jan, feb = -200 - 3.55, 600 - 3.55
    assert res.tax_brl == pytest.approx(0.20 * (feb + jan), abs=0.01)
    assert res.net_after_tax_brl == pytest.approx(res.net_pnl_brl - res.tax_brl)


def test_stress_scales_costs_and_ruin_stops_the_account():
    df = _random_win(_days("2024-01-02", "2024-03-28"))
    pos = pd.Series(np.tile([1.0, 1.0, -1.0, 0.0], len(df) // 4 + 1)[: len(df)], index=df.index)
    big = B3Account(capital_brl=1e6)
    a = simulate_day_trade(df, pos, "5m", symbol="WIN", account=big)
    b = simulate_day_trade(df, pos, "5m", symbol="WIN", account=big, stress_multiplier=2.0)
    assert b.costs_brl == pytest.approx(2 * a.costs_brl)
    assert b.gross_pnl_brl == pytest.approx(a.gross_pnl_brl)

    small = B3Account(capital_brl=500.0)
    broke = simulate_day_trade(df, pos, "5m", symbol="WIN", account=small, collect_trades=True)
    assert broke.liquidated
    assert broke.equity.iloc[-1] == 0.0
    assert broke.n_trades < a.n_trades
    worst_day = simulate_day_trade(df, pos, "5m", symbol="WIN", account=big).bar_returns.min() * 1e6
    assert -500.0 + worst_day <= broke.net_pnl_brl <= -500.0  # para no pregao em que quebrou
    ref = apply_costs_and_tax(broke.lots, broker=small.broker)
    assert broke.net_pnl_brl == pytest.approx(ref.net_before_tax, abs=1e-6)


def test_simulator_refuses_proxies_and_daily_bars():
    df = _random_win(_days("2024-03-04", "2024-03-08"))
    pos = pd.Series(0.0, index=df.index)
    with pytest.raises(ValueError, match="proxy"):
        simulate_day_trade(df, pos, "5m", symbol="IBOV")
    with pytest.raises(ValueError, match="intradiario"):
        simulate_day_trade(df, pos, "1d", symbol="WIN")


# ------------------------------------------------------------------- pipeline


class _Momentum:
    """Segue o candle anterior quando ele passa de ``threshold`` pontos."""

    def __init__(self, lagged: bool = True) -> None:
        self.lagged = lagged
        self.meta = StrategyMeta(
            name="toy_momentum",
            family="toy",
            kind=StrategyKind.DIRECTIONAL,
            hypothesis="teste do motor",
            free_params=("threshold",),
        )

    def param_space(self):
        return {"threshold": [90.0, 100.0, 110.0]}

    def generate_signals(self, data, params):
        move = (data["close"] - data["open"]).to_numpy()
        raw = np.where(np.abs(move) >= params["threshold"], np.sign(move), 0.0)
        return shift_and_clip(raw, data.index) if self.lagged else pd.Series(raw, index=data.index)


def _with_planted_momentum(df: pd.DataFrame, points: float) -> pd.DataFrame:
    """Depois de um candle de 100+ pontos, o seguinte anda ``points`` no mesmo sentido."""
    move = (df["close"] - df["open"]).to_numpy()
    drift = np.zeros(len(df))
    drift[1:] = np.where(np.abs(move[:-1]) >= 100.0, np.sign(move[:-1]) * points, 0.0)
    shift = np.cumsum(drift)
    return _bars(df.index, df["close"].to_numpy() + shift, df["open"].to_numpy() + shift - drift)


def _validate(df: pd.DataFrame, strategy: _Momentum):
    return validate_strategy(
        strategy,
        df,
        "5m",
        symbol="WIN",
        market=B3DayTradeProfile("WIN", B3Account(capital_brl=10_000.0)),
        policy=ValidationPolicy.from_yaml(),
        n_bootstrap=200,
    )


def test_pipeline_finds_planted_edge_and_rejects_noise():
    noise = _random_win(_days("2022-01-03", "2024-06-28"), seed=11)
    rep = _validate(noise, _Momentum())
    assert not rep.passed and not rep.passed_alpha
    assert not rep.gates["cost_stress"]

    rep = _validate(_with_planted_momentum(noise, 40.0), _Momentum())
    assert rep.passed, rep.rejection_reasons
    assert len(rep.oos_bar_returns) < 300  # um retorno por pregao, nao por candle
    assert rep.best_sim.net_after_tax_brl < rep.best_sim.net_pnl_brl < rep.best_sim.gross_pnl_brl


def test_same_bar_leak_passes_truncation_but_not_the_lag_check():
    df = _random_win(_days("2022-01-03", "2022-12-29"), seed=5)
    leaky, params = _Momentum(lagged=False), {"threshold": 100.0}
    assert check_signal_causality(leaky.generate_signals, df, params).is_causal
    assert not check_signal_lag(leaky.generate_signals, df, params).is_causal
    assert check_signal_lag(_Momentum().generate_signals, df, params).is_causal

    rep = _validate(df, leaky)
    assert not rep.passed
    assert rep.gates == {"max_free_params": True, "causality": False}


# ---------------------------------------------------------------------- dados


def _write_mt5_bars(path, df: pd.DataFrame, tz: str = BRT) -> None:
    t = df.index.tz_convert(tz)
    out = pd.DataFrame(
        {
            "<DATE>": t.strftime("%Y.%m.%d"),
            "<TIME>": t.strftime("%H:%M:%S"),
            "<OPEN>": df["open"].to_numpy(),
            "<HIGH>": df["high"].to_numpy(),
            "<LOW>": df["low"].to_numpy(),
            "<CLOSE>": df["close"].to_numpy(),
            "<TICKVOL>": 7,
            "<VOL>": df["volume"].to_numpy().astype(int),
            "<SPREAD>": 5,
        }
    )
    out.to_csv(path, sep="\t", index=False)


@pytest.mark.parametrize("tz", [BRT, "UTC", "Etc/GMT-3"])
def test_mt5_bar_export_roundtrip_detects_server_timezone(tmp_path, tz):
    df = _random_win(_days("2024-03-01", "2024-03-28"))
    _write_mt5_bars(tmp_path / "win.csv", df, tz)
    got, report = prepare_bars(load_price_csv(tmp_path / "win.csv"), "WIN")
    pd.testing.assert_frame_equal(got, df, check_freq=False, check_index_type=False)
    assert (report.source_tz, report.timeframe) == (tz, "5m")
    assert report.missing_sessions == [] and report.dropped_out_of_session == 0


def test_pre_2019_daylight_saving_is_converted(tmp_path):
    df = _random_win([dt.date(2018, 12, 3), dt.date(2018, 12, 4)])
    _write_mt5_bars(tmp_path / "win.csv", df)
    got, _ = prepare_bars(load_price_csv(tmp_path / "win.csv"), "WIN")
    assert got.index[0] == pd.Timestamp("2018-12-03 11:00", tz="UTC")  # UTC-2 no verao


def test_other_csv_dialects(tmp_path):
    df = _random_win([dt.date(2024, 3, 4), dt.date(2024, 3, 5)])
    t = df.index.tz_convert(BRT)

    body = df.reset_index(drop=True)
    sqx = pd.concat([pd.Series(t.strftime("%Y%m%d")), pd.Series(t.strftime("%H:%M")), body], axis=1)
    sqx.to_csv(tmp_path / "sqx.csv", index=False, header=False)

    br = body.copy()
    br.insert(0, "Data", t.strftime("%d/%m/%Y %H:%M"))
    br.columns = ["Date", "Open", "High", "Low", "Close", "Volume"]
    br.to_csv(tmp_path / "br.csv", index=False, sep=";", decimal=",")

    py = body.drop(columns="volume").assign(tick_volume=3, spread=5, real_volume=1_000)
    py.insert(0, "time", t.tz_localize(None).as_unit("s").asi8)
    py.to_csv(tmp_path / "py.csv", index=False)

    for name in ("sqx.csv", "br.csv", "py.csv"):
        got, _ = prepare_bars(load_price_csv(tmp_path / name), "WIN")
        pd.testing.assert_frame_equal(got, df, check_freq=False, check_index_type=False, obj=name)


def _ticks(day: str = "2024-03-04") -> pd.DataFrame:
    rng = np.random.default_rng(0)
    t0 = pd.Timestamp(f"{day} 09:00")
    ms = np.sort(rng.integers(0, 60 * 60_000, 6_000))
    ms[0] = 0
    last = 5_000 + 0.5 * np.cumsum(rng.integers(-1, 2, len(ms)))
    trade = rng.random(len(ms)) < 0.4
    trade[0] = True
    return pd.DataFrame({"t": t0 + pd.to_timedelta(ms, unit="ms"), "last": last, "qty": rng.integers(1, 9, len(ms)), "trade": trade})


def _expected_minutes(ticks: pd.DataFrame) -> pd.DataFrame:
    tr = ticks[ticks["trade"]].set_index("t")
    g = tr.groupby(tr.index.floor("min"))
    out = g["last"].agg(open="first", high="max", low="min", close="last")
    out["volume"] = g["qty"].sum().astype(float)
    return out


def test_tick_files_become_minutes_regardless_of_chunk_size(tmp_path):
    ticks = _ticks()
    expected = _expected_minutes(ticks)

    # exportacao do terminal: LAST e VOLUME em branco quando nao houve negocio
    term = pd.DataFrame(
        {
            "<DATE>": ticks["t"].dt.strftime("%Y.%m.%d"),
            "<TIME>": ticks["t"].dt.strftime("%H:%M:%S.%f").str[:-3],
            "<BID>": ticks["last"] - 0.5,
            "<ASK>": ticks["last"] + 0.5,
            "<LAST>": ticks["last"].where(ticks["trade"]),
            "<VOLUME>": ticks["qty"].where(ticks["trade"]),
            "<FLAGS>": np.where(ticks["trade"], 88, 6),
        }
    )
    term.to_csv(tmp_path / "term.csv", sep="\t", index=False)

    # pacote Python: toda linha repete o ultimo negocio; so as flags dizem o que mudou
    ms = ticks["t"].astype("datetime64[ms]").astype("int64")
    py = pd.DataFrame(
        {
            "time": ms // 1000,
            "bid": ticks["last"] - 0.5,
            "ask": ticks["last"] + 0.5,
            "last": ticks["last"].where(ticks["trade"]).ffill(),
            "volume": 0,
            "time_msc": ms,
            "flags": np.where(ticks["trade"], 88, 6),
            "volume_real": ticks["qty"].where(ticks["trade"]).ffill(),
        }
    )
    py.to_csv(tmp_path / "py.csv", index=False)

    for name in ("term.csv", "py.csv"):
        for chunk in (137, 1_000_000):
            got = load_price_csv(tmp_path / name, chunksize=chunk)
            pd.testing.assert_frame_equal(got, expected, check_names=False, check_freq=False, check_index_type=False, obj=f"{name}/{chunk}")

    quotes = term.drop(columns=["<LAST>", "<VOLUME>", "<FLAGS>"])
    quotes.to_csv(tmp_path / "ba.csv", sep="\t", index=False)
    with pytest.raises(B3DataError, match="mid"):
        load_price_csv(tmp_path / "ba.csv")
    assert len(load_price_csv(tmp_path / "ba.csv", tick_price="mid")) == 60


def test_import_refuses_daily_bars_and_unknown_timezones(tmp_path):
    days = pd.bdate_range("2023-01-02", periods=80)
    daily = pd.DataFrame({"time": days, "open": 5.0, "high": 5.0, "low": 5.0, "close": 5.0, "tick_volume": 1})
    daily.to_csv(tmp_path / "d1.csv", index=False)
    with pytest.raises(B3DataError, match="day trade"):
        prepare_bars(load_price_csv(tmp_path / "d1.csv"), "WDO")

    _write_mt5_bars(tmp_path / "tokyo.csv", _random_win(_days("2024-03-01", "2024-03-28")), "Asia/Tokyo")
    with pytest.raises(B3DataError, match="fuso"):
        prepare_bars(load_price_csv(tmp_path / "tokyo.csv"), "WIN")


def test_report_lists_missing_and_short_sessions():
    days = _days("2024-03-01", "2024-03-28")
    df = _random_win(days)
    local = df.index.tz_convert(BRT)
    keep = (local.date != days[3]) & ~((local.date == days[5]) & (local.hour >= 12))
    raw = df[keep].copy()
    raw.index = raw.index.tz_convert(BRT).tz_localize(None)
    _, report = prepare_bars(raw, "WIN")
    assert report.missing_sessions == [days[3]]
    assert report.short_sessions == [days[5]]


def test_research_loader_never_returns_holdout_bars(tmp_path):
    df = _random_win(_days("2026-06-22", "2026-07-10"))
    save_bars(df, "WIN", store=tmp_path)
    with pytest.raises(FileExistsError):
        save_bars(df, "WIN", store=tmp_path)
    got = load_research_bars("WIN", "15m", store=tmp_path)
    assert got.index[-1].date() == dt.date(2026, 6, 30)
    assert got["volume"].iloc[0] == 3_000.0

    save_bars(df[df.index >= "2026-07-01"], "WDO", store=tmp_path)
    with pytest.raises(B3DataError, match="holdout"):
        load_research_bars("WDO", "5m", store=tmp_path)


def test_resample_keeps_session_open_and_refuses_finer_timeframe():
    df = _random_win(_days("2024-03-04", "2024-03-08"))
    hourly = resample_bars(df, "1h")
    assert (hourly.index.tz_convert(BRT).time == dt.time(9, 0)).sum() == 5
    assert hourly["volume"].sum() == df["volume"].sum()
    with pytest.raises(ValueError, match="1m"):
        resample_bars(df, "1m")


class _FakeTerminal:
    """Devolve hora de Brasilia rotulada como UTC, como faz o terminal de corretora BR."""

    def __init__(self, df: pd.DataFrame) -> None:
        self.df = df.copy()
        self.df.index = df.index.tz_convert(BRT).tz_localize(None).tz_localize("UTC")

    def max_bars(self):
        return 100_000

    def fetch(self, symbol, timeframe, *, start, end):
        lo, hi = (pd.Timestamp(x).tz_localize("UTC") for x in (start, end))
        part = self.df[(self.df.index >= lo) & (self.df.index < hi)]
        if part.empty:
            raise NoDataReturned("vazio")
        return type("MD", (), {"df": part})()


def test_mt5_history_is_stitched_by_month_without_duplicates(capsys):
    idx = _index(_days("2024-02-15", "2024-04-15"), freq="1min", end="18:24")
    df = _bars(idx, 130_000.0 + 5.0 * (np.arange(len(idx)) % 50))
    raw = fetch_mt5_history(_FakeTerminal(df), "WIN", "2024-01-01", "2024-05-01")
    assert "Unlimited" in capsys.readouterr().err  # limite padrao corta serie longa
    got, report = prepare_bars(raw, "WIN")
    pd.testing.assert_frame_equal(got, df, check_freq=False, check_index_type=False)
    assert report.source_tz == BRT


def test_cli_import_and_status(tmp_path, capsys):
    df = _random_win(_days("2024-03-01", "2024-03-28"))
    _write_mt5_bars(tmp_path / "win.csv", df)
    args = ["import", str(tmp_path / "win.csv"), "--symbol", "WIN", "--store", str(tmp_path / "store")]
    assert main(args) == 0
    assert main(args) == 1  # nao sobrescreve sem --force
    assert main([*args, "--force"]) == 0
    assert main(["status", "--store", str(tmp_path / "store")]) == 0
    out = capsys.readouterr().out
    assert "b3_daytrade_virgin_v1" in out and "WDO: sem dados" in out
