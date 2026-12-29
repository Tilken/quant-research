"""Serie continua de WIN/WDO montada a partir dos contratos individuais.

Regra de rolagem, toda com informacao disponivel antes da abertura:

* o contrato do dia e o que mais negociou no pregao anterior;
* nunca se opera um contrato no dia do vencimento, nem se volta para um anterior;
* se o contrato mais proximo do calendario nao foi baixado, o pregao fica de fora
  (melhor um buraco no relatorio do que um contrato sem liquidez).

``roll_offset`` acumula, em pontos, a diferenca entre contrato novo e antigo no fim
do pregao anterior a cada rolagem.
"""

from __future__ import annotations

import datetime as dt
import re
from typing import Mapping

import pandas as pd
from b3base import B3HolidayCalendar
from b3base.adapters.mt5 import EXPIRY_MONTHS, FUTURES_MONTH_CODES

from .data import (
    B3DataError,
    B3DataReport,
    INDEX_NAME,
    OHLCV_COLUMNS,
    _in_session,
    _to_brt,
    audit_bars,
    detect_source_tz,
)

_MONTH_OF = {code: month for month, code in FUTURES_MONTH_CODES.items()}
_CAL = B3HolidayCalendar()


def _expiry(base: str, year: int, month: int) -> dt.date:
    if base in ("WIN", "IND"):  # quarta-feira mais proxima do dia 15
        mid = dt.date(year, month, 15)
        day = mid + dt.timedelta(days=(2 - mid.weekday() + 3) % 7 - 3)
    else:  # WDO/DOL: primeiro dia util do mes
        day = dt.date(year, month, 1)
    while not _CAL.is_trading_day(day):
        day += dt.timedelta(days=1)
    return day


def contract_expiry(name: str) -> dt.date:
    """Vencimento pelo codigo, ex.: ``WINZ22`` -> 2022-12-14."""
    m = re.fullmatch(r"(WIN|IND|WDO|DOL)([FGHJKMNQUVXZ])(\d{2})", name.strip().upper())
    if m is None or _MONTH_OF[m[2]] not in EXPIRY_MONTHS[m[1]]:
        raise ValueError(f"codigo de contrato invalido: {name!r}")
    return _expiry(m[1], 2000 + int(m[3]), _MONTH_OF[m[2]])


def fetch_window(name: str) -> tuple[dt.date, dt.date]:
    """Periodo util do contrato: enquanto e o principal, com folga para a rolagem."""
    expiry = contract_expiry(name)
    days = 130 if name[:3].upper() in ("WIN", "IND") else 75
    return expiry - dt.timedelta(days=days), expiry


def _nearest_expiry(base: str, day: dt.date) -> dt.date:
    """Primeiro vencimento do calendario depois de ``day``."""
    year, month = day.year, day.month
    while True:
        if month in EXPIRY_MONTHS[base]:
            expiry = _expiry(base, year, month)
            if expiry > day:
                return expiry
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _roll_gap(old: pd.DataFrame, new: pd.DataFrame) -> float | None:
    """Preco novo menos antigo no ultimo minuto em que os dois negociaram."""
    common = old.index.intersection(new.index)
    if common.empty:
        return None
    return float(new.at[common[-1], "close"] - old.at[common[-1], "close"])


def splice_contracts(
    raw: Mapping[str, pd.DataFrame], symbol: str, *, source_tz: str = "auto"
) -> tuple[pd.DataFrame, pd.DataFrame, B3DataReport]:
    """Emenda contratos com hora do servidor (sem fuso).

    Devolve ``(serie, contratos, relatorio)``: a serie traz precos reais mais as
    colunas ``contract`` e ``roll_offset``; ``contratos`` guarda tudo o que foi
    baixado, para poder refazer a emenda com outra regra.
    """
    base = symbol.strip().upper()
    names = sorted((n for n in raw if len(raw[n])), key=contract_expiry)
    if not names:
        raise B3DataError(f"nenhum contrato de {base} com dados")
    if source_tz == "auto":
        clock = raw[names[0]].index.append([raw[n].index for n in names[1:]])
        source_tz = detect_source_tz(clock.unique().sort_values(), base)

    bars: dict[str, pd.DataFrame] = {}
    by_day: dict[str, dict[dt.date, pd.DataFrame]] = {}
    dup = out = 0
    for name in names:
        df = raw[name].sort_index(kind="stable")
        keep_last = ~df.index.duplicated(keep="last")
        dup += int((~keep_last).sum())
        df = df[keep_last]
        local = _to_brt(df.index, source_tz)
        inside = _in_session(local, base)
        out += int((~inside).sum())
        df = df.loc[inside, list(OHLCV_COLUMNS)].astype("float64")
        df.index = pd.DatetimeIndex(local[inside].tz_convert("UTC"), name=INDEX_NAME)
        bars[name] = df
        by_day[name] = dict(iter(df.groupby(local[inside].date)))

    expiry = {n: contract_expiry(n) for n in names}
    have = set(expiry.values())
    volume = {n: {d: float(g["volume"].sum()) for d, g in by_day[n].items()} for n in names}
    current: str | None = None
    prev_day: dt.date | None = None
    offset = 0.0
    parts: list[pd.DataFrame] = []
    rolls: list[str] = []
    for day in sorted(set().union(*by_day.values())):
        if _nearest_expiry(base, day) not in have:
            continue
        options = [
            n
            for n in names
            if day in by_day[n]
            and expiry[n] > day
            and (current is None or expiry[n] >= expiry[current])
        ]
        if not options:
            continue
        # max() fica com o primeiro em caso de empate, ou seja, o vencimento mais proximo
        pick = max(options, key=lambda n: volume[n].get(prev_day, 0.0))
        if current is not None and pick != current:
            cut = by_day[pick][day].index[0]
            gap = _roll_gap(bars[current][bars[current].index < cut], bars[pick][bars[pick].index < cut])
            offset += gap or 0.0
            rolls.append(f"{day} {current}->{pick} {'sem sobreposicao' if gap is None else f'{gap:+g}'}")
        parts.append(by_day[pick][day].assign(contract=pick, roll_offset=offset))
        current, prev_day = pick, day
    if not parts:
        raise B3DataError(f"nenhum pregao de {base} pode ser montado com os contratos baixados")

    series = pd.concat(parts)
    report = audit_bars(series, base, source_tz=source_tz)
    report.dropped_duplicates, report.dropped_out_of_session, report.rolls = dup, out, rolls
    everything = pd.concat([b.assign(contract=n) for n, b in bars.items()])
    return series, everything, report
