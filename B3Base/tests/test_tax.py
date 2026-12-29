"""Tributacao brasileira: 20% day trade, 15% comum, compensacao de prejuizo."""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from b3base.costs import (
    DEFAULT_EQUITY_TAX,
    BrazilTaxEngine,
    TaxBucket,
    TaxConfig,
    apply_costs_and_tax,
    darf_due_date,
)
from b3base.costs.fees import BrokerCostConfig

SEM_ATRITO = BrokerCostConfig(name="sem-atrito", spread_ticks=0.0)


class TestRates:
    def test_day_trade_is_20_percent(self):
        eng = BrazilTaxEngine()
        r = eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: 10_000.0})
        assert r[TaxBucket.DAY_TRADE].tax_due == pytest.approx(2_000.0)

    def test_common_is_15_percent(self):
        eng = BrazilTaxEngine()
        r = eng.apply_month(2026, 1, {TaxBucket.COMMON: 10_000.0})
        assert r[TaxBucket.COMMON].tax_due == pytest.approx(1_500.0)

    def test_loss_generates_no_tax(self):
        eng = BrazilTaxEngine()
        r = eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: -5_000.0})
        assert r[TaxBucket.DAY_TRADE].tax_due == 0.0
        assert r[TaxBucket.DAY_TRADE].loss_carryforward == pytest.approx(5_000.0)


class TestLossCarryforward:
    def test_loss_offsets_later_gain(self):
        eng = BrazilTaxEngine()
        eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: -4_000.0})
        r = eng.apply_month(2026, 2, {TaxBucket.DAY_TRADE: 10_000.0})
        res = r[TaxBucket.DAY_TRADE]
        assert res.loss_offset_used == pytest.approx(4_000.0)
        assert res.taxable_base == pytest.approx(6_000.0)
        assert res.tax_due == pytest.approx(1_200.0)
        assert res.loss_carryforward == 0.0

    def test_partial_offset_keeps_remainder(self):
        eng = BrazilTaxEngine()
        eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: -10_000.0})
        r = eng.apply_month(2026, 2, {TaxBucket.DAY_TRADE: 3_000.0})
        res = r[TaxBucket.DAY_TRADE]
        assert res.taxable_base == 0.0
        assert res.tax_due == 0.0
        assert res.loss_carryforward == pytest.approx(7_000.0)

    def test_buckets_do_not_mix(self):
        """Prejuizo de day trade NAO compensa ganho comum (IN RFB 1585)."""
        eng = BrazilTaxEngine()
        eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: -10_000.0})
        r = eng.apply_month(2026, 2, {TaxBucket.COMMON: 10_000.0})
        assert r[TaxBucket.COMMON].loss_offset_used == 0.0
        assert r[TaxBucket.COMMON].tax_due == pytest.approx(1_500.0)
        # o prejuizo de day trade segue intacto
        assert eng.loss_carryforward[TaxBucket.DAY_TRADE] == pytest.approx(10_000.0)

    def test_carryforward_crosses_years(self):
        eng = BrazilTaxEngine()
        eng.apply_month(2025, 11, {TaxBucket.DAY_TRADE: -8_000.0})
        r = eng.apply_month(2026, 3, {TaxBucket.DAY_TRADE: 8_000.0})
        assert r[TaxBucket.DAY_TRADE].tax_due == 0.0


class TestIRRF:
    def test_irrf_estimated_at_one_percent_day_trade(self):
        eng = BrazilTaxEngine()
        r = eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: 10_000.0})
        assert r[TaxBucket.DAY_TRADE].irrf_withheld == pytest.approx(100.0)

    def test_irrf_reduces_darf(self):
        eng = BrazilTaxEngine()
        r = eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: 10_000.0})
        res = r[TaxBucket.DAY_TRADE]
        # IR de R$ 2.000 menos R$ 100 ja retidos
        assert res.darf_due == pytest.approx(1_900.0)

    def test_irrf_surplus_becomes_credit(self):
        eng = BrazilTaxEngine()
        # mes com IRRF alto informado e imposto zero (prejuizo acumulado)
        eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: -1_000.0})
        eng.apply_month(
            2026, 2, {TaxBucket.DAY_TRADE: 500.0},
            irrf_withheld={TaxBucket.DAY_TRADE: 50.0},
        )
        assert eng.irrf_credit[TaxBucket.DAY_TRADE] == pytest.approx(50.0)

    def test_explicit_irrf_overrides_estimate(self):
        eng = BrazilTaxEngine()
        r = eng.apply_month(
            2026, 1, {TaxBucket.DAY_TRADE: 10_000.0},
            irrf_withheld={TaxBucket.DAY_TRADE: 250.0},
        )
        assert r[TaxBucket.DAY_TRADE].irrf_withheld == pytest.approx(250.0)


class TestMinimumDarf:
    def test_below_minimum_is_deferred(self):
        eng = BrazilTaxEngine()
        r = eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: 30.0})
        res = r[TaxBucket.DAY_TRADE]
        # IR de R$ 6,00 menos IRRF de R$ 0,30 = R$ 5,70, abaixo de R$ 10
        assert res.darf_due == 0.0
        assert res.darf_deferred == pytest.approx(5.70)

    def test_deferred_accumulates_until_threshold(self):
        eng = BrazilTaxEngine()
        eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: 30.0})
        r = eng.apply_month(2026, 2, {TaxBucket.DAY_TRADE: 100.0})
        res = r[TaxBucket.DAY_TRADE]
        # 5,70 acumulado + (20 - 1) = 24,70, acima do minimo
        assert res.darf_due == pytest.approx(24.70)
        assert res.darf_deferred == 0.0


class TestEquityExemption:
    def test_exemption_applies_to_common_stock_sales(self):
        eng = BrazilTaxEngine(DEFAULT_EQUITY_TAX)
        r = eng.apply_month(
            2026, 1, {TaxBucket.COMMON: 3_000.0},
            monthly_sales={TaxBucket.COMMON: 15_000.0},
        )
        res = r[TaxBucket.COMMON]
        assert res.exempt
        assert res.tax_due == 0.0

    def test_no_exemption_above_threshold(self):
        eng = BrazilTaxEngine(DEFAULT_EQUITY_TAX)
        r = eng.apply_month(
            2026, 1, {TaxBucket.COMMON: 3_000.0},
            monthly_sales={TaxBucket.COMMON: 25_000.0},
        )
        assert not r[TaxBucket.COMMON].exempt
        assert r[TaxBucket.COMMON].tax_due == pytest.approx(450.0)

    def test_futures_have_no_exemption(self):
        """Nao existe isencao de R$ 20 mil para futuros nem day trade."""
        eng = BrazilTaxEngine()  # DEFAULT_FUTURES_TAX
        r = eng.apply_month(
            2026, 1, {TaxBucket.COMMON: 3_000.0},
            monthly_sales={TaxBucket.COMMON: 1_000.0},
        )
        assert not r[TaxBucket.COMMON].exempt
        assert r[TaxBucket.COMMON].tax_due == pytest.approx(450.0)

    def test_day_trade_never_exempt(self):
        eng = BrazilTaxEngine(DEFAULT_EQUITY_TAX)
        r = eng.apply_month(
            2026, 1, {TaxBucket.DAY_TRADE: 3_000.0},
            monthly_sales={TaxBucket.DAY_TRADE: 100.0},
        )
        assert not r[TaxBucket.DAY_TRADE].exempt
        assert r[TaxBucket.DAY_TRADE].tax_due == pytest.approx(600.0)


class TestDarfDueDate:
    def test_last_business_day_of_next_month(self):
        # Apuracao de janeiro/2026 -> vence no ultimo dia util de fevereiro
        assert darf_due_date(2026, 1) == dt.date(2026, 2, 27)  # 28 e sabado

    def test_december_rolls_to_january(self):
        # Ultimo dia util de janeiro/2027: dia 31 e domingo -> 29 (sexta)
        assert darf_due_date(2026, 12) == dt.date(2027, 1, 29)

    def test_skips_b3_holiday(self):
        # Novembro/2026: dia 30 e segunda-feira util
        assert darf_due_date(2026, 10) == dt.date(2026, 11, 30)


class TestCustomConfig:
    def test_rates_are_parameterizable(self):
        cfg = TaxConfig(day_trade_rate=0.25, min_darf=0.0)
        eng = BrazilTaxEngine(cfg)
        r = eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: 1_000.0})
        assert r[TaxBucket.DAY_TRADE].tax_due == pytest.approx(250.0)


class TestTradeLogIntegration:
    def _log(self):
        return pd.DataFrame(
            [
                # day trade vencedor: entra e sai em 05/01
                {
                    "entry_time": "2026-01-05T12:00:00Z",
                    "exit_time": "2026-01-05T15:00:00Z",
                    "symbol": "WDO", "side": "long", "contracts": 1,
                    "entry_price": 5000.0, "exit_price": 5020.0,
                },
                # day trade perdedor no mesmo mes
                {
                    "entry_time": "2026-01-06T12:00:00Z",
                    "exit_time": "2026-01-06T14:00:00Z",
                    "symbol": "WDO", "side": "long", "contracts": 1,
                    "entry_price": 5020.0, "exit_price": 5010.0,
                },
                # swing: atravessa a noite -> cesta COMMON
                {
                    "entry_time": "2026-01-07T12:00:00Z",
                    "exit_time": "2026-01-09T15:00:00Z",
                    "symbol": "WDO", "side": "long", "contracts": 1,
                    "entry_price": 5010.0, "exit_price": 5060.0,
                },
            ]
        )

    def test_classifies_day_trade_by_local_session_date(self):
        out = apply_costs_and_tax(self._log(), broker=SEM_ATRITO)
        assert list(out.trades["is_day_trade"]) == [True, True, False]

    def test_gross_and_costs(self):
        out = apply_costs_and_tax(self._log(), broker=SEM_ATRITO)
        # (20 - 10 + 50) pontos x R$ 10 = R$ 600
        assert out.gross_pnl == pytest.approx(600.0)
        # 3 round trips x R$ 2,40 de taxa
        assert out.total_costs == pytest.approx(7.20)

    def test_taxes_by_bucket(self):
        out = apply_costs_and_tax(self._log(), broker=SEM_ATRITO)
        monthly = out.monthly.set_index("bucket")
        # day trade: 200 - 100 - 4,80 = 95,20 -> 20% = 19,04
        assert monthly.loc["day_trade", "tax_due"] == pytest.approx(19.04)
        # comum: 500 - 2,40 = 497,60 -> 15% = 74,64
        assert monthly.loc["common", "tax_due"] == pytest.approx(74.64)

    def test_net_after_tax(self):
        out = apply_costs_and_tax(self._log(), broker=SEM_ATRITO)
        assert out.net_after_tax == pytest.approx(
            out.net_before_tax - out.total_tax
        )

    def test_rejects_malformed_log(self):
        with pytest.raises(ValueError, match="colunas obrigatorias"):
            apply_costs_and_tax(pd.DataFrame({"symbol": ["WDO"]}))
