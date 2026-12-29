"""Ponte B3 (Fase 2): dados, simulador day trade e perfil de validacao para WIN/WDO.

As regras de mercado (contrato, custos, calendario, IR) vem do pacote irmao
``B3Base``, que nao esta no PyPI. Instale a partir do repositorio::

    pip install -e ../B3Base
"""

from __future__ import annotations

try:
    import b3base  # noqa: F401
except ImportError as exc:  # pragma: no cover - depende do ambiente
    raise ImportError(
        "quant_core.b3 precisa do pacote local B3Base. "
        "Na pasta quant_core, rode: pip install -e ../B3Base"
    ) from exc

from .data import (
    B3DataError,
    B3DataReport,
    B3_HOLDOUT_REGISTRY,
    load_price_csv,
    load_research_bars,
    prepare_bars,
    resample_bars,
    save_bars,
)
from .profile import B3DayTradeProfile
from .simulator import B3Account, B3SimulationResult, simulate_day_trade

__all__ = [
    "B3Account",
    "B3DataError",
    "B3DataReport",
    "B3DayTradeProfile",
    "B3SimulationResult",
    "B3_HOLDOUT_REGISTRY",
    "load_price_csv",
    "load_research_bars",
    "prepare_bars",
    "resample_bars",
    "save_bars",
    "simulate_day_trade",
]
