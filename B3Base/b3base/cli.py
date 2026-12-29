"""CLI de diagnostico do B3Base.

    python -m b3base.cli health
    python -m b3base.cli fetch USDBRL 1d --start 2024-01-01 --out data/samples/x.csv
    python -m b3base.cli costs WDO --contracts 1
    python -m b3base.cli calendar 2026
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys

from .adapters import MT5Adapter, YahooAdapter
from .calendars import B3HolidayCalendar, B3SessionCalendar
from .costs import BROKER_TIPICO, BROKER_ZERO_CORRETAGEM, breakeven_points
from .instruments import get_instrument


def cmd_health(_: argparse.Namespace) -> int:
    print("B3Base -- diagnostico de fontes\n")
    for adapter in (YahooAdapter(), MT5Adapter()):
        print(adapter.health())
        print()
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    adapter = YahooAdapter(strict_lookback=not args.clamp)
    data = adapter.fetch(
        args.symbol, args.timeframe, start=args.start, end=args.end
    )
    print(data)
    if data.is_proxy:
        print(f"AVISO: {data.meta.get('proxy_warning')}")
    print(data.df.tail(5).to_string())
    if args.out:
        path = data.to_csv(args.out)
        print(f"\nsalvo em {path}")
    return 0


def cmd_costs(args: argparse.Namespace) -> int:
    instrument = get_instrument(args.symbol)
    print(f"{instrument.name}")
    print(f"  tick {instrument.tick_size} pts = R$ {instrument.tick_value:.2f}")
    print(f"  multiplicador R$ {instrument.multiplier:.2f}/ponto\n")
    for config in (BROKER_ZERO_CORRETAGEM, BROKER_TIPICO):
        be = breakeven_points(
            instrument, contracts=args.contracts, config=config, is_day_trade=True
        )
        print(
            f"  [{config.name}] custo round trip R$ {be['total_cost_brl']:.2f} "
            f"= {be['breakeven_points']:.3f} pts = {be['breakeven_ticks']:.2f} ticks"
        )
    return 0


def cmd_calendar(args: argparse.Namespace) -> int:
    cal = B3HolidayCalendar()
    print(f"Feriados B3 em {args.year} (sem negociacao):")
    for date, name in sorted(cal.holidays(args.year).items()):
        print(f"  {date:%d/%m} {date:%a}  {name}")
    partials = cal.partial_sessions(args.year)
    if partials:
        print("\nSessoes parciais:")
        for date, session in sorted(partials.items()):
            print(f"  {date:%d/%m}  {session.name}: abre {session.open:%H:%M}")
    days = cal.trading_days(dt.date(args.year, 1, 1), dt.date(args.year, 12, 31))
    print(f"\nTotal de pregoes em {args.year}: {len(days)}")

    session_cal = B3SessionCalendar()
    now = dt.datetime.now(dt.timezone.utc)
    reason = session_cal.reason_closed(now)
    status = "ABERTO" if reason is None else f"FECHADO ({reason})"
    print(f"WDO agora ({now:%Y-%m-%d %H:%M} UTC): {status}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="b3base", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("health", help="checa disponibilidade das fontes").set_defaults(
        func=cmd_health
    )

    p_fetch = sub.add_parser("fetch", help="baixa dados do Yahoo")
    p_fetch.add_argument("symbol")
    p_fetch.add_argument("timeframe", nargs="?", default="1d")
    p_fetch.add_argument("--start")
    p_fetch.add_argument("--end")
    p_fetch.add_argument("--out")
    p_fetch.add_argument(
        "--clamp", action="store_true", help="encurta o periodo em vez de falhar"
    )
    p_fetch.set_defaults(func=cmd_fetch)

    p_costs = sub.add_parser("costs", help="custo de round trip e breakeven")
    p_costs.add_argument("symbol")
    p_costs.add_argument("--contracts", type=float, default=1.0)
    p_costs.set_defaults(func=cmd_costs)

    p_cal = sub.add_parser("calendar", help="feriados e pregoes do ano")
    p_cal.add_argument("year", type=int, default=dt.date.today().year, nargs="?")
    p_cal.set_defaults(func=cmd_calendar)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
