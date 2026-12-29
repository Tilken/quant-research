"""Tributacao brasileira de renda variavel aplicada a futuros da B3.

Escopo: pessoa fisica residente, operando futuros (WDO/WIN/DOL/IND) e,
secundariamente, acoes a vista.

Regras implementadas e fontes
-----------------------------
IN RFB 1.585/2015 (consolidacao do IR sobre aplicacoes financeiras),
Lei 9.959/2000 (day trade) e Lei 11.033/2004 (IRRF):

============================ ========= =========================================
operacao                     aliquota  IRRF ("dedo-duro")
============================ ========= =========================================
Day trade (qualquer ativo)   20%       1% sobre o ganho liquido do dia
Futuros, nao day trade       15%       0,005% sobre a soma algebrica dos
                                       ajustes diarios, se positiva
Acoes a vista, nao day trade 15%       0,005% sobre o valor da venda
============================ ========= =========================================

Compensacao de prejuizo (IN RFB 1.585/2015)
    * Prejuizo de **day trade** so compensa ganho de **day trade**.
    * Prejuizo de operacao **comum** so compensa ganho **comum**.
    * As duas cestas NAO se misturam.
    * Nao ha prazo limite: o saldo negativo e carregado indefinidamente,
      inclusive para anos seguintes.

Apuracao e recolhimento
    * Apuracao **mensal**; DARF ate o ultimo dia util do mes seguinte.
    * Codigo 6015 (renda variavel PF).
    * DARF de valor inferior a R$ 10,00 nao e recolhido: acumula para o
      mes seguinte (art. 68 da Lei 9.430/1996).
    * O IRRF retido e **antecipacao**: abate o imposto devido do mes e,
      se sobrar, vira credito para meses seguintes.

Isencao de R$ 20.000
    Vale APENAS para vendas de **acoes a vista** em operacoes comuns.
    **Nao existe isencao para futuros nem para day trade.** Por isso o
    default de :class:`TaxConfig` para WDO/WIN e zero.

Limites deste modulo
--------------------
Nao substitui contador. Nao trata: pessoa juridica, nao residente, fundos,
opcoes com estrategias combinadas, ou o regime de compensacao de IRRF entre
corretoras. Modela o que importa para dimensionar o edge liquido de uma
estrategia de day trade em WDO.
"""

from __future__ import annotations

import calendar as _calendar
import datetime as dt
from collections import defaultdict
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "TaxBucket",
    "TaxConfig",
    "MonthlyTaxResult",
    "BrazilTaxEngine",
    "DEFAULT_FUTURES_TAX",
    "DEFAULT_EQUITY_TAX",
]


class TaxBucket(str, Enum):
    """Cestas de apuracao que nao se comunicam entre si."""

    DAY_TRADE = "day_trade"
    COMMON = "common"          # "swing trade" na linguagem do varejo


@dataclass(frozen=True)
class TaxConfig:
    """Parametros fiscais. Aliquotas sao fracoes (0.20 = 20%)."""

    day_trade_rate: float = 0.20
    common_rate: float = 0.15
    irrf_day_trade_rate: float = 0.01        # 1% sobre ganho liquido do dia
    irrf_common_rate: float = 0.00005        # 0,005%
    min_darf: float = 10.00
    #: Isencao mensal de vendas. Futuros: 0. Acoes a vista comum: 20000.
    monthly_exemption_sales: float = 0.0
    darf_code: str = "6015"
    source: str = "IN RFB 1.585/2015; Lei 9.959/2000; Lei 11.033/2004"

    def rate_for(self, bucket: TaxBucket) -> float:
        return self.day_trade_rate if bucket is TaxBucket.DAY_TRADE else self.common_rate

    def irrf_rate_for(self, bucket: TaxBucket) -> float:
        return (
            self.irrf_day_trade_rate
            if bucket is TaxBucket.DAY_TRADE
            else self.irrf_common_rate
        )


#: Futuros: sem isencao, nem no comum.
DEFAULT_FUTURES_TAX = TaxConfig()

#: Acoes a vista: isencao de R$ 20.000/mes em vendas, so no comum.
DEFAULT_EQUITY_TAX = TaxConfig(monthly_exemption_sales=20_000.0)


@dataclass(frozen=True)
class MonthlyTaxResult:
    """Apuracao de um mes, para uma cesta."""

    period: str                  # "2026-09"
    bucket: TaxBucket
    gross_result: float          # resultado liquido de custos, antes de IR
    loss_offset_used: float      # prejuizo acumulado consumido no mes
    taxable_base: float          # base de calculo apos compensacao
    tax_due: float               # imposto do mes
    irrf_withheld: float         # IRRF retido no mes
    irrf_credit_used: float      # credito de IRRF de meses anteriores usado
    darf_due: float              # a recolher agora (0 se abaixo do minimo)
    darf_deferred: float         # acumulado por ficar abaixo de R$ 10
    loss_carryforward: float     # prejuizo a carregar (positivo = prejuizo)
    irrf_credit_carryforward: float
    exempt: bool = False
    due_date: dt.date | None = None

    @property
    def effective_rate(self) -> float:
        if self.gross_result <= 0:
            return 0.0
        return self.tax_due / self.gross_result

    def __str__(self) -> str:
        return (
            f"{self.period} [{self.bucket.value}] resultado R$ {self.gross_result:,.2f} "
            f"| compensado R$ {self.loss_offset_used:,.2f} "
            f"| base R$ {self.taxable_base:,.2f} "
            f"| IR R$ {self.tax_due:,.2f} "
            f"| DARF R$ {self.darf_due:,.2f} "
            f"| prejuizo a carregar R$ {self.loss_carryforward:,.2f}"
        )


class BrazilTaxEngine:
    """Apuracao mensal com compensacao de prejuizo entre meses.

    O estado (prejuizo acumulado, credito de IRRF, DARF diferido) e mantido
    por cesta, entao a ordem cronologica das chamadas importa.

    >>> eng = BrazilTaxEngine()
    >>> _ = eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: -1_000.0})
    >>> r = eng.apply_month(2026, 2, {TaxBucket.DAY_TRADE: 3_000.0})
    >>> round(r[TaxBucket.DAY_TRADE].taxable_base, 2)   # 3000 - 1000
    2000.0
    >>> round(r[TaxBucket.DAY_TRADE].tax_due, 2)        # 20% de 2000
    400.0
    """

    def __init__(self, config: TaxConfig = DEFAULT_FUTURES_TAX) -> None:
        self.config = config
        self.loss_carryforward: dict[TaxBucket, float] = defaultdict(float)
        self.irrf_credit: dict[TaxBucket, float] = defaultdict(float)
        self.darf_deferred: dict[TaxBucket, float] = defaultdict(float)
        self.history: list[MonthlyTaxResult] = []

    # ------------------------------------------------------------ apuracao
    def apply_month(
        self,
        year: int,
        month: int,
        results: dict[TaxBucket, float],
        *,
        irrf_withheld: dict[TaxBucket, float] | None = None,
        monthly_sales: dict[TaxBucket, float] | None = None,
    ) -> dict[TaxBucket, MonthlyTaxResult]:
        """Apura um mes.

        Parameters
        ----------
        results:
            Resultado **liquido de custos** do mes, por cesta. Negativo e
            prejuizo.
        irrf_withheld:
            IRRF efetivamente retido pela corretora. Quando omitido, e
            estimado pela aliquota legal sobre o resultado positivo.
        monthly_sales:
            Volume vendido no mes, por cesta. So usado para a isencao de
            R$ 20 mil de acoes a vista (cesta COMMON).
        """
        period = f"{year:04d}-{month:02d}"
        irrf_withheld = irrf_withheld or {}
        monthly_sales = monthly_sales or {}
        out: dict[TaxBucket, MonthlyTaxResult] = {}

        for bucket, gross in results.items():
            bucket = TaxBucket(bucket)
            rate = self.config.rate_for(bucket)

            # IRRF: informado pela corretora ou estimado pela lei.
            irrf = irrf_withheld.get(bucket)
            if irrf is None:
                irrf = (
                    max(0.0, gross) * self.config.irrf_rate_for(bucket)
                    if bucket is TaxBucket.DAY_TRADE
                    else monthly_sales.get(bucket, max(0.0, gross))
                    * self.config.irrf_rate_for(bucket)
                )

            exempt = (
                bucket is TaxBucket.COMMON
                and self.config.monthly_exemption_sales > 0
                and monthly_sales.get(bucket, 0.0)
                <= self.config.monthly_exemption_sales
                and gross > 0
            )

            if gross < 0:
                # Prejuizo: engorda a cesta, nao gera imposto.
                self.loss_carryforward[bucket] += -gross
                offset_used = 0.0
                base = 0.0
                tax = 0.0
            elif exempt:
                # Isento: o ganho nao e tributado e NAO consome prejuizo.
                offset_used = 0.0
                base = 0.0
                tax = 0.0
            else:
                offset_used = min(self.loss_carryforward[bucket], gross)
                self.loss_carryforward[bucket] -= offset_used
                base = gross - offset_used
                tax = base * rate

            # IRRF abate o imposto do mes; sobra vira credito.
            self.irrf_credit[bucket] += irrf
            credit_used = min(self.irrf_credit[bucket], tax)
            self.irrf_credit[bucket] -= credit_used
            payable = tax - credit_used

            # DARF abaixo do minimo legal acumula para o mes seguinte.
            payable += self.darf_deferred[bucket]
            if 0 < payable < self.config.min_darf:
                self.darf_deferred[bucket] = payable
                darf_due = 0.0
            else:
                self.darf_deferred[bucket] = 0.0
                darf_due = max(0.0, payable)

            result = MonthlyTaxResult(
                period=period,
                bucket=bucket,
                gross_result=gross,
                loss_offset_used=offset_used,
                taxable_base=base,
                tax_due=tax,
                irrf_withheld=irrf,
                irrf_credit_used=credit_used,
                darf_due=darf_due,
                darf_deferred=self.darf_deferred[bucket],
                loss_carryforward=self.loss_carryforward[bucket],
                irrf_credit_carryforward=self.irrf_credit[bucket],
                exempt=exempt,
                due_date=darf_due_date(year, month),
            )
            self.history.append(result)
            out[bucket] = result

        return out

    # ------------------------------------------------------------- resumos
    def total_tax_paid(self, bucket: TaxBucket | None = None) -> float:
        return sum(
            r.darf_due
            for r in self.history
            if bucket is None or r.bucket is bucket
        )

    def summary(self) -> dict[str, float]:
        gross = sum(r.gross_result for r in self.history)
        tax = sum(r.tax_due for r in self.history)
        return {
            "gross_result": gross,
            "tax_accrued": tax,
            "darf_paid": self.total_tax_paid(),
            "net_after_tax": gross - tax,
            "effective_rate": (tax / gross) if gross > 0 else 0.0,
            "loss_carryforward_day_trade": self.loss_carryforward[TaxBucket.DAY_TRADE],
            "loss_carryforward_common": self.loss_carryforward[TaxBucket.COMMON],
        }


def darf_due_date(year: int, month: int) -> dt.date:
    """Ultimo dia util do mes seguinte ao da apuracao.

    Usa o calendario de pregao da B3 como proxy de dia util bancario --
    aproximacao boa, com a ressalva de que banco e bolsa podem divergir em
    casos raros.
    """
    from ..calendars.holidays import B3HolidayCalendar

    nxt_year, nxt_month = (year + 1, 1) if month == 12 else (year, month + 1)
    last_day = _calendar.monthrange(nxt_year, nxt_month)[1]
    cal = B3HolidayCalendar()
    date = dt.date(nxt_year, nxt_month, last_day)
    while not cal.is_trading_day(date):
        date -= dt.timedelta(days=1)
    return date
