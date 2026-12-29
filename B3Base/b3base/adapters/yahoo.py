"""Adaptador Yahoo Finance (via ``yfinance``).

Cobre USD/BRL a vista (``USDBRL=X``), Ibovespa (``^BVSP``) e acoes da B3
(``PETR4.SA``). NAO cobre WDO/WIN: o Yahoo nao publica os contratos futuros
da B3. Para WDO/WIN use o :mod:`b3base.adapters.mt5`.

>>> USD/BRL do Yahoo e PROXY do WDO, nao o contrato. Ver b3base.instruments.

Limites reais da API do Yahoo (aplicados e validados aqui)
----------------------------------------------------------
======== ==================== ==========================================
interval historico maximo      observacao
======== ==================== ==========================================
1m       7 dias por requisicao ~30 dias de historico total disponivel
2m/5m/   60 dias               limite rigido; pedidos maiores sao
15m/30m                        truncados silenciosamente pelo Yahoo
1h       730 dias (~2 anos)    limite rigido
1d/1wk/  historico completo    decadas, conforme o ativo
1mo
======== ==================== ==========================================

Consequencia pratica para pesquisa: **nao da pra fazer backtest
intradiario longo com Yahoo.** 60 dias de 5m e ruido amostral para
validar uma estrategia de WDO. O Yahoo serve para (a) prova de
encanamento, (b) contexto diario/macro de varios anos, (c) features de
regime. O intradiario serio vem do MT5.

Referencia dos limites: documentacao publica do endpoint
``query2.finance.yahoo.com/v8/finance/chart`` refletida no ``yfinance``
(https://github.com/ranaroussi/yfinance) -- os limites sao impostos pelo
servidor do Yahoo, nao pela biblioteca.
"""

from __future__ import annotations

import datetime as dt
import warnings
from typing import Any

import pandas as pd

from ..instruments import IBOV, USDBRL, b3_equity, get_instrument
from ..models import InstrumentSpec, MarketData, Timeframe
from .base import (
    AdapterHealth,
    AdapterUnavailable,
    LookbackExceeded,
    MarketDataAdapter,
    NoDataReturned,
    SymbolNotSupported,
    TimeframeNotSupported,
)

__all__ = ["YahooAdapter", "YAHOO_MAX_LOOKBACK_DAYS"]

#: Limite de historico do Yahoo, em dias, por intervalo.
YAHOO_MAX_LOOKBACK_DAYS: dict[str, int | None] = {
    "1m": 7,
    "2m": 60,
    "5m": 60,
    "15m": 60,
    "30m": 60,
    "1h": 730,
    "1d": None,
    "1wk": None,
    "1mo": None,
}

_SUPPORTED = tuple(YAHOO_MAX_LOOKBACK_DAYS)

#: Simbolos canonicos do B3Base que o Yahoo consegue atender.
_SYMBOL_MAP: dict[str, InstrumentSpec] = {
    "USDBRL": USDBRL,
    "USDBRL=X": USDBRL,
    "IBOV": IBOV,
    "^BVSP": IBOV,
}

#: Futuros da B3 que o Yahoo NAO tem -- erro explicito em vez de silencio.
_NOT_ON_YAHOO = {
    "WDO": "USDBRL",
    "DOL": "USDBRL",
    "WIN": "IBOV",
    "IND": "IBOV",
}


class YahooAdapter(MarketDataAdapter):
    """Adaptador de leitura do Yahoo Finance.

    Parameters
    ----------
    strict_lookback:
        ``True`` (padrao) levanta :class:`LookbackExceeded` quando o periodo
        pedido excede o limite do Yahoo. ``False`` apenas encurta o pedido e
        emite um aviso. O padrao e estrito de proposito: truncamento
        silencioso vira backtest com janela errada.
    auto_adjust:
        Ajuste por proventos/splits. Relevante so para acoes ``.SA``.
    """

    name = "yahoo"
    vendor = "yahoo"

    def __init__(self, *, strict_lookback: bool = True, auto_adjust: bool = True) -> None:
        self.strict_lookback = strict_lookback
        self.auto_adjust = auto_adjust

    # ------------------------------------------------------------ capacidade
    def is_available(self) -> bool:
        try:
            import yfinance  # noqa: F401
        except Exception:
            return False
        return True

    def health(self) -> AdapterHealth:
        try:
            import yfinance
        except Exception as exc:
            return AdapterHealth(
                name=self.name,
                available=False,
                detail=f"pacote yfinance nao importavel: {exc}",
                requirements=("pip install yfinance",),
            )
        return AdapterHealth(
            name=self.name,
            available=True,
            detail=f"yfinance {getattr(yfinance, '__version__', '?')}",
        )

    def supported_timeframes(self) -> tuple[Timeframe, ...]:
        return tuple(Timeframe.parse(c) for c in _SUPPORTED)

    def max_lookback(self, timeframe: "Timeframe | str") -> dt.timedelta | None:
        tf = Timeframe.parse(timeframe)
        days = YAHOO_MAX_LOOKBACK_DAYS.get(tf.code)
        return None if days is None else dt.timedelta(days=days)

    # -------------------------------------------------------------- simbolos
    def resolve_instrument(self, symbol: str) -> InstrumentSpec:
        key = symbol.strip().upper()
        if key in _NOT_ON_YAHOO:
            raise SymbolNotSupported(
                f"o Yahoo nao publica o contrato futuro {key} da B3. "
                f"Use o proxy {_NOT_ON_YAHOO[key]!r} (a vista, com as ressalvas "
                f"de b3base.instruments) ou o adaptador MT5 para o contrato real."
            )
        if key in _SYMBOL_MAP:
            return _SYMBOL_MAP[key]
        if key.endswith(".SA"):
            return b3_equity(key)
        try:
            return get_instrument(key)
        except KeyError:
            raise SymbolNotSupported(
                f"simbolo {symbol!r} nao mapeado para o Yahoo. Suportados: "
                "USDBRL, IBOV, ou qualquer ticker .SA da B3."
            ) from None

    def yahoo_ticker(self, symbol: str) -> str:
        spec = self.resolve_instrument(symbol)
        return spec.vendor_symbol("yahoo")

    # ----------------------------------------------------------------- fetch
    def fetch(
        self,
        symbol: str,
        timeframe: "Timeframe | str" = "1d",
        *,
        start=None,
        end=None,
        limit: int | None = None,
    ) -> MarketData:
        if not self.is_available():
            raise AdapterUnavailable(
                "yfinance nao esta instalado. Rode: pip install yfinance"
            )
        import yfinance as yf

        tf = Timeframe.parse(timeframe)
        if tf.code not in YAHOO_MAX_LOOKBACK_DAYS:
            raise TimeframeNotSupported(
                f"Yahoo nao suporta {tf.code}. Suportados: {', '.join(_SUPPORTED)}"
            )

        spec = self.resolve_instrument(symbol)
        ticker = spec.vendor_symbol("yahoo")
        start_ts, end_ts, clamped = self._resolve_period(tf, start, end)

        raw = yf.download(
            ticker,
            start=start_ts.date() if start_ts is not None else None,
            end=(end_ts + dt.timedelta(days=1)).date() if end_ts is not None else None,
            period=None if start_ts is not None else "max",
            interval=tf.code,
            auto_adjust=self.auto_adjust,
            progress=False,
            threads=False,
        )
        if raw is None or raw.empty:
            raise NoDataReturned(
                f"Yahoo devolveu vazio para {ticker} ({tf.code}, "
                f"{start_ts} -> {end_ts}). Confira o ticker e o periodo; "
                "intervalos intradiarios so tem historico recente."
            )

        df = _normalize_yahoo_frame(
            raw, ticker=ticker, session_timezone=spec.session.timezone
        )
        if limit is not None and len(df) > limit:
            df = df.iloc[-limit:]

        meta: dict[str, Any] = {
            "yahoo_ticker": ticker,
            "interval": tf.code,
            "auto_adjust": self.auto_adjust,
            "max_lookback_days": YAHOO_MAX_LOOKBACK_DAYS[tf.code],
            "timestamp_convention": (
                "inicio do candle, tz-aware UTC"
                if tf.is_intraday
                else f"data da sessao as 00:00 {spec.session.timezone}, "
                "convertida para UTC (o diario do Yahoo nao tem hora)"
            ),
            "is_proxy": spec.is_proxy,
        }
        if spec.is_proxy:
            meta["proxy_warning"] = (
                f"{spec.symbol} e proxy a vista de {spec.proxy_of}; nao use para "
                "PnL nem custo de execucao do contrato futuro."
            )
        if clamped:
            meta["lookback_clamped_to_days"] = YAHOO_MAX_LOOKBACK_DAYS[tf.code]

        return MarketData(
            symbol=spec.symbol,
            timeframe=tf,
            df=df,
            instrument=spec,
            source=f"yahoo:{ticker}",
            meta=meta,
        )

    # ------------------------------------------------------------- internos
    def _resolve_period(
        self, tf: Timeframe, start, end
    ) -> tuple[pd.Timestamp | None, pd.Timestamp | None, bool]:
        """Resolve e valida a janela pedida contra o limite do Yahoo."""
        max_days = YAHOO_MAX_LOOKBACK_DAYS[tf.code]
        end_ts = pd.Timestamp(end) if end is not None else None
        start_ts = pd.Timestamp(start) if start is not None else None

        if max_days is None:
            return start_ts, end_ts, False

        # Margem de 1 dia: o Yahoo mede a janela a partir do instante atual,
        # nao da meia-noite. Pedir exatamente max_days a partir de 00:00 cai
        # fora do limite e o servidor recusa a requisicao inteira.
        now = pd.Timestamp.now("UTC").tz_localize(None).normalize()
        earliest = now - pd.Timedelta(days=max_days - 1)

        if start_ts is None:
            return earliest, end_ts, False

        if start_ts < earliest:
            msg = (
                f"o Yahoo so entrega {max_days} dias de historico em {tf.code}; "
                f"pedido comeca em {start_ts.date()} (limite: {earliest.date()})"
            )
            if self.strict_lookback:
                raise LookbackExceeded(
                    msg + ". Passe strict_lookback=False para encurtar "
                    "automaticamente, ou use o MT5 para historico intradiario longo."
                )
            warnings.warn(msg + " -- periodo encurtado.", stacklevel=3)
            return earliest, end_ts, True

        return start_ts, end_ts, False


def _normalize_yahoo_frame(
    raw: pd.DataFrame, *, ticker: str, session_timezone: str
) -> pd.DataFrame:
    """Converte a saida do yfinance para o formato canonico do B3Base."""
    df = raw.copy()

    # yfinance >= 0.2 devolve MultiIndex (Price, Ticker) mesmo com 1 ticker.
    if isinstance(df.columns, pd.MultiIndex):
        if ticker in df.columns.get_level_values(-1):
            df = df.xs(ticker, axis=1, level=-1)
        else:
            df.columns = df.columns.get_level_values(0)

    df.columns = [str(c).strip().lower().replace(" ", "_") for c in df.columns]
    df = df.rename(columns={"adj_close": "adj_close"})

    missing = [c for c in ("open", "high", "low", "close") if c not in df.columns]
    if missing:
        raise NoDataReturned(
            f"resposta do Yahoo para {ticker} sem colunas {missing}: "
            f"{list(df.columns)}"
        )
    if "volume" not in df.columns:
        df["volume"] = 0.0

    df = df.loc[:, ["open", "high", "low", "close", "volume"]]

    idx = pd.DatetimeIndex(df.index)
    if idx.tz is None:
        # Diario+: o Yahoo devolve a data da sessao sem hora. Ancoramos em
        # 00:00 no fuso DA BOLSA e so entao convertemos para UTC.
        #
        # Ancorar direto em 00:00 UTC seria mais simples e esta errado: ao
        # converter de volta para America/Sao_Paulo (UTC-3), 2024-01-05
        # 00:00Z vira 2024-01-04 21:00, e a barra passa a ser atribuida ao
        # pregao anterior. Todo agrupamento por sessao sairia deslocado em
        # um dia.
        idx = idx.tz_localize(session_timezone).tz_convert("UTC")
    else:
        idx = idx.tz_convert("UTC")
    df.index = idx

    df = df[~df.index.duplicated(keep="last")].sort_index()
    # Candles sem negocio vem com OHLC todo NaN.
    df = df.dropna(subset=["open", "high", "low", "close"], how="all")
    return df
