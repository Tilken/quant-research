"""Modelo de custo de transacao."""

from __future__ import annotations

import pytest

from b3base.costs import (
    BROKER_TIPICO,
    BROKER_ZERO_CORRETAGEM,
    BrokerCostConfig,
    ExchangeFeeSpec,
    FeeMode,
    breakeven_points,
    compute_round_trip_costs,
)
from b3base.instruments import WDO, WIN, get_instrument

# Config sem atrito: isola as taxas da B3 do resto.
SEM_ATRITO = BrokerCostConfig(name="sem-atrito", spread_ticks=0.0)


class TestRoundTripCosts:
    def test_gross_pnl_long(self):
        b = compute_round_trip_costs(
            WDO, contracts=1, entry_price=5000.0, exit_price=5010.0,
            side="long", config=SEM_ATRITO,
        )
        # 10 pontos x R$ 10/ponto = R$ 100
        assert b.gross_pnl == pytest.approx(100.0)

    def test_gross_pnl_short_inverts_sign(self):
        b = compute_round_trip_costs(
            WDO, contracts=1, entry_price=5010.0, exit_price=5000.0,
            side="short", config=SEM_ATRITO,
        )
        assert b.gross_pnl == pytest.approx(100.0)

    def test_gross_pnl_scales_with_contracts(self):
        b = compute_round_trip_costs(
            WDO, contracts=5, entry_price=5000.0, exit_price=5001.0,
            side="long", config=SEM_ATRITO,
        )
        assert b.gross_pnl == pytest.approx(50.0)

    def test_exchange_fees_charged_on_both_sides(self):
        b = compute_round_trip_costs(
            WDO, contracts=1, entry_price=5000.0, exit_price=5000.0,
            config=SEM_ATRITO,
        )
        # WDO default: R$ 1,20 por contrato por lado -> R$ 2,40 round trip
        assert b.exchange_fees == pytest.approx(2.40)

    def test_win_fees_are_cheaper(self):
        b = compute_round_trip_costs(
            WIN, contracts=1, entry_price=140000.0, exit_price=140000.0,
            config=SEM_ATRITO,
        )
        assert b.exchange_fees == pytest.approx(0.50)

    def test_brokerage_and_iss(self):
        cfg = BrokerCostConfig(
            name="x", brokerage_per_contract=1.0, iss_rate=0.05, spread_ticks=0.0
        )
        b = compute_round_trip_costs(
            WDO, contracts=2, entry_price=5000.0, exit_price=5000.0, config=cfg
        )
        assert b.brokerage == pytest.approx(4.0)     # 2 lados x 2 contratos
        assert b.iss == pytest.approx(0.20)          # 5% sobre a corretagem

    def test_spread_cost_uses_tick_value(self):
        cfg = BrokerCostConfig(name="x", spread_ticks=0.5)
        b = compute_round_trip_costs(
            WDO, contracts=1, entry_price=5000.0, exit_price=5000.0, config=cfg
        )
        # 2 lados x 0,5 tick x R$ 5,00 = R$ 5,00
        assert b.spread_cost == pytest.approx(5.0)

    def test_net_equals_gross_minus_costs(self):
        b = compute_round_trip_costs(
            WDO, contracts=1, entry_price=5000.0, exit_price=5010.0,
            config=BROKER_TIPICO,
        )
        assert b.net_pnl_before_tax == pytest.approx(b.gross_pnl - b.total_costs)

    def test_rejects_zero_contracts(self):
        with pytest.raises(ValueError, match="contracts"):
            compute_round_trip_costs(
                WDO, contracts=0, entry_price=1.0, exit_price=1.0
            )

    def test_rejects_bad_side(self):
        with pytest.raises(ValueError, match="side invalido"):
            compute_round_trip_costs(
                WDO, contracts=1, entry_price=1.0, exit_price=1.0, side="up"
            )


class TestNotionalFeeMode:
    def test_notional_rate_scales_with_price(self):
        spec = ExchangeFeeSpec(mode=FeeMode.NOTIONAL_RATE, unified_rate=0.0001)
        cfg = BrokerCostConfig(
            name="notional", spread_ticks=0.0, exchange_fees={"WDO": spec}
        )
        b = compute_round_trip_costs(
            WDO, contracts=1, entry_price=5000.0, exit_price=5000.0, config=cfg
        )
        # nocional por lado = 5000 x 10 = R$ 50.000; 0,01% = R$ 5 por lado
        assert b.exchange_fees == pytest.approx(10.0)

    def test_day_trade_reduction_applies(self):
        spec = ExchangeFeeSpec(
            mode=FeeMode.NOTIONAL_RATE, unified_rate=0.0001, day_trade_reduction=0.70
        )
        cfg = BrokerCostConfig(
            name="dt", spread_ticks=0.0, exchange_fees={"WDO": spec}
        )
        dt_cost = compute_round_trip_costs(
            WDO, contracts=1, entry_price=5000.0, exit_price=5000.0,
            config=cfg, is_day_trade=True,
        ).exchange_fees
        swing_cost = compute_round_trip_costs(
            WDO, contracts=1, entry_price=5000.0, exit_price=5000.0,
            config=cfg, is_day_trade=False,
        ).exchange_fees
        assert dt_cost == pytest.approx(swing_cost * 0.30)

    def test_missing_fee_table_raises(self):
        cfg = BrokerCostConfig(name="vazio", exchange_fees={})
        with pytest.raises(KeyError, match="sem tabela de emolumentos"):
            compute_round_trip_costs(
                WDO, contracts=1, entry_price=1.0, exit_price=1.0, config=cfg
            )

    def test_equity_falls_back_to_notional_table(self):
        petr = get_instrument("PETR4.SA")
        cfg = BrokerCostConfig(name="acoes", spread_ticks=0.0, exchange_fees={})
        b = compute_round_trip_costs(
            petr, contracts=100, entry_price=40.0, exit_price=40.0, config=cfg
        )
        # nocional 100 x R$ 40 = R$ 4.000 por lado, 0,03% = R$ 1,20 por lado
        assert b.exchange_fees == pytest.approx(2.40)


class TestBreakeven:
    def test_wdo_breakeven_zero_corretagem(self):
        be = breakeven_points(WDO, contracts=1, config=BROKER_ZERO_CORRETAGEM)
        # R$ 2,40 de taxa + R$ 5,00 de spread (1 tick round trip) = R$ 7,40
        assert be["total_cost_brl"] == pytest.approx(7.40)
        assert be["breakeven_points"] == pytest.approx(0.74)
        assert be["breakeven_ticks"] == pytest.approx(1.48)

    def test_breakeven_points_scale_invariant(self):
        """Custo por contrato nao muda com o tamanho da posicao.

        Importante: o custo do WDO e por contrato, entao dobrar a posicao
        dobra o custo -- o breakeven em PONTOS nao melhora com escala.
        """
        be1 = breakeven_points(WDO, contracts=1, config=BROKER_ZERO_CORRETAGEM)
        be10 = breakeven_points(WDO, contracts=10, config=BROKER_ZERO_CORRETAGEM)
        assert be10["breakeven_points"] == pytest.approx(be1["breakeven_points"])
        assert be10["total_cost_brl"] == pytest.approx(be1["total_cost_brl"] * 10)

    def test_per_order_brokerage_dilutes_with_size(self):
        cfg = BrokerCostConfig(
            name="boleta", brokerage_per_order=5.0, spread_ticks=0.0
        )
        be1 = breakeven_points(WDO, contracts=1, config=cfg)
        be10 = breakeven_points(WDO, contracts=10, config=cfg)
        assert be10["breakeven_points"] < be1["breakeven_points"]

    def test_win_breakeven_in_points(self):
        be = breakeven_points(WIN, contracts=1, config=BROKER_ZERO_CORRETAGEM)
        # R$ 0,50 de taxa + R$ 1,00 de spread = R$ 1,50 / R$ 0,20 por ponto
        assert be["total_cost_brl"] == pytest.approx(1.50)
        assert be["breakeven_points"] == pytest.approx(7.5)

    def test_pessimistic_profile_costs_more(self):
        zero = breakeven_points(WDO, config=BROKER_ZERO_CORRETAGEM)
        tipico = breakeven_points(WDO, config=BROKER_TIPICO)
        assert tipico["total_cost_brl"] > zero["total_cost_brl"]
