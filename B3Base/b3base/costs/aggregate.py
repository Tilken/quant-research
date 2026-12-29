"""Aplica custo e imposto sobre um log de trades.

Esta e a funcao que o pipeline do Econofisica chama depois de gerar os
trades de um backtest: entra o log bruto, sai o resultado liquido de
custos e de IR, mes a mes, com compensacao de prejuizo.

Formato esperado do log (DataFrame):

=============== =========================================================
coluna          conteudo
=============== =========================================================
``entry_time``  timestamp tz-aware de abertura
``exit_time``   timestamp tz-aware de fechamento
``symbol``      simbolo canonico ("WDO", "WIN", ...)
``side``        "long" ou "short"
``contracts``   quantidade
``entry_price`` preco de entrada, em pontos
``exit_price``  preco de saida, em pontos
=============== =========================================================

O regime (day trade x comum) e inferido comparando a **data local da
sessao** de entrada e saida -- e assim que a Receita classifica: mesma
data, mesmo ativo, mesma corretora.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from ..calendars.sessions import BR_TIMEZONE
from ..instruments import get_instrument
from .fees import BROKER_ZERO_CORRETAGEM, BrokerCostConfig, compute_round_trip_costs
from .tax import DEFAULT_FUTURES_TAX, BrazilTaxEngine, TaxBucket, TaxConfig

__all__ = ["TradeLogResult", "apply_costs_and_tax"]

REQUIRED_COLUMNS = (
    "entry_time",
    "exit_time",
    "symbol",
    "side",
    "contracts",
    "entry_price",
    "exit_price",
)


@dataclass
class TradeLogResult:
    """Saida de :func:`apply_costs_and_tax`."""

    trades: pd.DataFrame          # log original + colunas de custo
    monthly: pd.DataFrame         # apuracao mensal por cesta
    engine: BrazilTaxEngine

    @property
    def gross_pnl(self) -> float:
        return float(self.trades["gross_pnl"].sum())

    @property
    def total_costs(self) -> float:
        return float(self.trades["total_costs"].sum())

    @property
    def net_before_tax(self) -> float:
        return float(self.trades["net_pnl_before_tax"].sum())

    @property
    def total_tax(self) -> float:
        return float(self.monthly["tax_due"].sum()) if len(self.monthly) else 0.0

    @property
    def net_after_tax(self) -> float:
        return self.net_before_tax - self.total_tax

    def summary(self) -> dict[str, float]:
        gross = self.gross_pnl
        return {
            "n_trades": float(len(self.trades)),
            "gross_pnl": gross,
            "total_costs": self.total_costs,
            "net_before_tax": self.net_before_tax,
            "total_tax": self.total_tax,
            "net_after_tax": self.net_after_tax,
            "cost_drag_pct_of_gross": (
                self.total_costs / abs(gross) * 100.0 if gross else 0.0
            ),
        }

    def __str__(self) -> str:
        s = self.summary()
        return (
            f"{int(s['n_trades'])} trades | bruto R$ {s['gross_pnl']:,.2f} "
            f"| custos R$ {s['total_costs']:,.2f} "
            f"({s['cost_drag_pct_of_gross']:.1f}% do bruto) "
            f"| IR R$ {s['total_tax']:,.2f} "
            f"| liquido R$ {s['net_after_tax']:,.2f}"
        )


def apply_costs_and_tax(
    trades: pd.DataFrame,
    *,
    broker: BrokerCostConfig = BROKER_ZERO_CORRETAGEM,
    tax_config: TaxConfig = DEFAULT_FUTURES_TAX,
    timezone: str = BR_TIMEZONE,
) -> TradeLogResult:
    """Custo por trade + apuracao mensal de IR com compensacao de prejuizo."""
    missing = [c for c in REQUIRED_COLUMNS if c not in trades.columns]
    if missing:
        raise ValueError(
            f"log de trades sem colunas obrigatorias: {missing}. "
            f"Esperado: {list(REQUIRED_COLUMNS)}"
        )
    if trades.empty:
        return TradeLogResult(
            trades=trades.assign(
                gross_pnl=[], total_costs=[], net_pnl_before_tax=[], is_day_trade=[]
            ),
            monthly=pd.DataFrame(),
            engine=BrazilTaxEngine(tax_config),
        )

    df = trades.copy()
    entry = pd.to_datetime(df["entry_time"], utc=True).dt.tz_convert(timezone)
    exit_ = pd.to_datetime(df["exit_time"], utc=True).dt.tz_convert(timezone)
    df["is_day_trade"] = entry.dt.date.to_numpy() == exit_.dt.date.to_numpy()
    df["exit_period"] = exit_.dt.strftime("%Y-%m")

    rows = []
    for _, row in df.iterrows():
        instrument = get_instrument(str(row["symbol"]))
        breakdown = compute_round_trip_costs(
            instrument,
            contracts=float(row["contracts"]),
            entry_price=float(row["entry_price"]),
            exit_price=float(row["exit_price"]),
            side=str(row["side"]),
            config=broker,
            is_day_trade=bool(row["is_day_trade"]),
        )
        rows.append(
            {
                "gross_pnl": breakdown.gross_pnl,
                "brokerage": breakdown.brokerage,
                "iss": breakdown.iss,
                "exchange_fees": breakdown.exchange_fees,
                "spread_cost": breakdown.spread_cost,
                "slippage_cost": breakdown.slippage_cost,
                "total_costs": breakdown.total_costs,
                "net_pnl_before_tax": breakdown.net_pnl_before_tax,
            }
        )

    df = pd.concat([df, pd.DataFrame(rows, index=df.index)], axis=1)
    df["bucket"] = [
        TaxBucket.DAY_TRADE.value if flag else TaxBucket.COMMON.value
        for flag in df["is_day_trade"]
    ]

    engine = BrazilTaxEngine(tax_config)
    monthly_rows = []
    grouped = df.groupby(["exit_period", "bucket"])["net_pnl_before_tax"].sum()
    for period in sorted({p for p, _ in grouped.index}):
        year, month = (int(x) for x in period.split("-"))
        results = {
            TaxBucket(bucket): float(value)
            for (p, bucket), value in grouped.items()
            if p == period
        }
        for bucket, res in engine.apply_month(year, month, results).items():
            monthly_rows.append(
                {
                    "period": res.period,
                    "bucket": bucket.value,
                    "gross_result": res.gross_result,
                    "loss_offset_used": res.loss_offset_used,
                    "taxable_base": res.taxable_base,
                    "tax_due": res.tax_due,
                    "irrf_withheld": res.irrf_withheld,
                    "darf_due": res.darf_due,
                    "loss_carryforward": res.loss_carryforward,
                    "due_date": res.due_date,
                }
            )

    monthly = pd.DataFrame(monthly_rows)
    return TradeLogResult(trades=df, monthly=monthly, engine=engine)
