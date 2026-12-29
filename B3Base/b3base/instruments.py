"""Registro de instrumentos: especificacoes de contrato da B3 e dos proxies.

Fontes das especificacoes de contrato
-------------------------------------
* Mini dolar (WDO) -- B3 Educacao, "Futuro Mini de Taxa de Cambio de Reais
  por Dolar Comercial": tamanho US$ 10.000, cotacao em reais por US$ 1.000,
  oscilacao minima 0,5 ponto.
  https://edu.b3.com.br/w/mini-dolar
* Dolar cheio (DOL): tamanho US$ 50.000, mesma cotacao.
* Mini indice (WIN): R$ 0,20 por ponto do Ibovespa, oscilacao minima
  5 pontos. Indice cheio (IND): R$ 1,00 por ponto.

AVISO DE PROXY
--------------
``USDBRL`` (Yahoo ``USDBRL=X``) e o **cambio a vista interbancario**, NAO o
contrato futuro de dolar. Diferencas materiais:

* o futuro embute cupom cambial / diferencial de juros -- existe base
  entre spot e futuro, que converge ate o vencimento;
* o spot negocia ~24h, o WDO so das 09:00 as 18:30 (BRT);
* o spot nao tem volume publicado no Yahoo (a coluna vem zerada);
* nao ha rolagem de vencimento no spot.

Conclusao pratica: use ``USDBRL`` para pesquisa exploratoria de regime,
correlacao e features macro. NAO use para estimar entrada/saida, custo de
execucao ou PnL de WDO -- para isso, dado do MT5 no proprio contrato.
O mesmo vale para ``IBOV`` (``^BVSP``) em relacao a WIN/IND.
"""

from __future__ import annotations

from .calendars.sessions import (
    SESSION_B3_EQUITIES,
    SESSION_B3_FX_FUTURES,
    SESSION_B3_INDEX_FUTURES,
    SESSION_FX_SPOT_24H,
)
from .models import AssetClass, InstrumentSpec

__all__ = [
    "WDO",
    "DOL",
    "WIN",
    "IND",
    "USDBRL",
    "IBOV",
    "INSTRUMENTS",
    "get_instrument",
    "b3_equity",
    "spot_to_wdo_points",
]

# --------------------------------------------------------------- futuros B3

WDO = InstrumentSpec(
    symbol="WDO",
    name="Mini dolar futuro (WDO)",
    asset_class=AssetClass.FUTURE,
    exchange="B3",
    currency="BRL",
    tick_size=0.5,          # -> R$ 5,00 por tick
    multiplier=10.0,        # R$ por ponto, por contrato
    session=SESSION_B3_FX_FUTURES,
    quote_convention="reais por US$ 1.000 (preco 5200 = R$ 5,20 / US$)",
    vendor_symbols={"mt5": "WDO$", "b3": "WDO"},
    notes="Tamanho do contrato: US$ 10.000. Vencimento mensal, codigo WDO<M><AA>.",
)

DOL = InstrumentSpec(
    symbol="DOL",
    name="Dolar comercial futuro (DOL)",
    asset_class=AssetClass.FUTURE,
    exchange="B3",
    currency="BRL",
    tick_size=0.5,          # -> R$ 25,00 por tick
    multiplier=50.0,
    session=SESSION_B3_FX_FUTURES,
    quote_convention="reais por US$ 1.000",
    vendor_symbols={"mt5": "DOL$", "b3": "DOL"},
    notes="Tamanho do contrato: US$ 50.000.",
)

WIN = InstrumentSpec(
    symbol="WIN",
    name="Mini indice Ibovespa futuro (WIN)",
    asset_class=AssetClass.FUTURE,
    exchange="B3",
    currency="BRL",
    tick_size=5.0,          # -> R$ 1,00 por tick
    multiplier=0.20,        # R$ 0,20 por ponto
    session=SESSION_B3_INDEX_FUTURES,
    quote_convention="pontos do Ibovespa",
    vendor_symbols={"mt5": "WIN$", "b3": "WIN"},
    notes="Vencimento par (G,J,M,Q,V,Z), codigo WIN<M><AA>.",
)

IND = InstrumentSpec(
    symbol="IND",
    name="Indice Ibovespa futuro (IND)",
    asset_class=AssetClass.FUTURE,
    exchange="B3",
    currency="BRL",
    tick_size=5.0,          # -> R$ 5,00 por tick
    multiplier=1.0,
    session=SESSION_B3_INDEX_FUTURES,
    quote_convention="pontos do Ibovespa",
    vendor_symbols={"mt5": "IND$", "b3": "IND"},
)

# ------------------------------------------------------------------ proxies

USDBRL = InstrumentSpec(
    symbol="USDBRL",
    name="USD/BRL a vista (PROXY do WDO)",
    asset_class=AssetClass.FX_SPOT,
    exchange="OTC",
    currency="BRL",
    tick_size=0.0001,
    multiplier=1.0,
    session=SESSION_FX_SPOT_24H,
    quote_convention="reais por 1 dolar (5.20 = R$ 5,20 / US$)",
    vendor_symbols={"yahoo": "USDBRL=X"},
    is_proxy=True,
    proxy_of="WDO",
    notes=(
        "PROXY, nao negociavel. Spot interbancario sem cupom cambial, sem "
        "vencimento, sem volume publicado. Multiplique por 1000 para comparar "
        "com pontos de WDO (ver spot_to_wdo_points)."
    ),
)

IBOV = InstrumentSpec(
    symbol="IBOV",
    name="Indice Ibovespa a vista (PROXY do WIN/IND)",
    asset_class=AssetClass.INDEX,
    exchange="B3",
    currency="BRL",
    tick_size=1.0,
    multiplier=1.0,
    session=SESSION_B3_EQUITIES,
    quote_convention="pontos do indice",
    vendor_symbols={"yahoo": "^BVSP"},
    is_proxy=True,
    proxy_of="WIN",
    notes=(
        "PROXY, nao negociavel. O indice a vista segue o horario do mercado "
        "de acoes (10:00-17:00), nao o do futuro (09:00-18:25), e nao embute "
        "o carrego do futuro."
    ),
)

INSTRUMENTS: dict[str, InstrumentSpec] = {
    i.symbol: i for i in (WDO, DOL, WIN, IND, USDBRL, IBOV)
}


def get_instrument(symbol: str) -> InstrumentSpec:
    """Busca no registro; aceita tambem tickers ``.SA`` de acoes da B3."""
    key = symbol.strip().upper()
    if key in INSTRUMENTS:
        return INSTRUMENTS[key]
    if key.endswith(".SA"):
        return b3_equity(key)
    raise KeyError(
        f"instrumento desconhecido: {symbol!r}. Conhecidos: "
        + ", ".join(sorted(INSTRUMENTS))
        + " (ou qualquer ticker terminado em .SA)"
    )


def b3_equity(ticker: str, *, name: str = "") -> InstrumentSpec:
    """Constroi a spec de uma acao da B3 a partir do ticker Yahoo (``PETR4.SA``).

    Tick de R$ 0,01 e o padrao do mercado a vista para papeis liquidos.
    """
    ticker = ticker.strip().upper()
    base = ticker[:-3] if ticker.endswith(".SA") else ticker
    return InstrumentSpec(
        symbol=base,
        name=name or f"Acao B3 {base}",
        asset_class=AssetClass.EQUITY,
        exchange="B3",
        currency="BRL",
        tick_size=0.01,
        multiplier=1.0,
        session=SESSION_B3_EQUITIES,
        lot_size=100.0,
        quote_convention="reais por acao",
        vendor_symbols={"yahoo": f"{base}.SA", "mt5": base},
    )


def spot_to_wdo_points(spot: float) -> float:
    """Converte USD/BRL a vista (5.20) em pontos de WDO (5200.0).

    Continua sendo uma aproximacao: ignora a base futuro-spot (cupom
    cambial). Serve para escala/comparacao visual, nao para PnL.
    """
    return spot * 1000.0
