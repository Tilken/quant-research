"""Custos de transacao na B3: corretagem, emolumentos/registro, spread e
slippage.

Por que isso importa mais do que parece
---------------------------------------
Um round trip de 1 WDO custa da ordem de R$ 2,40 so de taxas da B3, e
1 tick do WDO vale R$ 5,00. Ou seja: **meio tick do resultado bruto vai
embora em taxa**, antes de spread e imposto. Uma estrategia intradiaria
de WDO que projeta 2 ticks medios por trade perde ~25% do edge bruto so
no custo fixo. Backtest sem esse termo superestima sistematicamente.

Estrutura real das tarifas da B3
--------------------------------
Para derivativos financeiros a B3 cobra uma **Taxa Unificada**, calculada
como percentual sobre o valor de referencia do contrato, com:

* tabela por faixa de ADV (volume medio diario) do participante;
* **fator do contrato** especifico por produto;
* **reducao de day trade** (percentual de desconto sobre a taxa);
* PIS/COFINS (9,25%) e ISS (2% a 5%) ja embutidos nas taxas divulgadas.

Fonte da estrutura: pagina de tarifas de listados a vista e derivativos
da B3 -- https://www.b3.com.br/pt_br/produtos-e-servicos/tarifas/listados-a-vista-e-derivativos/

Por isso este modulo suporta os dois modos:

``FeeMode.PER_CONTRACT``
    R$ fixo por contrato por lado. E como a nota de corretagem apresenta
    o custo e como as corretoras divulgam. **Padrao**, porque e o que o
    usuario consegue calibrar direto na nota.

``FeeMode.NOTIONAL_RATE``
    Replica a estrutura oficial (taxa % sobre nocional x fator do contrato,
    com reducao de day trade). Use quando tiver a tabela oficial da sua
    faixa de ADV em maos.

PREMISSA A CALIBRAR
-------------------
Os valores default em :data:`DEFAULT_EXCHANGE_FEES` (WDO R$ 1,20/contrato/
lado; WIN R$ 0,25/contrato/lado) sao **valores de referencia divulgados por
corretoras**, nao a tabela oficial da B3, e variam com a cotacao do dolar
do fechamento do mes anterior e com a faixa de ADV. Calibre com uma nota de
corretagem real antes de usar em decisao de capital: ``brokers.from_nota()``
existe pra isso.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Literal, Mapping

from ..models import InstrumentSpec

__all__ = [
    "FeeMode",
    "ExchangeFeeSpec",
    "BrokerCostConfig",
    "CostBreakdown",
    "DEFAULT_EXCHANGE_FEES",
    "BROKER_ZERO_CORRETAGEM",
    "BROKER_TIPICO",
    "compute_round_trip_costs",
    "breakeven_points",
]

Side = Literal["long", "short"]


class FeeMode(str, Enum):
    PER_CONTRACT = "per_contract"
    NOTIONAL_RATE = "notional_rate"


@dataclass(frozen=True)
class ExchangeFeeSpec:
    """Taxas da B3 para um contrato, por lado (compra OU venda).

    No modo ``PER_CONTRACT`` somam-se ``registration``, ``trading`` e
    ``settlement`` (registro + negociacao + liquidacao). No modo
    ``NOTIONAL_RATE`` usa-se ``unified_rate * contract_factor`` sobre o
    nocional, com ``day_trade_reduction`` de desconto.
    """

    mode: FeeMode = FeeMode.PER_CONTRACT
    # --- modo PER_CONTRACT (R$ por contrato, por lado)
    registration: float = 0.0
    trading: float = 0.0
    settlement: float = 0.0
    # --- modo NOTIONAL_RATE
    unified_rate: float = 0.0          # fracao do nocional (0.0004% = 4e-6)
    contract_factor: float = 1.0
    day_trade_reduction: float = 0.0   # 0.70 = 70% de desconto
    source: str = ""

    @property
    def per_contract_total(self) -> float:
        return self.registration + self.trading + self.settlement

    def fee_for_side(
        self, *, contracts: float, notional: float, is_day_trade: bool
    ) -> float:
        """Taxa da B3 de um lado da operacao, em reais."""
        if self.mode is FeeMode.PER_CONTRACT:
            return self.per_contract_total * contracts
        rate = self.unified_rate * self.contract_factor
        if is_day_trade:
            rate *= 1.0 - self.day_trade_reduction
        return notional * rate


#: Referencias por contrato, por lado. CALIBRAR com nota de corretagem.
_BROKER_PUBLISHED = (
    "valor de referencia divulgado por corretoras (nao e a tabela oficial "
    "da B3); varia com ADV e com o dolar do fechamento do mes anterior"
)

DEFAULT_EXCHANGE_FEES: dict[str, ExchangeFeeSpec] = {
    "WDO": ExchangeFeeSpec(
        registration=0.65, trading=0.55, source=_BROKER_PUBLISHED
    ),  # ~R$ 1,20/contrato/lado -> R$ 2,40 round trip
    "DOL": ExchangeFeeSpec(
        registration=3.25, trading=2.75, source=_BROKER_PUBLISHED
    ),  # 5x o mini, proporcional ao tamanho do contrato
    "WIN": ExchangeFeeSpec(
        registration=0.13, trading=0.12, source=_BROKER_PUBLISHED
    ),  # ~R$ 0,25/contrato/lado -> R$ 0,50 round trip
    "IND": ExchangeFeeSpec(
        registration=0.65, trading=0.60, source=_BROKER_PUBLISHED
    ),
}

#: Acoes a vista: emolumentos + liquidacao ~0,03% do financeiro (day trade
#: e normal tem tabelas levemente diferentes). Modelado como % do nocional.
DEFAULT_EQUITY_FEES = ExchangeFeeSpec(
    mode=FeeMode.NOTIONAL_RATE,
    unified_rate=0.0003,
    source="emolumentos+liquidacao aproximados do mercado a vista da B3",
)


@dataclass(frozen=True)
class BrokerCostConfig:
    """Modelo de custo parametrizavel por corretora.

    Parameters
    ----------
    brokerage_per_contract:
        Corretagem em R$ por contrato, por lado.
    brokerage_per_order:
        Corretagem fixa por ordem (boleta), por lado.
    iss_rate:
        ISS sobre a corretagem. 0,05 = 5% (Sao Paulo). Zero quando a
        corretagem e zero.
    spread_ticks:
        Custo de atravessar o spread, em ticks, **por lado**. Para o WDO no
        horario liquido o spread e tipicamente 1 tick cheio; entrando a
        mercado voce paga meio spread por lado -> 0,5.
    slippage_ticks:
        Derrapagem adicional por lado, em ticks. Separada do spread para
        permitir stress test (abertura, leilao, noticia).
    exchange_fees:
        Mapa simbolo -> :class:`ExchangeFeeSpec`.
    """

    name: str = "generico"
    brokerage_per_contract: float = 0.0
    brokerage_per_order: float = 0.0
    iss_rate: float = 0.0
    spread_ticks: float = 0.5
    slippage_ticks: float = 0.0
    exchange_fees: Mapping[str, ExchangeFeeSpec] = field(
        default_factory=lambda: dict(DEFAULT_EXCHANGE_FEES)
    )
    notes: str = ""

    def fees_for(self, instrument: InstrumentSpec) -> ExchangeFeeSpec:
        spec = self.exchange_fees.get(instrument.symbol)
        if spec is not None:
            return spec
        if instrument.asset_class.value == "equity":
            return DEFAULT_EQUITY_FEES
        raise KeyError(
            f"sem tabela de emolumentos para {instrument.symbol!r} em "
            f"BrokerCostConfig({self.name!r}). Passe exchange_fees="
            "{'SIMBOLO': ExchangeFeeSpec(...)}."
        )

    def with_fees(self, symbol: str, spec: ExchangeFeeSpec) -> "BrokerCostConfig":
        fees = dict(self.exchange_fees)
        fees[symbol] = spec
        return replace(self, exchange_fees=fees)


#: Corretagem zero em minicontratos -- oferta comum no varejo brasileiro.
BROKER_ZERO_CORRETAGEM = BrokerCostConfig(
    name="corretagem-zero",
    brokerage_per_contract=0.0,
    spread_ticks=0.5,
    notes="Perfil de corretora que zera corretagem em mini; so taxas da B3.",
)

#: Perfil conservador: corretagem por contrato + ISS + 1 tick de atrito.
BROKER_TIPICO = BrokerCostConfig(
    name="tipico",
    brokerage_per_contract=0.50,
    iss_rate=0.05,
    spread_ticks=0.5,
    slippage_ticks=0.5,
    notes="Use este como cenario base pessimista na validacao de estrategia.",
)


@dataclass(frozen=True)
class CostBreakdown:
    """Decomposicao do custo de um round trip, em reais."""

    instrument: str
    contracts: float
    entry_price: float
    exit_price: float
    side: Side
    is_day_trade: bool

    gross_pnl: float
    brokerage: float
    iss: float
    exchange_fees: float
    spread_cost: float
    slippage_cost: float

    @property
    def total_costs(self) -> float:
        return (
            self.brokerage
            + self.iss
            + self.exchange_fees
            + self.spread_cost
            + self.slippage_cost
        )

    @property
    def net_pnl_before_tax(self) -> float:
        return self.gross_pnl - self.total_costs

    def as_dict(self) -> dict[str, float | str | bool]:
        return {
            "instrument": self.instrument,
            "contracts": self.contracts,
            "side": self.side,
            "is_day_trade": self.is_day_trade,
            "gross_pnl": self.gross_pnl,
            "brokerage": self.brokerage,
            "iss": self.iss,
            "exchange_fees": self.exchange_fees,
            "spread_cost": self.spread_cost,
            "slippage_cost": self.slippage_cost,
            "total_costs": self.total_costs,
            "net_pnl_before_tax": self.net_pnl_before_tax,
        }

    def __str__(self) -> str:
        return (
            f"{self.instrument} x{self.contracts:g} {self.side} "
            f"{self.entry_price:g}->{self.exit_price:g} | "
            f"bruto R$ {self.gross_pnl:,.2f} - custos R$ {self.total_costs:,.2f} "
            f"= liquido R$ {self.net_pnl_before_tax:,.2f} (antes de IR)"
        )


def compute_round_trip_costs(
    instrument: InstrumentSpec,
    *,
    contracts: float,
    entry_price: float,
    exit_price: float,
    side: Side = "long",
    config: BrokerCostConfig = BROKER_ZERO_CORRETAGEM,
    is_day_trade: bool = True,
) -> CostBreakdown:
    """Custo total de abrir e fechar uma posicao (2 lados).

    O resultado bruto usa o multiplicador do contrato:
    ``(saida - entrada) * multiplicador * contratos``, com sinal invertido
    para venda.
    """
    if contracts <= 0:
        raise ValueError("contracts precisa ser > 0")
    if side not in ("long", "short"):
        raise ValueError(f"side invalido: {side!r}")

    direction = 1.0 if side == "long" else -1.0
    gross = (exit_price - entry_price) * direction * instrument.multiplier * contracts

    fee_spec = config.fees_for(instrument)
    entry_notional = abs(entry_price) * instrument.multiplier * contracts
    exit_notional = abs(exit_price) * instrument.multiplier * contracts
    exchange_fees = fee_spec.fee_for_side(
        contracts=contracts, notional=entry_notional, is_day_trade=is_day_trade
    ) + fee_spec.fee_for_side(
        contracts=contracts, notional=exit_notional, is_day_trade=is_day_trade
    )

    brokerage = 2.0 * (
        config.brokerage_per_order + config.brokerage_per_contract * contracts
    )
    iss = brokerage * config.iss_rate

    tick_value = instrument.tick_value
    spread_cost = 2.0 * config.spread_ticks * tick_value * contracts
    slippage_cost = 2.0 * config.slippage_ticks * tick_value * contracts

    return CostBreakdown(
        instrument=instrument.symbol,
        contracts=contracts,
        entry_price=entry_price,
        exit_price=exit_price,
        side=side,
        is_day_trade=is_day_trade,
        gross_pnl=gross,
        brokerage=brokerage,
        iss=iss,
        exchange_fees=exchange_fees,
        spread_cost=spread_cost,
        slippage_cost=slippage_cost,
    )


def breakeven_points(
    instrument: InstrumentSpec,
    *,
    contracts: float = 1.0,
    reference_price: float = 0.0,
    config: BrokerCostConfig = BROKER_ZERO_CORRETAGEM,
    is_day_trade: bool = True,
) -> dict[str, float]:
    """Quantos pontos o trade precisa render so pra empatar.

    Este e o numero que decide se uma estrategia de edge fino sobrevive.
    Devolve custo total em reais, em pontos e em ticks, para o tamanho de
    posicao informado.

    ``reference_price`` so importa quando as taxas sao percentuais sobre o
    nocional; no modo por contrato pode ficar em zero.
    """
    breakdown = compute_round_trip_costs(
        instrument,
        contracts=contracts,
        entry_price=reference_price,
        exit_price=reference_price,
        side="long",
        config=config,
        is_day_trade=is_day_trade,
    )
    cost = breakdown.total_costs
    points = cost / (instrument.multiplier * contracts)
    return {
        "total_cost_brl": cost,
        "breakeven_points": points,
        "breakeven_ticks": points / instrument.tick_size,
        "cost_per_contract_brl": cost / contracts,
    }
