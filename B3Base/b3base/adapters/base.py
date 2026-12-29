"""Contrato que todo adaptador de dados do B3Base implementa.

O pipeline do Econofisica so conhece esta interface. Trocar Yahoo por MT5,
ou plugar um terceiro fornecedor depois, nao deve exigir mudanca a jusante.
"""

from __future__ import annotations

import abc
import datetime as dt
from dataclasses import dataclass, field
from typing import Sequence

from ..models import InstrumentSpec, MarketData, Timeframe

__all__ = [
    "MarketDataAdapter",
    "AdapterError",
    "AdapterUnavailable",
    "SymbolNotSupported",
    "TimeframeNotSupported",
    "LookbackExceeded",
    "NoDataReturned",
    "AdapterHealth",
    "AdapterChain",
]


class AdapterError(RuntimeError):
    """Falha generica de adaptador."""


class AdapterUnavailable(AdapterError):
    """A fonte nao esta utilizavel agora (pacote ausente, sem conexao).

    Nao e bug: e o caso esperado do MT5 antes da corretora estar configurada.
    """


class SymbolNotSupported(AdapterError):
    pass


class TimeframeNotSupported(AdapterError):
    pass


class LookbackExceeded(AdapterError):
    """O periodo pedido ultrapassa o limite da fonte para aquele timeframe."""


class NoDataReturned(AdapterError):
    pass


@dataclass(frozen=True)
class AdapterHealth:
    """Diagnostico legivel de um adaptador -- use antes de montar o pipeline."""

    name: str
    available: bool
    detail: str = ""
    requirements: Sequence[str] = field(default_factory=tuple)

    def __str__(self) -> str:
        status = "OK" if self.available else "INDISPONIVEL"
        line = f"[{status}] {self.name}: {self.detail}"
        if not self.available and self.requirements:
            line += "\n  pendencias:\n" + "\n".join(
                f"    - {r}" for r in self.requirements
            )
        return line


class MarketDataAdapter(abc.ABC):
    """Interface unica de dados. Toda implementacao devolve ``MarketData``."""

    #: identificador curto usado em ``MarketData.source``
    name: str = "base"
    #: chave usada em ``InstrumentSpec.vendor_symbols``
    vendor: str = "base"

    # ------------------------------------------------------------ capacidade
    @abc.abstractmethod
    def is_available(self) -> bool:
        """A fonte pode ser usada agora? Nunca levanta excecao."""

    @abc.abstractmethod
    def health(self) -> AdapterHealth:
        """Diagnostico com o que falta pra fonte funcionar."""

    @abc.abstractmethod
    def supported_timeframes(self) -> tuple[Timeframe, ...]:
        ...

    def max_lookback(self, timeframe: Timeframe) -> dt.timedelta | None:
        """Janela maxima de historico. ``None`` = sem limite pratico."""
        return None

    def supports(self, symbol: str, timeframe: "Timeframe | str") -> bool:
        try:
            tf = Timeframe.parse(timeframe)
        except ValueError:
            return False
        if tf not in self.supported_timeframes():
            return False
        try:
            self.resolve_instrument(symbol)
        except (KeyError, SymbolNotSupported):
            return False
        return True

    # --------------------------------------------------------------- fetch
    @abc.abstractmethod
    def resolve_instrument(self, symbol: str) -> InstrumentSpec:
        """Simbolo canonico do B3Base -> :class:`InstrumentSpec`."""

    @abc.abstractmethod
    def fetch(
        self,
        symbol: str,
        timeframe: "Timeframe | str" = "1d",
        *,
        start: "dt.date | dt.datetime | str | None" = None,
        end: "dt.date | dt.datetime | str | None" = None,
        limit: int | None = None,
    ) -> MarketData:
        """Baixa OHLCV no formato canonico.

        ``start``/``end`` sao inclusivos-exclusivos no estilo pandas. Quando
        ambos sao ``None``, o adaptador usa a maior janela que a fonte
        permite para o timeframe.
        """

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"<{type(self).__name__} name={self.name!r}>"


class AdapterChain(MarketDataAdapter):
    """Tenta adaptadores em ordem e usa o primeiro disponivel.

    O uso pretendido e ``AdapterChain([MT5Adapter(), YahooAdapter()])``:
    quando a corretora do usuario estiver conectada, o WDO vem do MT5; ate la
    o pipeline continua rodando com o proxy do Yahoo, com
    ``MarketData.is_proxy == True`` sinalizando a degradacao.
    """

    name = "chain"
    vendor = "chain"

    def __init__(self, adapters: Sequence[MarketDataAdapter]) -> None:
        if not adapters:
            raise ValueError("AdapterChain precisa de pelo menos um adaptador")
        self.adapters = tuple(adapters)

    def is_available(self) -> bool:
        return any(a.is_available() for a in self.adapters)

    def health(self) -> AdapterHealth:
        details = " | ".join(
            f"{a.name}={'ok' if a.is_available() else 'off'}" for a in self.adapters
        )
        return AdapterHealth(
            name=self.name, available=self.is_available(), detail=details
        )

    def supported_timeframes(self) -> tuple[Timeframe, ...]:
        seen: dict[str, Timeframe] = {}
        for a in self.adapters:
            for tf in a.supported_timeframes():
                seen.setdefault(tf.code, tf)
        return tuple(seen.values())

    def resolve_instrument(self, symbol: str) -> InstrumentSpec:
        for adapter in self.adapters:
            try:
                return adapter.resolve_instrument(symbol)
            except (KeyError, SymbolNotSupported):
                continue
        raise SymbolNotSupported(f"nenhum adaptador da cadeia resolve {symbol!r}")

    def pick(self, symbol: str, timeframe: "Timeframe | str") -> MarketDataAdapter:
        for adapter in self.adapters:
            if adapter.is_available() and adapter.supports(symbol, timeframe):
                return adapter
        raise AdapterUnavailable(
            f"nenhum adaptador disponivel atende {symbol!r} em {timeframe}. "
            "Diagnostico:\n"
            + "\n".join(str(a.health()) for a in self.adapters)
        )

    def fetch(
        self,
        symbol: str,
        timeframe: "Timeframe | str" = "1d",
        *,
        start=None,
        end=None,
        limit: int | None = None,
    ) -> MarketData:
        adapter = self.pick(symbol, timeframe)
        data = adapter.fetch(symbol, timeframe, start=start, end=end, limit=limit)
        data.meta["resolved_by"] = adapter.name
        return data
