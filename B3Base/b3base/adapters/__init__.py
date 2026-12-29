"""Adaptadores de dados. Todos devolvem :class:`b3base.models.MarketData`."""

from .base import (
    AdapterChain,
    AdapterError,
    AdapterHealth,
    AdapterUnavailable,
    LookbackExceeded,
    MarketDataAdapter,
    NoDataReturned,
    SymbolNotSupported,
    TimeframeNotSupported,
)
from .mt5 import MT5Adapter, MT5Config, contract_symbol
from .yahoo import YAHOO_MAX_LOOKBACK_DAYS, YahooAdapter

__all__ = [
    "AdapterChain",
    "AdapterError",
    "AdapterHealth",
    "AdapterUnavailable",
    "LookbackExceeded",
    "MT5Adapter",
    "MT5Config",
    "MarketDataAdapter",
    "NoDataReturned",
    "SymbolNotSupported",
    "TimeframeNotSupported",
    "YAHOO_MAX_LOOKBACK_DAYS",
    "YahooAdapter",
    "contract_symbol",
]
