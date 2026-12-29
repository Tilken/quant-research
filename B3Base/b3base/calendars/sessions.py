"""Sessoes de negociacao da B3: horarios oficiais, validacao de timestamp
e segmentacao de candles em sessoes.

A B3 nao e 24/7. Qualquer feature que atravesse o fechamento (retorno,
volatilidade, media movel) precisa saber onde a sessao termina, senao o
gap overnight entra como se fosse variacao intradiaria.

Horarios oficiais (pagina de horarios do PUMA Trading System, B3)
-----------------------------------------------------------------
Futuro de dolar (DOL) e mini dolar (WDO)
    pre-abertura 08:55, negociacao 09:00-18:30,
    janela de ajuste 15:50-16:00.
    https://www.b3.com.br/pt_br/solucoes/plataformas/puma-trading-system/para-participantes-e-traders/horario-de-negociacao/derivativos/cambio-e-dolar-pronto/

Futuro de Ibovespa (IND) e mini indice (WIN)
    pre-abertura 08:55, negociacao 09:00-18:25, call de fechamento 18:25,
    janela de ajuste 17:00-17:15.
    No dia do vencimento o contrato vincendo encerra as 17:00.
    https://www.b3.com.br/pt_br/solucoes/plataformas/puma-trading-system/para-participantes-e-traders/horario-de-negociacao/derivativos/indices/

Acoes (mercado a vista)
    pre-abertura 09:30-09:45, negociacao continua 10:00-16:55,
    call de fechamento 16:55-17:00,
    after-market 17:25-17:30 (pre) e 17:30-18:00 (negociacao).
    https://www.b3.com.br/pt_br/solucoes/plataformas/puma-trading-system/para-participantes-e-traders/horario-de-negociacao/acoes/

Premissa: as paginas oficiais consultadas nao publicam tabela separada
para o horario de verao do hemisferio norte -- os horarios acima valem o
ano todo em hora de Brasilia. A B3 emite Oficio Circular quando ajusta
sazonalmente; se isso ocorrer, sobrescreva o ``SessionSpec`` do
instrumento em vez de editar este modulo.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Iterable
from zoneinfo import ZoneInfo

import pandas as pd

from ..models import SessionSpec
from .holidays import B3HolidayCalendar, PartialSession

__all__ = [
    "BR_TIMEZONE",
    "SESSION_B3_FX_FUTURES",
    "SESSION_B3_INDEX_FUTURES",
    "SESSION_B3_EQUITIES",
    "SESSION_FX_SPOT_24H",
    "SessionWindow",
    "B3SessionCalendar",
]

BR_TIMEZONE = "America/Sao_Paulo"

_B3_HOURS_SRC = (
    "B3 PUMA Trading System - horarios de negociacao (consultado em 2026-09-29)"
)

SESSION_B3_FX_FUTURES = SessionSpec(
    timezone=BR_TIMEZONE,
    open=dt.time(9, 0),
    close=dt.time(18, 30),
    pre_open=dt.time(8, 55),
    settlement_window=(dt.time(15, 50), dt.time(16, 0)),
    source=_B3_HOURS_SRC + " / derivativos / cambio e dolar pronto",
)

SESSION_B3_INDEX_FUTURES = SessionSpec(
    timezone=BR_TIMEZONE,
    open=dt.time(9, 0),
    close=dt.time(18, 25),
    pre_open=dt.time(8, 55),
    closing_call=(dt.time(18, 25), dt.time(18, 30)),
    settlement_window=(dt.time(17, 0), dt.time(17, 15)),
    source=_B3_HOURS_SRC + " / derivativos / indices",
)

SESSION_B3_EQUITIES = SessionSpec(
    timezone=BR_TIMEZONE,
    open=dt.time(10, 0),
    close=dt.time(17, 0),
    pre_open=dt.time(9, 30),
    closing_call=(dt.time(16, 55), dt.time(17, 0)),
    after_market=(dt.time(17, 30), dt.time(18, 0)),
    source=_B3_HOURS_SRC + " / acoes",
)

# FX spot (USDBRL=X no Yahoo) negocia praticamente 24h em dias uteis.
SESSION_FX_SPOT_24H = SessionSpec(
    timezone="UTC",
    open=dt.time(0, 0),
    close=dt.time(23, 59, 59),
    continuous_24h=True,
    source="mercado interbancario de cambio (OTC, ~24h em dias uteis)",
)


@dataclass(frozen=True)
class SessionWindow:
    """Limites de uma sessao, em UTC, prontos pra fatiar um DataFrame."""

    date: dt.date
    open_utc: pd.Timestamp
    close_utc: pd.Timestamp
    is_partial: bool = False
    label: str = ""

    def contains(self, ts: pd.Timestamp) -> bool:
        return self.open_utc <= ts < self.close_utc


class B3SessionCalendar:
    """Une feriados + horario de pregao de um instrumento.

    >>> cal = B3SessionCalendar(SESSION_B3_FX_FUTURES)
    >>> cal.is_open(pd.Timestamp("2026-09-29 13:00", tz="UTC"))   # 10:00 BRT
    True
    """

    def __init__(
        self,
        session: SessionSpec = SESSION_B3_FX_FUTURES,
        holiday_calendar: B3HolidayCalendar | None = None,
    ) -> None:
        self.session = session
        self.holidays = holiday_calendar or B3HolidayCalendar()
        self.tz = ZoneInfo(session.timezone)

    # ------------------------------------------------------------------ dias
    def is_trading_day(self, date: dt.date) -> bool:
        if self.session.continuous_24h:
            return date.weekday() < 5
        return self.holidays.is_trading_day(date)

    # --------------------------------------------------------------- janelas
    def session_window(self, date: dt.date) -> SessionWindow | None:
        """Janela de negociacao continua do dia, em UTC. ``None`` se fechado."""
        if not self.is_trading_day(date):
            return None

        open_t, close_t = self.session.open, self.session.close
        partial: PartialSession | None = (
            None if self.session.continuous_24h
            else self.holidays.partial_session(date)
        )
        if partial is not None:
            open_t = partial.open

        open_local = dt.datetime.combine(date, open_t, tzinfo=self.tz)
        close_local = dt.datetime.combine(date, close_t, tzinfo=self.tz)
        return SessionWindow(
            date=date,
            open_utc=pd.Timestamp(open_local).tz_convert("UTC"),
            close_utc=pd.Timestamp(close_local).tz_convert("UTC"),
            is_partial=partial is not None,
            label=partial.name if partial is not None else "",
        )

    def is_open(self, ts: "pd.Timestamp | dt.datetime | str") -> bool:
        """O timestamp (UTC ou tz-aware) cai dentro da negociacao continua?"""
        ts = _as_utc(ts)
        local = ts.tz_convert(self.tz)
        window = self.session_window(local.date())
        return window is not None and window.contains(ts)

    def reason_closed(self, ts: "pd.Timestamp | dt.datetime | str") -> str | None:
        """Explica por que o mercado esta fechado. ``None`` se estiver aberto."""
        ts = _as_utc(ts)
        local = ts.tz_convert(self.tz)
        date = local.date()
        if date.weekday() >= 5:
            return "fim de semana"
        name = self.holidays.holiday_name(date)
        if name and not self.session.continuous_24h:
            return f"feriado B3: {name}"
        window = self.session_window(date)
        if window is None:
            return "sem sessao de negociacao"
        if window.contains(ts):
            return None
        if ts < window.open_utc:
            return "antes da abertura"
        return "apos o fechamento"

    # ----------------------------------------------------------- segmentacao
    def session_dates(self, index: pd.DatetimeIndex) -> pd.Series:
        """Mapeia cada timestamp para a data local da sessao a que pertence.

        Serve pra agrupar candles por pregao (``groupby``) sem depender de
        UTC, que quebra a sessao brasileira ao meio em alguns timeframes.
        """
        idx = _ensure_utc_index(index)
        local = idx.tz_convert(self.tz)
        return pd.Series(local.date, index=idx, name="session_date")

    def filter_trading_hours(
        self, df: pd.DataFrame, *, include_after_market: bool = False
    ) -> pd.DataFrame:
        """Descarta candles fora do pregao (feriado, fim de semana, overnight)."""
        idx = _ensure_utc_index(df.index)
        mask = [
            self._in_session(ts, include_after_market=include_after_market)
            for ts in idx
        ]
        return df.loc[mask]

    def _in_session(self, ts: pd.Timestamp, *, include_after_market: bool) -> bool:
        local = ts.tz_convert(self.tz)
        if not self.is_trading_day(local.date()):
            return False
        window = self.session_window(local.date())
        if window is not None and window.contains(ts):
            return True
        if include_after_market and self.session.after_market is not None:
            return self.session.after_market[0] <= local.time() < self.session.after_market[1]
        return False

    def overnight_gaps(self, df: pd.DataFrame) -> pd.DataFrame:
        """Gaps entre o fechamento de uma sessao e a abertura da seguinte.

        Devolve um DataFrame indexado pela data da sessao de abertura, com
        ``prev_close``, ``open``, ``gap_points`` e ``gap_pct``. Use isso pra
        decidir se a estrategia pode carregar posicao overnight -- no WDO o
        gap costuma dominar o risco de um trade intradiario.
        """
        if not len(df):
            return pd.DataFrame(
                columns=["prev_session", "prev_close", "open", "gap_points", "gap_pct"]
            )
        sessions = self.session_dates(df.index)
        grouped = df.groupby(sessions.to_numpy(), sort=True)
        first_open = grouped["open"].first()
        last_close = grouped["close"].last()
        prev_close = last_close.shift(1)
        prev_session = pd.Series(last_close.index, index=last_close.index).shift(1)
        out = pd.DataFrame(
            {
                "prev_session": prev_session,
                "prev_close": prev_close,
                "open": first_open,
                "gap_points": first_open - prev_close,
                "gap_pct": (first_open / prev_close - 1.0) * 100.0,
            }
        )
        out.index.name = "session_date"
        return out.dropna(subset=["prev_close"])

    def missing_sessions(
        self, index: pd.DatetimeIndex, start: dt.date, end: dt.date
    ) -> list[dt.date]:
        """Pregoes esperados no periodo que nao aparecem nos dados.

        Sinal de dado furado -- vale rodar antes de qualquer backtest.
        """
        present = set(self.session_dates(index).unique())
        expected: Iterable[dt.date] = (
            self.holidays.trading_days(start, end)
            if not self.session.continuous_24h
            else [
                d for d in _daterange(start, end) if d.weekday() < 5
            ]
        )
        return [d for d in expected if d not in present]


def _daterange(start: dt.date, end: dt.date) -> Iterable[dt.date]:
    cur = start
    while cur <= end:
        yield cur
        cur += dt.timedelta(days=1)


def _as_utc(ts: "pd.Timestamp | dt.datetime | str") -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    if ts.tz is None:
        raise ValueError(
            f"timestamp {ts} e naive; informe o fuso (ex.: tz='UTC') -- o B3Base "
            "nunca adivinha fuso de timestamp"
        )
    return ts.tz_convert("UTC")


def _ensure_utc_index(index: pd.Index) -> pd.DatetimeIndex:
    if not isinstance(index, pd.DatetimeIndex):
        raise TypeError(f"esperava DatetimeIndex, recebi {type(index).__name__}")
    if index.tz is None:
        raise ValueError("indice precisa ser tz-aware (UTC)")
    return index.tz_convert("UTC")
