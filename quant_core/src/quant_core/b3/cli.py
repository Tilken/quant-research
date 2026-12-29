"""CLI de dados da B3.

    python -m quant_core.b3.cli import ARQUIVO.csv --symbol WDO
    python -m quant_core.b3.cli sync-mt5 --symbol WIN --start 2021-01-01
    python -m quant_core.b3.cli status
"""

from __future__ import annotations

import argparse
import sys
from typing import Any

import pandas as pd
from b3base.adapters import AdapterError, MT5Adapter, NoDataReturned

from ..data.holdout_vault import HoldoutVault
from .data import (
    B3_HOLDOUT_REGISTRY,
    B3DataError,
    load_price_csv,
    load_research_bars,
    prepare_bars,
    save_bars,
)


def _finish(raw: pd.DataFrame, args: argparse.Namespace) -> int:
    df, report = prepare_bars(raw, args.symbol, source_tz=args.source_tz)
    path = save_bars(df, args.symbol, store=args.store, overwrite=args.force)
    print(report)
    print(f"  salvo em             {path} ({path.stat().st_size / 1e6:.1f} MB)")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    raw = load_price_csv(
        args.file,
        tick_price=args.tick_price,
        progress=lambda n: print(f"  {n:,} linhas lidas", file=sys.stderr),
    )
    return _finish(raw, args)


def fetch_mt5_history(
    adapter: Any, symbol: str, start: str, end: str | None = None
) -> pd.DataFrame:
    """Baixa 1m mes a mes. Devolve a hora do servidor, sem fuso, para ``prepare_bars``."""
    lo = pd.Timestamp(start)
    hi = pd.Timestamp(end) if end else pd.Timestamp.now().normalize() + pd.Timedelta(days=1)
    parts: list[pd.DataFrame] = []
    while lo < hi:
        nxt = min(lo + pd.DateOffset(months=1), hi)
        try:
            # Um dia de sobra: o terminal interpreta os limites no fuso dele.
            part = adapter.fetch(symbol, "1m", start=lo - pd.Timedelta(days=1), end=nxt).df
            parts.append(part)
            print(f"  {lo:%Y-%m}: {len(part):,} candles", file=sys.stderr)
        except NoDataReturned:
            print(f"  {lo:%Y-%m}: sem dados no terminal", file=sys.stderr)
        lo = nxt
    if not parts:
        raise B3DataError(
            "o terminal nao devolveu nenhum candle. Abra o grafico M1 do ativo e role "
            "para tras para baixar o historico (ver B3Base/docs/MT5_SETUP.md)"
        )
    raw = pd.concat(parts)
    raw = raw[~raw.index.duplicated(keep="last")].sort_index()
    raw.index = raw.index.tz_localize(None)
    return raw


def cmd_sync_mt5(args: argparse.Namespace) -> int:
    overrides = {args.symbol.upper(): args.broker_symbol} if args.broker_symbol else None
    adapter = MT5Adapter(symbol_overrides=overrides)
    if not adapter.is_available():
        print(adapter.health(), file=sys.stderr)
        return 1
    try:
        raw = fetch_mt5_history(adapter, args.symbol, args.start, args.end)
    finally:
        adapter.disconnect()
    return _finish(raw, args)


def cmd_status(args: argparse.Namespace) -> int:
    vault = HoldoutVault(B3_HOLDOUT_REGISTRY)
    print(vault.summary())
    for symbol in ("WIN", "WDO"):
        try:
            df = load_research_bars(symbol, "5m", store=args.store, vault=vault)
            print(f"{symbol}: {len(df):,} candles de 5m para pesquisa, {df.index[0]:%Y-%m-%d} a {df.index[-1]:%Y-%m-%d}")
        except FileNotFoundError:
            print(f"{symbol}: sem dados importados")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quant_core.b3", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--store", help="pasta dos parquets (padrao: quant_core/data/b3)")
    write = argparse.ArgumentParser(add_help=False)
    write.add_argument("--symbol", required=True, choices=("WIN", "WDO", "IND", "DOL"))
    write.add_argument("--source-tz", default="auto", help="fuso da hora gravada (padrao: detecta)")
    write.add_argument("--force", action="store_true", help="substitui o parquet existente")

    p = sub.add_parser("import", parents=[common, write], help="importa CSV de barras ou ticks")
    p.add_argument("file")
    p.add_argument("--tick-price", choices=("last", "mid"), default="last")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("sync-mt5", parents=[common, write], help="baixa 1m do terminal MT5 aberto")
    p.add_argument("--start", required=True)
    p.add_argument("--end")
    p.add_argument("--broker-symbol", help="nome na corretora, ex.: WIN$N")
    p.set_defaults(func=cmd_sync_mt5)

    p = sub.add_parser("status", parents=[common], help="holdout e dados disponiveis")
    p.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (AdapterError, B3DataError, FileExistsError, FileNotFoundError) as exc:
        print(f"erro: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
