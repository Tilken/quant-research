"""Importacao de historico intradiario da B3 (MetaTrader 5, StrategyQuant, pandas).

Formatos aceitos, reconhecidos pelo cabecalho:

* barras exportadas pelo terminal MT5 (``<DATE> <TIME> <OPEN> ... <VOL> <SPREAD>``);
* ticks exportados pelo terminal MT5 (``<DATE> <TIME> <BID> <ASK> <LAST> <VOLUME> <FLAGS>``);
* ``to_csv`` do pacote Python ``MetaTrader5`` (``copy_rates_*`` e ``copy_ticks_*``);
* CSV ``Date,Time,Open,High,Low,Close,Volume`` (StrategyQuant e similares), com ou
  sem cabecalho.

Arquivos de ticks sao lidos em blocos e agregados em 1m, entao o tamanho do arquivo
nao importa para a memoria.

O MT5 grava a hora do servidor da corretora sem dizer o fuso. O modulo descobre o
fuso pela abertura do pregao (09:00 em Brasilia) e recusa o arquivo se nenhum fuso
fizer os candles cairem dentro do pregao.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
from b3base import BR_TIMEZONE, B3SessionCalendar, get_instrument

from ..data.holdout_vault import HoldoutVault
from ..domain.market_data import INDEX_NAME, OHLCV_COLUMNS, Timeframe, validate_ohlcv

_ROOT = Path(__file__).resolve().parents[3]
B3_HOLDOUT_REGISTRY = _ROOT / "configs" / "holdout_registry_b3.yaml"
DEFAULT_STORE = _ROOT / "data" / "b3"

#: Fusos testados na deteccao automatica (servidor BR, UTC e servidores europeus).
SOURCE_TZ_CANDIDATES = (BR_TIMEZONE, "UTC", "Etc/GMT-2", "Etc/GMT-3", "Europe/Athens")
_MIN_IN_SESSION = 0.95
_TRADE_FLAGS = 8 | 16 | 32 | 64  # MT5: LAST, VOLUME, BUY, SELL
_AGG = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}


class B3DataError(ValueError):
    """Arquivo ou serie que nao pode ser usado sem adivinhar."""


@dataclass
class B3DataReport:
    """O que foi lido, o que foi descartado e o que falta."""

    symbol: str
    timeframe: str
    source_tz: str
    n_bars: int
    n_sessions: int
    start: pd.Timestamp
    end: pd.Timestamp
    dropped_duplicates: int = 0
    dropped_out_of_session: int = 0
    missing_sessions: list[dt.date] = field(default_factory=list)
    short_sessions: list[dt.date] = field(default_factory=list)
    holiday_sessions: list[dt.date] = field(default_factory=list)
    rolls: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        def show(days: list[dt.date]) -> str:
            head = ", ".join(d.isoformat() for d in days[:8])
            return f"{len(days)}" + (f" ({head}{', ...' if len(days) > 8 else ''})" if days else "")

        return "\n".join(
            [
                f"{self.symbol} {self.timeframe}: {self.n_bars:,} candles em {self.n_sessions} pregoes",
                f"  periodo              {self.start:%Y-%m-%d %H:%M}Z a {self.end:%Y-%m-%d %H:%M}Z",
                f"  fuso do arquivo      {self.source_tz}",
                f"  duplicados removidos {self.dropped_duplicates}",
                f"  fora do pregao       {self.dropped_out_of_session}",
                f"  pregoes ausentes     {show(self.missing_sessions)}",
                f"  pregoes curtos       {show(self.short_sessions)}",
                f"  negocio em feriado   {show(self.holiday_sessions)}",
            ]
            + ([f"  rolagens             {len(self.rolls)}"] if self.rolls else [])
        )


# --------------------------------------------------------------------- leitura


def _sniff(path: Path) -> dict[str, Any]:
    head = path.open("rb").read(65_536)
    if not head:
        raise B3DataError(f"arquivo vazio: {path}")
    encoding = "utf-16" if head[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    lines = head.decode(encoding, errors="replace").splitlines()
    first = lines[0]
    sep = max("\t;,", key=first.count)
    if first.count(sep) == 0:
        raise B3DataError(f"separador nao reconhecido na primeira linha: {first[:120]!r}")
    cells = [c.strip().strip('"') for c in first.split(sep)]
    has_header = any(re.search(r"[A-Za-z]{2,}", c) for c in cells)
    sample = lines[1] if has_header and len(lines) > 1 else first
    decimal = "," if sep != "," and re.search(r"\d,\d", sample) else "."
    if has_header:
        names = [re.sub(r"[^a-z0-9]+", "_", c.lower()).strip("_") for c in cells]
    elif len(cells) == 7:
        names = ["date", "time", "open", "high", "low", "close", "volume"]
    elif len(cells) == 6:
        names = ["time", "open", "high", "low", "close", "volume"]
    else:
        raise B3DataError(
            f"arquivo sem cabecalho e com {len(cells)} colunas; esperava 6 ou 7 (OHLCV)"
        )
    return {
        "sep": sep,
        "encoding": encoding,
        "decimal": decimal,
        "names": names,
        "header": 0 if has_header else None,
    }


def _parse_time(chunk: pd.DataFrame) -> pd.DatetimeIndex:
    """Hora como esta no arquivo, sem fuso."""
    if "time_msc" in chunk:
        return pd.DatetimeIndex(pd.to_datetime(chunk["time_msc"].astype("int64"), unit="ms"))
    if "date" in chunk and "time" in chunk:
        text = chunk["date"].astype(str).str.strip() + " " + chunk["time"].astype(str).str.strip()
    else:
        col = next((c for c in ("time", "datetime", "timestamp", "date") if c in chunk), None)
        if col is None:
            raise B3DataError(f"sem coluna de data/hora: {list(chunk.columns)}")
        if pd.api.types.is_numeric_dtype(chunk[col]):
            unit = "ms" if float(chunk[col].iloc[0]) > 1e11 else "s"
            return pd.DatetimeIndex(pd.to_datetime(chunk[col].astype("int64"), unit=unit))
        text = chunk[col].astype(str).str.strip()
    first = text.iloc[0]
    try:
        if re.match(r"\d{2}[./-]\d{2}[./-]\d{4}", first):  # 14/08/2023 (padrao BR)
            head = text.str.slice(0, 10).str.replace(r"[./]", "-", regex=True)
            iso = head.str.slice(6, 10) + "-" + head.str.slice(3, 5) + "-" + head.str.slice(0, 2)
        elif re.match(r"\d{8}\b", first):  # 20230814
            iso = text.str.slice(0, 4) + "-" + text.str.slice(4, 6) + "-" + text.str.slice(6, 8)
            text = "xx" + text
        else:  # 2023.08.14 ou 2023-08-14
            iso = text.str.slice(0, 10).str.replace(r"[./]", "-", regex=True)
        out = pd.DatetimeIndex(pd.to_datetime(iso + text.str.slice(10), format="ISO8601"))
    except ValueError as exc:
        raise B3DataError(f"data/hora nao reconhecida (exemplo: {first!r}): {exc}") from None
    if out.tz is not None:
        raise B3DataError(f"o arquivo ja traz fuso na data ({first!r}); remova o sufixo")
    return out


def _bars_from_chunk(chunk: pd.DataFrame) -> pd.DataFrame:
    out = chunk[["open", "high", "low", "close"]].astype("float64")
    candidates = ("real_volume", "vol", "volume", "tick_volume", "tickvol")
    vols = [pd.to_numeric(chunk[c], errors="coerce").fillna(0.0) for c in candidates if c in chunk]
    volume = next((v for v in vols if v.sum() > 0), None)
    out["volume"] = 0.0 if volume is None else volume.astype("float64")
    out.index = _parse_time(chunk)
    return out


def _ticks_to_minutes(chunk: pd.DataFrame, tick_price: str) -> pd.DataFrame:
    when = _parse_time(chunk)
    num = {
        c: pd.to_numeric(chunk[c], errors="coerce").to_numpy(dtype="float64")
        for c in ("bid", "ask", "last", "volume", "volume_real", "flags")
        if c in chunk
    }
    zeros = np.zeros(len(chunk))
    if tick_price == "last":
        price = num.get("last", zeros)
        volume = num.get("volume_real", num.get("volume", zeros))
        volume = np.where(np.isfinite(volume), volume, 0.0)
        keep = np.nan_to_num(price) > 0
        if "flags" in num:
            keep &= (np.nan_to_num(num["flags"]).astype("int64") & _TRADE_FLAGS) != 0
        else:
            keep &= volume > 0
    else:
        if "bid" not in num or "ask" not in num:
            raise B3DataError("tick_price='mid' exige colunas bid e ask")
        # O terminal deixa em branco o lado que nao mudou.
        bid = pd.Series(num["bid"]).replace(0.0, np.nan).ffill().to_numpy()
        ask = pd.Series(num["ask"]).replace(0.0, np.nan).ffill().to_numpy()
        price = (bid + ask) / 2.0
        volume = zeros
        keep = np.isfinite(price) & (ask >= bid)
    s = pd.DataFrame({"price": price[keep], "volume": volume[keep]}, index=when[keep])
    if s.empty:
        return pd.DataFrame(columns=list(OHLCV_COLUMNS), dtype="float64")
    s = s.sort_index(kind="stable")
    g = s.groupby(s.index.floor("min"))
    out = g["price"].agg(open="first", high="max", low="min", close="last")
    out["volume"] = g["volume"].sum()
    return out


def load_price_csv(
    path: str | Path,
    *,
    tick_price: str = "last",
    chunksize: int = 2_000_000,
    progress: Callable[[int], None] | None = None,
) -> pd.DataFrame:
    """Le barras ou ticks e devolve OHLCV com a hora do arquivo, ainda sem fuso.

    ``tick_price="last"`` usa so negocios. Use ``"mid"`` apenas para arquivo que tem
    somente bid/ask: nesse caso nao ha volume.
    """
    if tick_price not in ("last", "mid"):
        raise ValueError("tick_price precisa ser 'last' ou 'mid'")
    path = Path(path)
    fmt = _sniff(path)
    names = fmt["names"]
    is_bars = {"open", "high", "low", "close"} <= set(names)
    if not is_bars and not ({"last"} <= set(names) or {"bid", "ask"} <= set(names)):
        raise B3DataError(f"nao achei colunas OHLC nem de ticks: {names}")

    parts: list[pd.DataFrame] = []
    rows = 0
    dtype = {c: str for c in ("date",) if c in names}
    with pd.read_csv(
        path,
        sep=fmt["sep"],
        encoding=fmt["encoding"],
        decimal=fmt["decimal"],
        header=fmt["header"],
        names=names,
        dtype=dtype,
        chunksize=chunksize,
    ) as reader:
        for chunk in reader:
            rows += len(chunk)
            parts.append(_bars_from_chunk(chunk) if is_bars else _ticks_to_minutes(chunk, tick_price))
            if progress is not None:
                progress(rows)
    parts = [p for p in parts if len(p)]
    if not parts:
        raise B3DataError(
            "nenhum negocio no arquivo. Se ele so tem bid/ask, use tick_price='mid'"
        )
    out = pd.concat(parts)
    if not is_bars:  # o minuto cortado entre dois blocos volta a ser um so
        out = out.groupby(level=0, sort=True).agg(_AGG)
    out.index.name = INDEX_NAME
    return out


# ----------------------------------------------------------------- normalizacao


def _infer_timeframe(index: pd.DatetimeIndex) -> Timeframe:
    if len(index) < 3:
        raise B3DataError("candles insuficientes para descobrir o timeframe")
    diffs = np.diff(index.as_unit("ns").asi8) // 1_000_000_000
    vals, counts = np.unique(diffs[diffs > 0], return_counts=True)
    step = int(vals[np.argmax(counts)])
    for code in ("1m", "5m", "15m", "30m", "1h"):
        if Timeframe.parse(code).seconds == step:
            return Timeframe.parse(code)
    raise B3DataError(
        f"espacamento tipico de {step}s nao e um timeframe intradiario suportado "
        "(1m, 5m, 15m, 30m, 1h). Dado diario nao serve para day trade."
    )


def _in_session(local: pd.DatetimeIndex, symbol: str) -> np.ndarray:
    session = get_instrument(symbol).session
    minute = np.asarray(local.hour * 60 + local.minute)
    lo = session.open.hour * 60 + session.open.minute
    hi = session.close.hour * 60 + session.close.minute
    if session.closing_call is not None:
        hi = max(hi, session.closing_call[1].hour * 60 + session.closing_call[1].minute)
    return (minute >= lo) & (minute < hi) & np.asarray(local.day_of_week < 5)


def _to_brt(naive: pd.DatetimeIndex, tz: str) -> pd.DatetimeIndex:
    # Horas inexistentes ou repetidas (virada do horario de verao) caem de madrugada.
    aware = naive.tz_localize(tz, ambiguous=np.zeros(len(naive), dtype=bool), nonexistent="shift_forward")
    return aware.tz_convert(BR_TIMEZONE)


def _tz_fit(naive: pd.DatetimeIndex, tz: str, symbol: str) -> tuple[float, float]:
    """(fracao dos candles no pregao, fracao dos dias cujo 1o candle e as 09:00-09:05)."""
    local = _to_brt(naive, tz)
    inside = float(_in_session(local, symbol).mean())
    minute = pd.Series(np.asarray(local.hour * 60 + local.minute))
    first = minute.groupby(np.asarray(local.tz_localize(None).normalize())).min()
    return inside, float(((first >= 540) & (first <= 545)).mean())


def detect_source_tz(naive: pd.DatetimeIndex, symbol: str) -> str:
    fits = {tz: _tz_fit(naive, tz, symbol) for tz in SOURCE_TZ_CANDIDATES}
    best = max(fits, key=lambda tz: sum(fits[tz]))
    inside, opens = fits[best]
    if inside < _MIN_IN_SESSION or opens < 0.5:
        table = "; ".join(f"{tz}: {a:.0%} no pregao, {b:.0%} abrindo 09:00" for tz, (a, b) in fits.items())
        raise B3DataError(
            "nenhum fuso conhecido encaixa os candles no pregao da B3 "
            f"({table}). Informe source_tz se souber o fuso do arquivo."
        )
    return best


def prepare_bars(
    raw: pd.DataFrame,
    symbol: str,
    *,
    source_tz: str = "auto",
) -> tuple[pd.DataFrame, B3DataReport]:
    """Converte a hora do arquivo para UTC, limpa e audita a serie."""
    spec = get_instrument(symbol)
    if spec.is_proxy or spec.asset_class.value != "future":
        raise B3DataError(f"{spec.symbol} nao e um futuro da B3")
    if raw.index.tz is not None:
        raise B3DataError("prepare_bars espera a hora do arquivo, sem fuso")

    df = raw.sort_index(kind="stable")
    n0 = len(df)
    df = df[~df.index.duplicated(keep="last")]
    dup = n0 - len(df)
    _infer_timeframe(df.index)  # recusa dado diario antes de procurar o fuso

    if source_tz == "auto":
        tz = detect_source_tz(df.index, spec.symbol)
    else:
        tz = source_tz
        inside, _ = _tz_fit(df.index, tz, spec.symbol)
        if inside < _MIN_IN_SESSION:
            raise B3DataError(f"com source_tz={tz!r} so {inside:.0%} dos candles caem no pregao")

    local = _to_brt(df.index, tz)
    keep = _in_session(local, spec.symbol)
    df = df.loc[keep, list(OHLCV_COLUMNS)].astype("float64")
    df.index = pd.DatetimeIndex(local[keep].tz_convert("UTC"), name=INDEX_NAME)
    report = audit_bars(df, spec.symbol, source_tz=tz)
    report.dropped_duplicates = dup
    report.dropped_out_of_session = int((~keep).sum())
    return df, report


def audit_bars(df: pd.DataFrame, symbol: str, *, source_tz: str) -> B3DataReport:
    """Confere o esquema e procura pregoes ausentes, curtos ou em feriado."""
    spec = get_instrument(symbol)
    validate_ohlcv(df[list(OHLCV_COLUMNS)])
    tf = _infer_timeframe(df.index)
    days = pd.Series(df.index.tz_convert(BR_TIMEZONE).date)
    per_day = days.value_counts().sort_index()
    cal = B3SessionCalendar(spec.session)
    normal = [d for d in per_day.index if cal.holidays.partial_session(d) is None]
    typical = float(per_day.loc[normal].median()) if normal else float(per_day.median())
    return B3DataReport(
        symbol=spec.symbol,
        timeframe=tf.code,
        source_tz=source_tz,
        n_bars=len(df),
        n_sessions=len(per_day),
        start=df.index[0],
        end=df.index[-1],
        missing_sessions=cal.missing_sessions(df.index, per_day.index[0], per_day.index[-1]),
        short_sessions=[d for d in normal if per_day.loc[d] < 0.8 * typical],
        holiday_sessions=[d for d in per_day.index if not cal.is_trading_day(d)],
    )


def resample_bars(df: pd.DataFrame, timeframe: Timeframe | str) -> pd.DataFrame:
    """Agrega candles para um timeframe intradiario maior, sem criar candle vazio."""
    tf = Timeframe.parse(timeframe)
    if not tf.is_intraday:
        raise ValueError(f"timeframe intradiario esperado, recebeu {tf.code}")
    src = _infer_timeframe(df.index)
    if tf.seconds < src.seconds or tf.seconds % src.seconds:
        raise ValueError(f"nao da para gerar {tf.code} a partir de {src.code}")
    if tf.seconds == src.seconds:
        return df.copy()
    out = df.resample(tf.pandas_freq, label="left", closed="left").agg(_AGG).dropna(subset=["open"])
    out.index.name = INDEX_NAME
    return out


# --------------------------------------------------------------- armazenamento


def _store_path(symbol: str, store: Path | str | None, suffix: str = "") -> Path:
    return Path(store or DEFAULT_STORE) / f"{get_instrument(symbol).symbol}{suffix}.parquet"


def save_bars(
    df: pd.DataFrame,
    symbol: str,
    *,
    store: Path | str | None = None,
    overwrite: bool = False,
    suffix: str = "",
) -> Path:
    path = _store_path(symbol, store, suffix)
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} ja existe; use overwrite=True (--force) para substituir")
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(path, compression="zstd")
    return path


def load_research_bars(
    symbol: str,
    timeframe: Timeframe | str = "5m",
    *,
    store: Path | str | None = None,
    vault: HoldoutVault | None = None,
    adjust_rolls: bool = True,
) -> pd.DataFrame:
    """Unica porta de leitura para pesquisa: corta tudo o que esta no holdout da B3.

    Em serie emendada por contrato, ``adjust_rolls`` desconta dos contratos novos os
    saltos das rolagens ja ocorridas. O ajuste so olha para tras e e em pontos, entao
    nao muda o resultado em R$ de um day trade; so evita que indicadores vejam a
    rolagem como movimento. Use ``False`` quando o nivel real do preco importar.
    """
    path = _store_path(symbol, store)
    if not path.exists():
        raise FileNotFoundError(
            f"{path} nao existe. Importe antes: python -m quant_core.b3.cli import ARQUIVO --symbol {symbol}"
        )
    vault = vault or HoldoutVault(B3_HOLDOUT_REGISTRY)
    df = vault.filter_research_only(pd.read_parquet(path))
    if df.empty:
        raise B3DataError(f"todo o historico de {symbol} esta dentro do holdout")
    df.index.name = INDEX_NAME
    if adjust_rolls and "roll_offset" in df:
        for col in ("open", "high", "low", "close"):
            df[col] -= df["roll_offset"]
    return resample_bars(df[list(OHLCV_COLUMNS)], timeframe)
