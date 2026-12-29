"""Adaptador MetaTrader 5 -- WDO/WIN intradiario (o teste REAL do WDO).

Status: SCAFFOLD FUNCIONAL, NAO CONECTADO.
=========================================
A estrutura, o mapeamento de simbolos, a conversao de timeframe e a
normalizacao para o formato canonico estao prontas e testadas. O que falta
e exclusivamente a conexao com uma corretora, que depende do usuario -- ver
:meth:`MT5Adapter.setup_instructions` e docs/MT5_SETUP.md.

Enquanto nao houver conexao, o adaptador **nao quebra**: ``is_available()``
devolve ``False``, ``health()`` lista as pendencias e ``fetch()`` levanta
:class:`AdapterUnavailable` com a instrucao de setup. Combinado com
:class:`~b3base.adapters.base.AdapterChain`, o pipeline segue rodando no
proxy do Yahoo ate a conta estar de pe.

Por que MT5 e nao Yahoo para WDO
--------------------------------
O Yahoo nao publica contratos futuros da B3. O MT5 de corretora brasileira
publica: WDO/WIN por vencimento e as series continuas ``WDO$``/``WIN$``,
com 1 minuto real, volume e book. E a unica fonte gratuita pratica do
contrato que efetivamente sera operado.

Pacote oficial: ``MetaTrader5`` (MetaQuotes), Windows, Python 64-bit.
https://pypi.org/project/MetaTrader5/
"""

from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

from ..instruments import INSTRUMENTS, get_instrument
from ..models import InstrumentSpec, MarketData, Timeframe
from .base import (
    AdapterHealth,
    AdapterUnavailable,
    MarketDataAdapter,
    NoDataReturned,
    SymbolNotSupported,
    TimeframeNotSupported,
)

__all__ = [
    "MT5Adapter",
    "MT5Config",
    "FUTURES_MONTH_CODES",
    "contract_symbol",
    "mt5_is_installed",
]

#: Codigos de mes dos futuros (padrao internacional, usado pela B3).
FUTURES_MONTH_CODES = {
    1: "F", 2: "G", 3: "H", 4: "J", 5: "K", 6: "M",
    7: "N", 8: "Q", 9: "U", 10: "V", 11: "X", 12: "Z",
}

#: Meses de vencimento por produto. WDO vence todo mes; WIN so nos pares.
EXPIRY_MONTHS = {
    "WDO": tuple(range(1, 13)),
    "DOL": tuple(range(1, 13)),
    "WIN": (2, 4, 6, 8, 10, 12),
    "IND": (2, 4, 6, 8, 10, 12),
}

#: Barras por chamada; bem abaixo do "Max. barras no grafico" padrao (100.000).
_PAGE_BARS = 10_000

#: Timeframe canonico -> nome do atributo no pacote MetaTrader5.
_MT5_TIMEFRAME_ATTR = {
    "1m": "TIMEFRAME_M1",
    "2m": "TIMEFRAME_M2",
    "5m": "TIMEFRAME_M5",
    "15m": "TIMEFRAME_M15",
    "30m": "TIMEFRAME_M30",
    "1h": "TIMEFRAME_H1",
    "1d": "TIMEFRAME_D1",
    "1wk": "TIMEFRAME_W1",
    "1mo": "TIMEFRAME_MN1",
}


def mt5_is_installed() -> bool:
    """O pacote ``MetaTrader5`` esta importavel neste ambiente?"""
    try:
        import MetaTrader5  # noqa: F401
    except Exception:
        return False
    return True


def contract_symbol(base: str, year: int, month: int) -> str:
    """Monta o codigo do contrato por vencimento, ex.: ``WDOZ26``.

    >>> contract_symbol("WDO", 2026, 12)
    'WDOZ26'
    """
    base = base.strip().upper()
    valid = EXPIRY_MONTHS.get(base)
    if valid is not None and month not in valid:
        raise ValueError(
            f"{base} nao vence no mes {month}. Vencimentos validos: {valid}"
        )
    return f"{base}{FUTURES_MONTH_CODES[month]}{year % 100:02d}"


@dataclass
class MT5Config:
    """Parametros de conexao com o terminal MetaTrader 5.

    Segredos NAO ficam no codigo. O padrao le do ambiente:

    ====================== =======================================
    variavel de ambiente   conteudo
    ====================== =======================================
    ``B3BASE_MT5_LOGIN``   numero da conta (int)
    ``B3BASE_MT5_PASSWORD`` senha da conta
    ``B3BASE_MT5_SERVER``  nome do servidor da corretora
    ``B3BASE_MT5_PATH``    caminho do terminal64.exe (opcional)
    ====================== =======================================

    Com o terminal ja aberto e logado, nada disso e obrigatorio:
    ``mt5.initialize()`` anexa na sessao existente.
    """

    login: int | None = None
    password: str | None = None
    server: str | None = None
    terminal_path: str | None = None
    timeout_ms: int = 60_000
    portable: bool = False
    #: Usar series continuas (WDO$) em vez de vencimento especifico.
    use_continuous: bool = True

    @classmethod
    def from_env(cls, **overrides: Any) -> "MT5Config":
        login = os.getenv("B3BASE_MT5_LOGIN")
        cfg = cls(
            login=int(login) if login and login.isdigit() else None,
            password=os.getenv("B3BASE_MT5_PASSWORD"),
            server=os.getenv("B3BASE_MT5_SERVER"),
            terminal_path=os.getenv("B3BASE_MT5_PATH"),
        )
        for key, value in overrides.items():
            setattr(cfg, key, value)
        return cfg

    @property
    def has_credentials(self) -> bool:
        return bool(self.login and self.password and self.server)

    def __repr__(self) -> str:  # nao vaza senha em log
        return (
            f"MT5Config(login={self.login}, server={self.server!r}, "
            f"password={'***' if self.password else None}, "
            f"terminal_path={self.terminal_path!r}, "
            f"use_continuous={self.use_continuous})"
        )


class MT5Adapter(MarketDataAdapter):
    """Adaptador de leitura do MetaTrader 5 para WDO/WIN/DOL/IND.

    >>> adapter = MT5Adapter()
    >>> adapter.is_available()          # sem MT5 instalado
    False
    >>> print(adapter.health())         # diz exatamente o que falta
    """

    name = "mt5"
    vendor = "mt5"

    def __init__(
        self,
        config: MT5Config | None = None,
        *,
        symbol_overrides: dict[str, str] | None = None,
    ) -> None:
        self.config = config or MT5Config.from_env()
        self.symbol_overrides = dict(symbol_overrides or {})
        self._connected = False
        self._mt5: Any = None
        self._last_error: str = ""

    # ------------------------------------------------------- HOOK: conexao
    def connect(self) -> bool:
        """>>> HOOK "CONECTE SUA CORRETORA" <<<

        Abre (ou anexa em) o terminal MT5. Devolve ``True`` se conectou.
        Nao levanta excecao: falha de conexao e estado esperado aqui.

        Ordem de tentativa:

        1. ``mt5.initialize(path=...)`` -- anexa no terminal ja aberto;
        2. se houver credenciais, ``mt5.initialize(login=..., password=...,
           server=...)`` -- faz o login programatico.
        """
        if self._connected:
            return True
        if not mt5_is_installed():
            self._last_error = (
                "pacote MetaTrader5 nao instalado (pip install MetaTrader5; "
                "Windows + Python 64-bit)"
            )
            return False

        import MetaTrader5 as mt5

        self._mt5 = mt5
        kwargs: dict[str, Any] = {"timeout": self.config.timeout_ms}
        if self.config.terminal_path:
            kwargs["path"] = self.config.terminal_path
        if self.config.portable:
            kwargs["portable"] = True
        if self.config.has_credentials:
            kwargs.update(
                login=self.config.login,
                password=self.config.password,
                server=self.config.server,
            )

        try:
            ok = bool(mt5.initialize(**kwargs))
        except Exception as exc:  # o pacote pode estourar em ambiente errado
            self._last_error = f"mt5.initialize() falhou: {exc}"
            return False

        if not ok:
            code, desc = mt5.last_error()
            self._last_error = f"mt5.initialize() retornou False: [{code}] {desc}"
            return False

        self._connected = True
        self._last_error = ""
        return True

    def disconnect(self) -> None:
        if self._connected and self._mt5 is not None:
            self._mt5.shutdown()
        self._connected = False

    def __enter__(self) -> "MT5Adapter":
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.disconnect()

    # ------------------------------------------------------------ capacidade
    def is_available(self) -> bool:
        """Nunca levanta excecao -- e isso que permite o fallback gracioso."""
        try:
            return self.connect()
        except Exception as exc:  # pragma: no cover - defensivo
            self._last_error = str(exc)
            return False

    def health(self) -> AdapterHealth:
        if not mt5_is_installed():
            return AdapterHealth(
                name=self.name,
                available=False,
                detail="pacote MetaTrader5 nao instalado",
                requirements=self.setup_instructions(),
            )
        if not self.is_available():
            return AdapterHealth(
                name=self.name,
                available=False,
                detail=self._last_error or "terminal MT5 nao conectado",
                requirements=self.setup_instructions(),
            )
        info = self._mt5.account_info()
        term = self._mt5.terminal_info()
        detail = "conectado"
        if info is not None:
            detail = (
                f"conectado: conta {info.login} @ {info.server} "
                f"({info.company}), moeda {info.currency}"
            )
        elif term is not None:
            detail = f"terminal conectado ({term.name}), sem conta logada"
        return AdapterHealth(name=self.name, available=True, detail=detail)

    @staticmethod
    def setup_instructions() -> tuple[str, ...]:
        """O que o usuario precisa fazer para ligar esta fonte."""
        return (
            "Abrir conta (pode ser demo) numa corretora BR com MetaTrader 5: "
            "XP, Clear, Rico, Modal, Genial, BTG, Terra -- todas oferecem MT5.",
            "Instalar o terminal MetaTrader 5 da corretora e logar nele.",
            "Habilitar os simbolos no Market Watch: clique direito > Simbolos > "
            "B3 > WDO$ / WIN$ (continuos) e/ou o vencimento corrente "
            "(ex.: WDOZ26). Simbolo nao habilitado nao devolve historico.",
            "No terminal: Ferramentas > Opcoes > Graficos > 'Max. barras no "
            "grafico' = Ilimitado, e abrir o grafico de M1 rolando pra tras "
            "para forcar o download do historico do servidor.",
            "pip install MetaTrader5 (Windows, Python 64-bit).",
            "Opcional -- login programatico: exportar B3BASE_MT5_LOGIN, "
            "B3BASE_MT5_PASSWORD, B3BASE_MT5_SERVER "
            "(com o terminal ja logado nao e necessario).",
            "Validar: python -m b3base.cli health",
        )

    def supported_timeframes(self) -> tuple[Timeframe, ...]:
        return tuple(Timeframe.parse(c) for c in _MT5_TIMEFRAME_ATTR)

    def max_lookback(self, timeframe: "Timeframe | str") -> dt.timedelta | None:
        # Depende do historico que a corretora publica (tipicamente anos de
        # M1 nos continuos). Sem limite imposto pelo adaptador.
        return None

    # -------------------------------------------------------------- simbolos
    def resolve_instrument(self, symbol: str) -> InstrumentSpec:
        key = symbol.strip().upper()
        base = _strip_contract_suffix(key)
        if base in INSTRUMENTS and INSTRUMENTS[base].exchange == "B3":
            spec = INSTRUMENTS[base]
            if spec.is_proxy:
                raise SymbolNotSupported(
                    f"{base} e um proxy a vista; no MT5 use o contrato "
                    f"({spec.proxy_of})."
                )
            return spec
        try:
            spec = get_instrument(base)
        except KeyError:
            raise SymbolNotSupported(
                f"simbolo {symbol!r} nao reconhecido para MT5. "
                f"Use WDO, WIN, DOL, IND (ou um vencimento como WDOZ26)."
            ) from None
        if spec.is_proxy:
            raise SymbolNotSupported(f"{base} e proxy; MT5 negocia o contrato real.")
        return spec

    def broker_symbol(self, symbol: str) -> str:
        """Simbolo como a corretora publica no MT5.

        ``WDO`` -> ``WDO$`` (continuo) quando ``config.use_continuous``;
        ``WDOZ26`` passa direto. ``symbol_overrides`` cobre corretoras que
        nomeiam diferente (algumas usam ``WDO$N`` ou ``WDO$D``).
        """
        key = symbol.strip().upper()
        if key in self.symbol_overrides:
            return self.symbol_overrides[key]
        if _strip_contract_suffix(key) != key:
            return key  # ja e um vencimento especifico
        spec = self.resolve_instrument(key)
        if self.config.use_continuous:
            return spec.vendor_symbols.get("mt5", f"{spec.symbol}$")
        raise ValueError(
            f"use_continuous=False exige vencimento explicito para {key} "
            f"(ex.: {contract_symbol(spec.symbol, dt.date.today().year, 12)})"
        )

    def contracts(self, base: str) -> dict[str, bool]:
        """Vencimentos de ``base`` no servidor -> ja estava visivel no Market Watch?

        So contratos simples (``WINZ26``); opcoes e estrategias de rolagem ficam fora.
        """
        if not self.is_available():
            raise AdapterUnavailable(self._last_error or "terminal MT5 indisponivel")
        base = base.strip().upper()
        return {
            s.name: bool(s.visible)
            for s in (self._mt5.symbols_get(f"{base}*") or ())
            if s.name != base and _strip_contract_suffix(s.name) == base and "$" not in s.name
        }

    def max_bars(self) -> int:
        """Limite "Max. barras no grafico" do terminal, que vale tambem para o Python."""
        if not self.is_available():
            raise AdapterUnavailable(self._last_error or "terminal MT5 indisponivel")
        return int(self._mt5.terminal_info().maxbars)

    def hide(self, symbol: str) -> None:
        """Tira o simbolo do Market Watch (o terminal recusa se houver grafico aberto)."""
        if self._connected:
            self._mt5.symbol_select(symbol, False)

    def _latest_rates(self, broker_symbol: str, mt5_tf: Any, count: int) -> Any:
        """Ultimas ``count`` barras, em blocos: o terminal recusa pedidos grandes demais.

        Se chegar barra nova entre dois blocos eles se sobrepoem, nunca deixam buraco;
        a repeticao sai em ``_normalize_mt5_rates``.
        """
        parts: list[Any] = []
        have = 0
        while have < count:
            n = min(_PAGE_BARS, count - have)
            rates = self._mt5.copy_rates_from_pos(broker_symbol, mt5_tf, have, n)
            if rates is None or len(rates) == 0:
                break
            parts.append(rates)
            have += len(rates)
            if len(rates) < n:
                break
        return np.concatenate(parts[::-1]) if parts else None

    # ----------------------------------------------------------------- fetch
    def fetch(
        self,
        symbol: str,
        timeframe: "Timeframe | str" = "5m",
        *,
        start=None,
        end=None,
        limit: int | None = None,
    ) -> MarketData:
        tf = Timeframe.parse(timeframe)
        if tf.code not in _MT5_TIMEFRAME_ATTR:
            raise TimeframeNotSupported(f"MT5 nao expoe o timeframe {tf.code}")

        spec = self.resolve_instrument(symbol)
        broker_sym = self.broker_symbol(symbol)

        if not self.is_available():
            raise AdapterUnavailable(
                "MetaTrader 5 nao conectado -- "
                f"{self._last_error or 'terminal indisponivel'}.\n"
                "Pendencias:\n"
                + "\n".join(f"  - {r}" for r in self.setup_instructions())
                + "\n\nAte la, use YahooAdapter (proxy a vista) ou monte um "
                "AdapterChain([MT5Adapter(), YahooAdapter()])."
            )

        mt5 = self._mt5
        mt5_tf = getattr(mt5, _MT5_TIMEFRAME_ATTR[tf.code])

        if not mt5.symbol_select(broker_sym, True):
            code, desc = mt5.last_error()
            raise SymbolNotSupported(
                f"simbolo {broker_sym!r} nao habilitado no Market Watch "
                f"[{code}] {desc}. Habilite no terminal (ver setup_instructions)."
            )

        if start is None and end is None:
            rates = self._latest_rates(broker_sym, mt5_tf, limit or 5_000)
        else:
            start_dt = _to_naive_utc(start) if start is not None else dt.datetime(2000, 1, 1)
            end_dt = _to_naive_utc(end) if end is not None else dt.datetime.utcnow()
            rates = mt5.copy_rates_range(broker_sym, mt5_tf, start_dt, end_dt)

        if rates is None or len(rates) == 0:
            code, desc = mt5.last_error()
            raise NoDataReturned(
                f"MT5 nao devolveu barras para {broker_sym} ({tf.code}) "
                f"[{code}] {desc}. Verifique se o historico foi baixado no "
                "terminal (abrir o grafico e rolar pra tras)."
            )

        df = _normalize_mt5_rates(rates)
        if limit is not None and len(df) > limit:
            df = df.iloc[-limit:]

        return MarketData(
            symbol=spec.symbol,
            timeframe=tf,
            df=df,
            instrument=spec,
            source=f"mt5:{broker_sym}",
            meta={
                "broker_symbol": broker_sym,
                "continuous": self.config.use_continuous,
                "timestamp_convention": "inicio do candle, tz-aware UTC",
                "is_proxy": False,
                "mt5_server_time_note": (
                    "As barras do MT5 vem no horario do SERVIDOR da corretora. "
                    "Assumimos que esse horario e UTC-equivalente ao publicado; "
                    "valide contra o horario de abertura (09:00 BRT) na primeira "
                    "conexao e ajuste server_tz se necessario."
                ),
            },
        )


def _strip_contract_suffix(symbol: str) -> str:
    """``WDOZ26`` -> ``WDO``; ``WDO$`` -> ``WDO``; ``WDO`` -> ``WDO``."""
    key = symbol.strip().upper().rstrip("$")
    for base in ("WDO", "WIN", "DOL", "IND"):
        if key.startswith(base):
            rest = key[len(base):]
            if rest == "" or (
                len(rest) == 3
                and rest[0] in FUTURES_MONTH_CODES.values()
                and rest[1:].isdigit()
            ):
                return base
    return key


def _to_naive_utc(value: Any) -> dt.datetime:
    """MT5 espera datetime naive interpretado como hora do servidor."""
    ts = pd.Timestamp(value)
    if ts.tz is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts.to_pydatetime()


def _normalize_mt5_rates(rates: Any) -> pd.DataFrame:
    """Array estruturado do MT5 -> DataFrame canonico.

    O MT5 devolve ``time`` (epoch em segundos, hora do servidor),
    ``open/high/low/close``, ``tick_volume``, ``spread``, ``real_volume``.
    Usamos ``real_volume`` quando existe (a B3 publica volume real) e caimos
    para ``tick_volume`` quando nao.
    """
    df = pd.DataFrame(rates)
    if "time" not in df.columns:
        raise NoDataReturned(f"resposta do MT5 sem coluna 'time': {list(df.columns)}")

    df.index = pd.to_datetime(df["time"], unit="s", utc=True)
    df.index.name = "timestamp"

    real = df.get("real_volume")
    tick = df.get("tick_volume")
    if real is not None and float(pd.Series(real).fillna(0).sum()) > 0:
        volume = real
    elif tick is not None:
        volume = tick
    else:
        volume = 0.0
    df["volume"] = volume

    out = df.loc[:, ["open", "high", "low", "close", "volume"]].astype("float64")
    return out[~out.index.duplicated(keep="last")].sort_index()
