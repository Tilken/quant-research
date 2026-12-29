"""Feriados da B3 (dias sem negociacao) e dias de horario especial.

Fontes oficiais
---------------
* Calendario de negociacao da B3 (feriados):
  https://www.b3.com.br/pt_br/solucoes/plataformas/puma-trading-system/para-participantes-e-traders/calendario-de-negociacao/feriados/
* Comunicado B3 -- "Calendario de negociacao da B3: confira o funcionamento
  da bolsa em 2026":
  https://www.b3.com.br/pt_br/noticias/calendario-de-negociacao-da-b3-confira-o-funcionamento-da-bolsa-em-2026.htm
* Feriados nacionais: Lei 662/1949, Lei 6.802/1980 (N. Sra. Aparecida),
  Lei 14.759/2023 (Consciencia Negra, nacional a partir de 2024).

Premissas (LEIA -- ver docs/CUSTOS_E_CALENDARIO.md)
--------------------------------------------------
1. A B3 nao negocia em 24/12 nem no ultimo dia util do ano, mesmo nao
   sendo feriados legais. E 31/12, ou a sexta-feira anterior quando 31/12
   cai no fim de semana (ex.: 30/12/2022). Confirmado no comunicado
   oficial de 2026 e nos dados de 2022.
2. Quarta-feira de Cinzas e dia de **negociacao parcial**: pre-abertura
   12:45, negociacao a partir de 13:00 (comunicado oficial 2026).
3. A partir de 2022 a B3 deixou de observar feriados estaduais/municipais
   de Sao Paulo (25/01 aniversario de SP e 09/07 Revolucao
   Constitucionalista). O comunicado de 2026 confirma 09/07 como dia
   normal. Para anos <= 2021 este modulo inclui esses feriados, porque
   backtests longos em dado diario atravessam esse periodo.
4. 20/11 (Consciencia Negra) e feriado nacional a partir de 2024
   (Lei 14.759/2023). Ate 2021 a B3 ja parava por ser feriado municipal
   de SP; em 2022 e 2023 houve negociacao normal.
5. Este calendario e **regra derivada**, nao um espelho do PDF da B3.
   Para producao, confirme o ano corrente com o calendario oficial e use
   ``B3HolidayCalendar(extra_holidays=..., removed_holidays=...)`` para
   ajustar sem mexer no codigo.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from typing import Iterable, Mapping

__all__ = [
    "easter_sunday",
    "b3_holidays",
    "b3_partial_sessions",
    "B3HolidayCalendar",
    "PartialSession",
]

# Ano a partir do qual a B3 passou a seguir apenas o calendario nacional.
_NATIONAL_ONLY_FROM = 2022
# Ano a partir do qual 20/11 e feriado nacional (Lei 14.759/2023).
_BLACK_AWARENESS_NATIONAL_FROM = 2024


def easter_sunday(year: int) -> dt.date:
    """Domingo de Pascoa (algoritmo Gregoriano anonimo / Meeus)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    ell = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ell) // 451
    month, day = divmod(h + ell - 7 * m + 114, 31)
    return dt.date(year, month, day + 1)


@dataclass(frozen=True)
class PartialSession:
    """Dia util com horario de negociacao reduzido."""

    date: dt.date
    name: str
    open: dt.time
    pre_open: dt.time | None = None


def _last_weekday_of_year(year: int) -> dt.date:
    day = dt.date(year, 12, 31)
    return day - dt.timedelta(days=max(day.weekday() - 4, 0))


def b3_holidays(year: int) -> dict[dt.date, str]:
    """Dias SEM negociacao na B3 no ano informado."""
    easter = easter_sunday(year)
    out: dict[dt.date, str] = {
        dt.date(year, 1, 1): "Confraternizacao Universal",
        easter - dt.timedelta(days=48): "Carnaval (segunda)",
        easter - dt.timedelta(days=47): "Carnaval (terca)",
        easter - dt.timedelta(days=2): "Sexta-feira Santa",
        dt.date(year, 4, 21): "Tiradentes",
        dt.date(year, 5, 1): "Dia do Trabalho",
        easter + dt.timedelta(days=60): "Corpus Christi",
        dt.date(year, 9, 7): "Independencia do Brasil",
        dt.date(year, 10, 12): "Nossa Senhora Aparecida",
        dt.date(year, 11, 2): "Finados",
        dt.date(year, 11, 15): "Proclamacao da Republica",
        dt.date(year, 12, 25): "Natal",
        # Sem sessao de negociacao, apesar de nao serem feriados legais.
        dt.date(year, 12, 24): "Vespera de Natal (sem pregao)",
        _last_weekday_of_year(year): "Vespera de Ano Novo (sem pregao)",
    }

    if year >= _BLACK_AWARENESS_NATIONAL_FROM:
        out[dt.date(year, 11, 20)] = "Dia da Consciencia Negra"

    if year < _NATIONAL_ONLY_FROM:
        # Ate 2021 a B3 parava tambem nos feriados de Sao Paulo.
        out[dt.date(year, 1, 25)] = "Aniversario de Sao Paulo (SP)"
        out[dt.date(year, 7, 9)] = "Revolucao Constitucionalista (SP)"
        out[dt.date(year, 11, 20)] = "Consciencia Negra (SP)"

    # Fins de semana nao entram na lista de feriados (sao tratados a parte).
    return {d: name for d, name in out.items() if d.weekday() < 5}


def b3_partial_sessions(year: int) -> dict[dt.date, PartialSession]:
    """Dias de negociacao com horario especial (abertura tardia)."""
    ash_wednesday = easter_sunday(year) - dt.timedelta(days=46)
    return {
        ash_wednesday: PartialSession(
            date=ash_wednesday,
            name="Quarta-feira de Cinzas",
            open=dt.time(13, 0),
            pre_open=dt.time(12, 45),
        )
    }


@dataclass
class B3HolidayCalendar:
    """Calendario de feriados com pontos de ajuste manual.

    ``extra_holidays``/``removed_holidays`` existem porque a B3 publica
    ajustes pontuais (luto oficial, eleicoes, incidentes). E mais seguro
    parametrizar do que editar a regra.
    """

    extra_holidays: Mapping[dt.date, str] = field(default_factory=dict)
    removed_holidays: Iterable[dt.date] = field(default_factory=tuple)
    extra_partial_sessions: Mapping[dt.date, PartialSession] = field(
        default_factory=dict
    )

    def __post_init__(self) -> None:
        self._removed = frozenset(self.removed_holidays)
        self._cache: dict[int, dict[dt.date, str]] = {}

    def _year_holidays(self, year: int) -> dict[dt.date, str]:
        cached = self._cache.get(year)
        if cached is not None:
            return cached
        base = b3_holidays(year)
        base.update(
            {d: n for d, n in self.extra_holidays.items() if d.year == year}
        )
        for d in self._removed:
            base.pop(d, None)
        self._cache[year] = base
        return base

    def holidays(self, year: int) -> dict[dt.date, str]:
        return dict(self._year_holidays(year))

    def partial_sessions(self, year: int) -> dict[dt.date, PartialSession]:
        out = b3_partial_sessions(year)
        out.update(
            {d: p for d, p in self.extra_partial_sessions.items() if d.year == year}
        )
        # Um dia que virou feriado nao pode ser sessao parcial.
        for d in self._year_holidays(year):
            out.pop(d, None)
        return out

    def is_holiday(self, date: dt.date) -> bool:
        return date in self._year_holidays(date.year)

    def holiday_name(self, date: dt.date) -> str | None:
        return self._year_holidays(date.year).get(date)

    def is_trading_day(self, date: dt.date) -> bool:
        """Dia util de pregao: nao e fim de semana nem feriado B3."""
        return date.weekday() < 5 and not self.is_holiday(date)

    def partial_session(self, date: dt.date) -> PartialSession | None:
        return self.partial_sessions(date.year).get(date)

    def trading_days(self, start: dt.date, end: dt.date) -> list[dt.date]:
        days: list[dt.date] = []
        cur = start
        while cur <= end:
            if self.is_trading_day(cur):
                days.append(cur)
            cur += dt.timedelta(days=1)
        return days

    def next_trading_day(self, date: dt.date) -> dt.date:
        cur = date + dt.timedelta(days=1)
        while not self.is_trading_day(cur):
            cur += dt.timedelta(days=1)
        return cur

    def previous_trading_day(self, date: dt.date) -> dt.date:
        cur = date - dt.timedelta(days=1)
        while not self.is_trading_day(cur):
            cur -= dt.timedelta(days=1)
        return cur
