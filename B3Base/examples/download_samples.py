"""Baixa amostras REAIS do Yahoo e grava em data/samples/.

    python examples/download_samples.py

Serve de prova de funcionamento do adaptador e de material para os testes
de integracao. Tambem demonstra, na pratica, os limites de historico
intradiario do Yahoo.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from b3base import B3SessionCalendar, YahooAdapter  # noqa: E402
from b3base.adapters import LookbackExceeded  # noqa: E402
from b3base.calendars import SESSION_B3_EQUITIES  # noqa: E402

SAMPLES = Path(__file__).resolve().parents[1] / "data" / "samples"

JOBS = [
    ("USDBRL", "1d", "2000-01-01", "usdbrl_1d.csv"),
    ("IBOV", "1d", "2000-01-01", "ibov_1d.csv"),
    ("PETR4.SA", "1d", "2015-01-01", "petr4_1d.csv"),
    ("USDBRL", "1h", None, "usdbrl_1h.csv"),
    ("USDBRL", "5m", None, "usdbrl_5m.csv"),
]


def main() -> int:
    adapter = YahooAdapter()
    print(adapter.health(), "\n")

    for symbol, timeframe, start, filename in JOBS:
        try:
            data = adapter.fetch(symbol, timeframe, start=start)
        except Exception as exc:
            print(f"FALHOU {symbol} {timeframe}: {type(exc).__name__}: {exc}\n")
            continue

        path = data.to_csv(SAMPLES / filename)
        print(f"{symbol:10s} {timeframe:4s} n={len(data):6d}  "
              f"{data.start:%Y-%m-%d %H:%M}Z -> {data.end:%Y-%m-%d %H:%M}Z")
        print(f"           ultimo close: {data.df['close'].iloc[-1]:.4f}  -> {path.name}")
        if data.is_proxy:
            print(f"           PROXY: {data.meta['proxy_warning']}")
        print()

    # Demonstracao explicita do limite do Yahoo.
    print("-" * 70)
    print("Limite de historico do Yahoo (comportamento estrito):")
    try:
        adapter.fetch("USDBRL", "5m", start="2020-01-01")
    except LookbackExceeded as exc:
        print(f"  LookbackExceeded (esperado): {exc}")

    # Qualidade: pregoes faltando na amostra diaria do Ibovespa.
    print("-" * 70)
    ibov = adapter.fetch("IBOV", "1d", start="2024-01-01")
    cal = B3SessionCalendar(SESSION_B3_EQUITIES)
    missing = cal.missing_sessions(
        ibov.df.index, ibov.start.date(), ibov.end.date()
    )
    print(f"Ibovespa 1d: {len(ibov)} candles, {len(missing)} pregao(es) ausente(s)")
    if missing:
        print(f"  primeiros: {missing[:10]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
