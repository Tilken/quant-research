"""B3Base -- modulo desacoplado de dados, custos e calendario da B3.

Nao contem estrategia, otimizacao nem busca de genoma: e a camada de
mercado que o pipeline de trading consome por uma interface unica.

Uso tipico::

    from b3base import YahooAdapter, get_instrument, B3SessionCalendar

    data = YahooAdapter().fetch("USDBRL", "1d", start="2020-01-01")
    print(data)            # <MarketData USDBRL 1d n=1700 [...] src=yahoo:USDBRL=X>

    from b3base.costs import breakeven_points
    breakeven_points(get_instrument("WDO"), contracts=1)
"""

from .adapters import (
    AdapterChain,
    AdapterError,
    AdapterHealth,
    AdapterUnavailable,
    MarketDataAdapter,
    MT5Adapter,
    MT5Config,
    YahooAdapter,
)
from .calendars import (
    B3HolidayCalendar,
    B3SessionCalendar,
    BR_TIMEZONE,
)
from .instruments import INSTRUMENTS, get_instrument
from .models import (
    AssetClass,
    InstrumentSpec,
    MarketData,
    OHLCV_COLUMNS,
    SchemaError,
    SessionSpec,
    Timeframe,
)

__version__ = "0.1.0"

__all__ = [
    "AdapterChain",
    "AdapterError",
    "AdapterHealth",
    "AdapterUnavailable",
    "AssetClass",
    "B3HolidayCalendar",
    "B3SessionCalendar",
    "BR_TIMEZONE",
    "INSTRUMENTS",
    "InstrumentSpec",
    "MT5Adapter",
    "MT5Config",
    "MarketData",
    "MarketDataAdapter",
    "OHLCV_COLUMNS",
    "SchemaError",
    "SessionSpec",
    "Timeframe",
    "YahooAdapter",
    "__version__",
    "get_instrument",
]
