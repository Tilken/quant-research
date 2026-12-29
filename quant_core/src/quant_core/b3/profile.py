"""Perfil que liga o simulador day trade da B3 ao pipeline anti-overfitting."""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from ..domain.market_data import Timeframe
from .simulator import (
    SESSIONS_PER_YEAR,
    B3Account,
    B3SimulationResult,
    session_closes,
    simulate_day_trade,
)


@dataclass(frozen=True)
class B3DayTradeProfile:
    """Passe em ``validate_strategy(..., market=B3DayTradeProfile("WIN"))``."""

    symbol: str
    account: B3Account = field(default_factory=B3Account)
    return_timeframe: Timeframe = field(default_factory=lambda: Timeframe.parse("1d"))
    periods_per_year: float = SESSIONS_PER_YEAR

    def simulate(
        self,
        data: pd.DataFrame,
        positions: pd.Series,
        timeframe: Timeframe,
        *,
        stress_multiplier: float,
        keep_curves: bool,
        collect_trades: bool,
    ) -> B3SimulationResult:
        return simulate_day_trade(
            data,
            positions,
            timeframe,
            symbol=self.symbol,
            account=self.account,
            stress_multiplier=stress_multiplier,
            keep_curves=keep_curves,
            collect_trades=collect_trades,
        )

    def regime_close(self, data: pd.DataFrame) -> pd.Series:
        return session_closes(data)
