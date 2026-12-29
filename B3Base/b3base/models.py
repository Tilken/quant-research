"""Formato canonico de dados de mercado do B3Base.

Tudo que sai de qualquer adaptador deste modulo tem a mesma forma:
um :class:`MarketData`, que carrega um DataFrame OHLCV com indice em UTC
mais a especificacao do instrumento (:class:`InstrumentSpec`).

Convencoes (contrato publico -- ver docs/INTEGRACAO.md):

* O indice do DataFrame chama-se ``timestamp``, e um ``DatetimeIndex``
  *tz-aware em UTC*, ordenado, estritamente crescente e sem duplicatas.
* Colunas exatamente nesta ordem: ``open, high, low, close, volume``
  (float64). Volume pode ser 0 em fontes que nao publicam volume real,
  como o FX spot do Yahoo.
* O timestamp e sempre o **inicio** do candle (left-labeled).
* Para timeframes diarios ou maiores o Yahoo devolve uma data sem fuso.
  Convertemos para meia-noite UTC do proprio dia (a data nao desloca).
  Isso fica registrado em ``meta["timestamp_convention"]``.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

__all__ = [
    "AssetClass",
    "Timeframe",
    "TIMEFRAMES",
    "SessionSpec",
    "InstrumentSpec",
    "MarketData",
    "OHLCV_COLUMNS",
    "SchemaError",
    "validate_ohlcv",
]

OHLCV_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close", "volume")
INDEX_NAME = "timestamp"


class SchemaError(ValueError):
    """O DataFrame nao respeita o contrato canonico de OHLCV."""


class AssetClass(str, Enum):
    FUTURE = "future"
    EQUITY = "equity"
    INDEX = "index"
    FX_SPOT = "fx_spot"


@dataclass(frozen=True)
class Timeframe:
    """Timeframe canonico, independente de vendor.

    ``code`` usa a notacao curta ("1m", "5m", "15m", "1h", "1d", "1wk").
    ``seconds`` e 0 para timeframes de calendario (semanal/mensal), que nao
    tem duracao fixa.
    """

    code: str
    seconds: int

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.code

    @property
    def is_intraday(self) -> bool:
        return 0 < self.seconds < 86_400

    @property
    def pandas_freq(self) -> str:
        return _PANDAS_FREQ[self.code]

    @classmethod
    def parse(cls, value: "Timeframe | str") -> "Timeframe":
        if isinstance(value, Timeframe):
            return value
        key = str(value).strip().lower()
        key = _TIMEFRAME_ALIASES.get(key, key)
        try:
            return TIMEFRAMES[key]
        except KeyError:
            raise ValueError(
                f"timeframe desconhecido: {value!r}. Suportados: "
                + ", ".join(TIMEFRAMES)
            ) from None


TIMEFRAMES: dict[str, Timeframe] = {
    "1m": Timeframe("1m", 60),
    "2m": Timeframe("2m", 120),
    "5m": Timeframe("5m", 300),
    "15m": Timeframe("15m", 900),
    "30m": Timeframe("30m", 1_800),
    "1h": Timeframe("1h", 3_600),
    "1d": Timeframe("1d", 86_400),
    "1wk": Timeframe("1wk", 0),
    "1mo": Timeframe("1mo", 0),
}

_TIMEFRAME_ALIASES = {
    "m1": "1m", "m5": "5m", "m15": "15m", "m30": "30m",
    "h1": "1h", "60m": "1h", "d1": "1d", "daily": "1d", "day": "1d",
    "w1": "1wk", "1w": "1wk", "weekly": "1wk", "monthly": "1mo",
}

_PANDAS_FREQ = {
    "1m": "1min", "2m": "2min", "5m": "5min", "15m": "15min",
    "30m": "30min", "1h": "1h", "1d": "1D", "1wk": "1W", "1mo": "1MS",
}


@dataclass(frozen=True)
class SessionSpec:
    """Horario de pregao de um instrumento, em hora local da bolsa.

    Os horarios sao "wall clock" no fuso ``timezone`` (America/Sao_Paulo
    para a B3). ``pre_open`` e a fase de leilao/pre-abertura, que NAO conta
    como negociacao continua.
    """

    timezone: str
    open: dt.time
    close: dt.time
    pre_open: dt.time | None = None
    closing_call: tuple[dt.time, dt.time] | None = None
    after_market: tuple[dt.time, dt.time] | None = None
    settlement_window: tuple[dt.time, dt.time] | None = None
    # Mercado 24h (ex.: FX spot). Quando True, contains() ignora open/close.
    continuous_24h: bool = False
    source: str = ""

    def contains(self, local_time: dt.time, *, include_after_market: bool = False) -> bool:
        if self.continuous_24h:
            return True
        if self.open <= local_time < self.close:
            return True
        if include_after_market and self.after_market is not None:
            start, end = self.after_market
            return start <= local_time < end
        return False


@dataclass(frozen=True)
class InstrumentSpec:
    """Metadados do instrumento -- o que o pipeline precisa pra dimensionar
    posicao, converter pontos em reais e saber quando o mercado abre."""

    symbol: str                      # simbolo canonico do B3Base (ex.: "WDO")
    name: str
    asset_class: AssetClass
    exchange: str                    # "B3", "YAHOO"
    currency: str                    # moeda em que o PnL e liquidado
    tick_size: float                 # menor variacao de preco, em pontos
    multiplier: float                # valor financeiro de 1 ponto, por contrato
    session: SessionSpec
    lot_size: float = 1.0
    quote_convention: str = ""
    vendor_symbols: Mapping[str, str] = field(default_factory=dict)
    is_proxy: bool = False           # True => nao e o instrumento negociavel
    proxy_of: str | None = None
    notes: str = ""

    @property
    def tick_value(self) -> float:
        """Valor financeiro de 1 tick, por contrato, em ``currency``."""
        return self.tick_size * self.multiplier

    def vendor_symbol(self, vendor: str) -> str:
        try:
            return self.vendor_symbols[vendor]
        except KeyError:
            raise KeyError(
                f"instrumento {self.symbol!r} nao tem simbolo mapeado para "
                f"o vendor {vendor!r}"
            ) from None

    def points_to_cash(self, points: float, contracts: float = 1.0) -> float:
        return points * self.multiplier * contracts


@dataclass
class MarketData:
    """Container canonico devolvido por TODOS os adaptadores."""

    symbol: str
    timeframe: Timeframe
    df: pd.DataFrame
    instrument: InstrumentSpec
    source: str
    fetched_at: dt.datetime = field(
        default_factory=lambda: dt.datetime.now(dt.timezone.utc)
    )
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.timeframe = Timeframe.parse(self.timeframe)
        self.df = validate_ohlcv(self.df)

    # ------------------------------------------------------------------ dunder
    def __len__(self) -> int:
        return len(self.df)

    def __repr__(self) -> str:
        if len(self.df):
            span = (
                f"{self.df.index[0]:%Y-%m-%d %H:%M}Z -> "
                f"{self.df.index[-1]:%Y-%m-%d %H:%M}Z"
            )
        else:
            span = "vazio"
        return (
            f"<MarketData {self.symbol} {self.timeframe} n={len(self.df)} "
            f"[{span}] src={self.source}>"
        )

    # ------------------------------------------------------------------ views
    @property
    def start(self) -> pd.Timestamp | None:
        return self.df.index[0] if len(self.df) else None

    @property
    def end(self) -> pd.Timestamp | None:
        return self.df.index[-1] if len(self.df) else None

    @property
    def is_proxy(self) -> bool:
        return self.instrument.is_proxy

    def local(self, timezone: str | None = None) -> pd.DataFrame:
        """Mesmo DataFrame com o indice convertido pro fuso da bolsa.

        Uso: inspecao/plot. O formato de troca continua sendo UTC.
        """
        tz = timezone or self.instrument.session.timezone
        out = self.df.copy()
        out.index = out.index.tz_convert(tz)
        return out

    def slice(self, start: Any = None, end: Any = None) -> "MarketData":
        idx = self.df.index
        mask = pd.Series(True, index=range(len(idx)))
        if start is not None:
            mask &= idx >= pd.Timestamp(start, tz="UTC")
        if end is not None:
            mask &= idx <= pd.Timestamp(end, tz="UTC")
        return dataclasses.replace(self, df=self.df.loc[mask.to_numpy()])

    # ------------------------------------------------------------------ io
    def to_csv(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.df.to_csv(path, index_label=INDEX_NAME)
        return path

    @classmethod
    def from_csv(
        cls,
        path: str | Path,
        *,
        symbol: str,
        timeframe: "Timeframe | str",
        instrument: InstrumentSpec,
        source: str = "csv",
        meta: dict[str, Any] | None = None,
    ) -> "MarketData":
        df = pd.read_csv(path, index_col=INDEX_NAME, parse_dates=[INDEX_NAME])
        return cls(
            symbol=symbol,
            timeframe=Timeframe.parse(timeframe),
            df=df,
            instrument=instrument,
            source=source,
            meta=meta or {},
        )


def validate_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Normaliza e valida um DataFrame contra o contrato canonico.

    Devolve uma copia normalizada. Levanta :class:`SchemaError` quando a
    forma nao pode ser consertada sem adivinhar.
    """
    if not isinstance(df, pd.DataFrame):
        raise SchemaError(f"esperava DataFrame, recebi {type(df).__name__}")

    out = df.copy()
    out.columns = [str(c).strip().lower() for c in out.columns]

    missing = [c for c in OHLCV_COLUMNS if c not in out.columns]
    if missing:
        raise SchemaError(
            f"colunas obrigatorias ausentes: {missing}. "
            f"Presentes: {list(out.columns)}"
        )
    out = out.loc[:, list(OHLCV_COLUMNS)]

    if not isinstance(out.index, pd.DatetimeIndex):
        raise SchemaError(
            f"indice precisa ser DatetimeIndex, e {type(out.index).__name__}"
        )
    if out.index.tz is None:
        raise SchemaError(
            "indice precisa ser tz-aware em UTC; faca tz_localize antes de "
            "construir o MarketData (o adaptador e quem decide a convencao "
            "de fuso, nao o container)"
        )
    out.index = out.index.tz_convert("UTC")
    out.index.name = INDEX_NAME

    if not out.index.is_monotonic_increasing:
        out = out.sort_index()
    dupes = int(out.index.duplicated().sum())
    if dupes:
        raise SchemaError(f"indice tem {dupes} timestamp(s) duplicado(s)")

    for col in OHLCV_COLUMNS:
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")

    return out
