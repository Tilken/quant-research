"""Simulador day trade de minicontratos da B3, em reais e com contratos inteiros.

Diferencas em relacao ao ``simulate_directional`` (cripto 24/7):

* **Contratos inteiros.** O sinal em [-1, 1] vira ``round(sinal * max_contracts)``.
* **Execucao na abertura.** ``positions[t]`` so pode usar dados ate ``t-1`` (mesma
  convencao do quant_core) e e executada na abertura do candle ``t``.
* **Zerado todo dia.** Nada passa de um pregao para o outro: o gap de abertura e o
  salto de rolagem da serie continua nunca viram resultado.
* **Custo em R$ por contrato** (B3Base), e nao em bps do nocional.
* **Retorno por pregao** sobre o capital da conta. A serie devolvida e diaria,
  entao Sharpe, DSR, CPCV etc. usam 252 observacoes por ano, sem depender de
  quantos candles cabem em um pregao.

Limitacao: stop e alvo so saem na abertura do candle seguinte ao que os
atingiu. Para stops curtos, simule em 1m.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, fields
from typing import Any

import numpy as np
import pandas as pd
from b3base import BR_TIMEZONE, InstrumentSpec, get_instrument
from b3base.costs import (
    BROKER_TIPICO,
    DEFAULT_FUTURES_TAX,
    BrazilTaxEngine,
    BrokerCostConfig,
    TaxBucket,
)

from ..domain.market_data import Timeframe
from ..validation.simulator import SimulationResult, TradeRecord, _summarize_returns

SESSIONS_PER_YEAR = 252.0


@dataclass(frozen=True)
class B3Account:
    """Conta e regras operacionais usadas na simulacao.

    ``flatten_time`` (hora de Brasilia) e o horario a partir do qual nenhum candle
    pode ter posicao. O padrao 17:45 fica antes do leilao de fechamento e tambem
    serve para os anos em que o pregao do indice terminava mais cedo.
    """

    capital_brl: float = 3_000.0
    max_contracts: int = 1
    broker: BrokerCostConfig = BROKER_TIPICO
    flatten_time: dt.time = dt.time(17, 45)

    def __post_init__(self) -> None:
        if self.capital_brl <= 0:
            raise ValueError("capital_brl precisa ser > 0")
        if int(self.max_contracts) != self.max_contracts or self.max_contracts < 1:
            raise ValueError("max_contracts precisa ser um inteiro >= 1")


@dataclass
class B3SimulationResult(SimulationResult):
    """``SimulationResult`` (por pregao) mais o razao em reais."""

    capital_brl: float = 0.0
    contracts_traded: int = 0
    gross_pnl_brl: float = 0.0
    costs_brl: float = 0.0
    net_pnl_brl: float = 0.0
    tax_brl: float = 0.0
    net_after_tax_brl: float = 0.0
    max_drawdown_brl: float = 0.0
    n_forced_exits: int = 0
    lots: pd.DataFrame | None = field(default=None, repr=False)

    def to_dict(self) -> dict[str, Any]:
        out = super().to_dict()
        for name in (
            "capital_brl",
            "gross_pnl_brl",
            "costs_brl",
            "net_pnl_brl",
            "tax_brl",
            "net_after_tax_brl",
            "max_drawdown_brl",
        ):
            out[name] = round(float(getattr(self, name)), 2)
        out["contracts_traded"] = self.contracts_traded
        out["n_forced_exits"] = self.n_forced_exits
        return out


def session_labels(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Data local do pregao de cada candle, rotulada como 00:00 UTC dessa data."""
    local = index.tz_convert(BR_TIMEZONE).tz_localize(None).normalize()
    return local.tz_localize("UTC")


def session_closes(df: pd.DataFrame) -> pd.Series:
    """Ultimo fechamento de cada pregao, com o mesmo indice do retorno simulado."""
    out = df["close"].groupby(session_labels(df.index)).last()
    out.index.name = "timestamp"
    return out


def _side_cost(
    qty: np.ndarray, price: np.ndarray, spec: InstrumentSpec, broker: BrokerCostConfig
) -> np.ndarray:
    """Custo em R$ de executar ``qty`` contratos (um lado) ao preco ``price``."""
    fees = broker.fees_for(spec).fee_for_side(
        contracts=qty, notional=price * spec.multiplier * qty, is_day_trade=True
    )
    brokerage = broker.brokerage_per_contract * qty + broker.brokerage_per_order * (qty > 0)
    friction = (broker.spread_ticks + broker.slippage_ticks) * spec.tick_value * qty
    return fees + brokerage * (1.0 + broker.iss_rate) + friction


def _monthly_tax(sessions: pd.DatetimeIndex, net_brl: np.ndarray) -> float:
    """IR de day trade: apuracao mensal, com prejuizo compensado nos meses seguintes."""
    engine = BrazilTaxEngine(DEFAULT_FUTURES_TAX)
    monthly = pd.Series(net_brl).groupby([sessions.year, sessions.month]).sum()
    total = 0.0
    for (year, month), value in monthly.items():
        res = engine.apply_month(int(year), int(month), {TaxBucket.DAY_TRADE: float(value)})
        total += sum(r.tax_due for r in res.values())
    return float(total)


def _fifo_lots(
    index: pd.DatetimeIndex,
    contracts: np.ndarray,
    prev: np.ndarray,
    open_: np.ndarray,
    close: np.ndarray,
    last_bar: np.ndarray,
    bar_len: pd.Timedelta,
    symbol: str,
) -> pd.DataFrame:
    """Log de lotes no formato que ``b3base.costs.apply_costs_and_tax`` consome."""
    rows: list[dict[str, Any]] = []
    book: list[list[Any]] = []  # [entry_time, entry_price, qty]

    def close_qty(qty: int, side: str, when: pd.Timestamp, price: float) -> None:
        while qty > 0:
            entry_time, entry_price, avail = book[0]
            take = min(qty, avail)
            rows.append(
                {
                    "entry_time": entry_time,
                    "exit_time": when,
                    "symbol": symbol,
                    "side": side,
                    "contracts": float(take),
                    "entry_price": entry_price,
                    "exit_price": price,
                }
            )
            qty -= take
            if take == avail:
                book.pop(0)
            else:
                book[0][2] = avail - take

    events = np.flatnonzero((contracts != prev) | (last_bar & (contracts != 0)))
    for t in events:
        p, c = int(prev[t]), int(contracts[t])
        if c != p:
            same = p * c > 0
            to_close = max(abs(p) - abs(c), 0) if same else abs(p)
            to_open = max(abs(c) - abs(p), 0) if same else abs(c)
            if to_close:
                close_qty(to_close, "long" if p > 0 else "short", index[t], float(open_[t]))
            if to_open:
                book.append([index[t], float(open_[t]), to_open])
        if last_bar[t] and c != 0:
            when = index[t] + bar_len - pd.Timedelta(seconds=1)
            close_qty(abs(c), "long" if c > 0 else "short", when, float(close[t]))
    cols = ["entry_time", "exit_time", "symbol", "side", "contracts", "entry_price", "exit_price"]
    return pd.DataFrame(rows, columns=cols)


def simulate_day_trade(
    df: pd.DataFrame,
    positions: pd.Series,
    timeframe: Timeframe | str,
    *,
    symbol: str,
    account: B3Account = B3Account(),
    stress_multiplier: float = 1.0,
    keep_curves: bool = True,
    collect_trades: bool = False,
) -> B3SimulationResult:
    """Simula posicoes intradiarias ja defasadas em 1 candle, zerando todo pregao."""
    tf = Timeframe.parse(timeframe)
    if not tf.is_intraday:
        raise ValueError(f"simulador day trade exige timeframe intradiario, recebeu {tf.code}")
    if stress_multiplier <= 0:
        raise ValueError("stress_multiplier must be positive")
    if len(df) == 0:
        return B3SimulationResult(capital_brl=account.capital_brl)

    spec = get_instrument(symbol)
    if spec.is_proxy:
        raise ValueError(f"{spec.symbol} e proxy a vista: nao serve para calcular resultado")

    index = df.index
    open_ = df["open"].to_numpy(dtype=np.float64)
    close = df["close"].to_numpy(dtype=np.float64)
    labels = session_labels(index)
    sessions, sess_id = np.unique(labels.as_unit("ns").asi8, return_inverse=True)
    sessions_idx = pd.DatetimeIndex(sessions, tz="UTC", name="timestamp")
    n_sess = len(sessions_idx)
    first_bar = np.concatenate(([True], sess_id[1:] != sess_id[:-1]))
    last_bar = np.concatenate((sess_id[1:] != sess_id[:-1], [True]))

    raw = positions.reindex(index).to_numpy(dtype=np.float64)
    raw = np.clip(np.nan_to_num(raw, nan=0.0, posinf=0.0, neginf=0.0), -1.0, 1.0)
    # meio contrato arredonda para longe de zero: 0.5 com max_contracts=1 opera 1
    contracts = np.sign(raw) * np.floor(np.abs(raw) * account.max_contracts + 0.5 + 1e-9)
    local = index.tz_convert(BR_TIMEZONE)
    cutoff = account.flatten_time.hour * 60 + account.flatten_time.minute
    contracts[np.asarray(local.hour * 60 + local.minute) >= cutoff] = 0.0

    prev = np.concatenate(([0.0], contracts[:-1]))
    prev[first_bar] = 0.0
    prev_close = np.concatenate(([open_[0]], close[:-1]))

    # Resultado do candle: posicao antiga ate a abertura, posicao nova ate o fechamento.
    pnl_old = prev * (open_ - prev_close) * spec.multiplier
    pnl_new = contracts * (close - open_) * spec.multiplier

    same = prev * contracts > 0
    q_close = np.where(same, np.maximum(np.abs(prev) - np.abs(contracts), 0.0), np.abs(prev))
    q_open = np.where(same, np.maximum(np.abs(contracts) - np.abs(prev), 0.0), np.abs(contracts))
    q_forced = np.where(last_bar, np.abs(contracts), 0.0)
    cost_close = _side_cost(q_close, open_, spec, account.broker) * stress_multiplier
    cost_open = _side_cost(q_open, open_, spec, account.broker) * stress_multiplier
    cost_forced = _side_cost(q_forced, close, spec, account.broker) * stress_multiplier

    gross_bar = pnl_old + pnl_new
    cost_bar = cost_close + cost_open + cost_forced
    gross_sess = np.bincount(sess_id, weights=gross_bar, minlength=n_sess)
    cost_sess = np.bincount(sess_id, weights=cost_bar, minlength=n_sess)
    net_sess = gross_sess - cost_sess

    # Cada trade e um trecho continuo do mesmo lado dentro do pregao.
    starts = (contracts != 0) & ~same
    n_trades = int(starts.sum())
    if n_trades:
        tid = np.cumsum(starts) - 1
        tid_prev = np.maximum(np.concatenate(([0], tid[:-1])), 0)
        tid = np.maximum(tid, 0)
        trade_brl = np.bincount(tid_prev, weights=pnl_old - cost_close, minlength=n_trades)
        trade_brl += np.bincount(tid, weights=pnl_new - cost_open - cost_forced, minlength=n_trades)
    else:
        trade_brl = np.zeros(0)

    cap = account.capital_brl
    equity = cap + np.cumsum(net_sess)
    net_ret = net_sess / cap
    ruined = np.flatnonzero(equity <= 0.0)
    if ruined.size:
        after = sess_id > ruined[0]
        if np.any(contracts[after] != 0):  # conta quebrada para de operar: refaz sem o resto
            return simulate_day_trade(
                df,
                pd.Series(np.where(after, 0.0, raw), index=index),
                tf,
                symbol=symbol,
                account=account,
                stress_multiplier=stress_multiplier,
                keep_curves=keep_curves,
                collect_trades=collect_trades,
            )
        net_ret[ruined[0]] = -1.0
    curve = np.concatenate(([cap], equity))
    max_dd_brl = float(np.max(np.maximum.accumulate(curve) - curve))

    traded = q_close + q_open + q_forced
    turnover = np.bincount(sess_id, weights=traded * open_ * spec.multiplier, minlength=n_sess) / cap
    active = np.bincount(sess_id, weights=np.abs(contracts), minlength=n_sess) > 0

    lots: pd.DataFrame | None = None
    records: list[TradeRecord] = []
    if collect_trades:
        bar_len = pd.Timedelta(seconds=tf.seconds)
        lots = _fifo_lots(index, contracts, prev, open_, close, last_bar, bar_len, spec.symbol)
        start_idx = np.flatnonzero(starts)
        for k, i in enumerate(start_idx):
            j = i  # ultimo candle do mesmo lado, no mesmo pregao
            while not last_bar[j] and contracts[j + 1] * contracts[i] > 0:
                j += 1
            forced = bool(last_bar[j])
            records.append(
                TradeRecord(
                    symbol=spec.symbol,
                    side="long" if contracts[i] > 0 else "short",
                    entry_time=index[i].strftime("%Y-%m-%dT%H:%MZ"),
                    exit_time=(index[j] + bar_len).strftime("%Y-%m-%dT%H:%MZ"),
                    entry_price=float(open_[i]),
                    exit_price=float(close[j] if forced else open_[j + 1]),
                    net_return_pct=float(trade_brl[k] / cap * 100.0),
                    bars_held=int(j - i + 1),
                )
            )

    base = _summarize_returns(
        sessions_idx,
        net_ret,
        gross_sess / cap,
        cost_sess / cap,
        np.zeros(n_sess),
        turnover,
        active,
        n_trades,
        trade_brl / cap,
        SESSIONS_PER_YEAR,
        used_historical_funding=False,
        keep_curves=keep_curves,
        trades=records,
    )
    # Com menos de 2 pregoes _summarize_returns nao calcula nada; os trades existem mesmo assim.
    base.n_trades, base.trades = n_trades, records
    net_total = float(net_sess.sum())
    tax = _monthly_tax(sessions_idx, net_sess)
    return B3SimulationResult(
        **{f.name: getattr(base, f.name) for f in fields(SimulationResult)},
        capital_brl=cap,
        contracts_traded=int(round(traded.sum())),
        gross_pnl_brl=float(gross_sess.sum()),
        costs_brl=float(cost_sess.sum()),
        net_pnl_brl=net_total,
        tax_brl=tax,
        net_after_tax_brl=net_total - tax,
        max_drawdown_brl=max_dd_brl,
        n_forced_exits=int((q_forced > 0).sum()),
        lots=lots,
    )
