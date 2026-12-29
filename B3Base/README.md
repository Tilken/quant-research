# B3Base

Camada **desacoplada** de dados, custos e calendário de mercados não-cripto
(B3 e forex), para ser consumida por um pipeline de trading através de uma
interface única.

Foco: **mini dólar (WDO)**, e por tabela mini índice (WIN) e USD/BRL.

Este módulo **não** contém estratégia, otimização, nem busca de genoma. Ele
responde três perguntas e só isso:

1. **Que dado eu tenho?** (`MarketData`, adaptadores Yahoo e MT5)
2. **Quanto custa operar?** (emolumentos, corretagem, spread, IR)
3. **Quando o mercado está aberto?** (calendário e sessões da B3)

```
b3base/
├── models.py          # MarketData, InstrumentSpec, Timeframe, SessionSpec
├── instruments.py     # WDO, WIN, DOL, IND, USDBRL, IBOV, ações .SA
├── adapters/
│   ├── base.py        # MarketDataAdapter (interface) + AdapterChain
│   ├── yahoo.py       # USDBRL=X, ^BVSP, *.SA  (funcional)
│   └── mt5.py         # WDO/WIN intradiário    (scaffold, falta corretora)
├── costs/
│   ├── fees.py        # corretagem, emolumentos B3, spread, slippage
│   ├── tax.py         # IR: 20% day trade, 15% comum, compensação
│   └── aggregate.py   # aplica custo + IR sobre um log de trades
├── calendars/
│   ├── holidays.py    # feriados B3, sessões parciais
│   └── sessions.py    # horário de pregão, gaps overnight, segmentação
└── cli.py             # python -m b3base.cli health|fetch|costs|calendar
```

## Instalação

```bash
pip install -e .           # pandas + yfinance
pip install -e ".[mt5]"    # + MetaTrader5 (Windows, Python 64-bit)
```

## Uso em 30 segundos

```python
from b3base import YahooAdapter, B3SessionCalendar, get_instrument
from b3base.costs import breakeven_points

data = YahooAdapter().fetch("USDBRL", "1d", start="2020-01-01")
print(data)
# <MarketData USDBRL 1d n=1700 [2020-01-01 00:00Z -> 2026-09-29 00:00Z] src=yahoo:USDBRL=X>

breakeven_points(get_instrument("WDO"), contracts=1)
# {'total_cost_brl': 7.40, 'breakeven_points': 0.74, 'breakeven_ticks': 1.48, ...}
```

```bash
python -m b3base.cli health        # o que está disponível agora
python -m b3base.cli costs WDO     # custo de round trip e breakeven
python -m b3base.cli calendar 2026 # feriados e pregões do ano
```

## Dado real já baixado

`examples/download_samples.py` baixa de verdade e grava em `data/samples/`.
Resultado da execução em **2026-09-29**:

| arquivo | símbolo | TF | candles | período |
|---|---|---|---|---|
| `usdbrl_1d.csv` | USDBRL=X | 1d | **5.505** | 2003-12-01 → 2026-09-29 |
| `ibov_1d.csv` | ^BVSP | 1d | **6.627** | 2000-01-03 → 2026-09-29 |
| `petr4_1d.csv` | PETR4.SA | 1d | **2.923** | 2015-01-02 → 2026-09-29 |
| `usdbrl_1h.csv` | USDBRL=X | 1h | **8.603** | 2024-09-30 → 2026-09-29 |
| `usdbrl_5m.csv` | USDBRL=X | 5m | **5.384** | 2026-08-03 → 2026-09-29 |

Validação cruzada: o Ibovespa diário de 2024-01-01 em diante tem **687
candles e 0 pregões ausentes** contra o calendário de feriados deste módulo
— ou seja, calendário e dado real concordam.

## ⚠️ USD/BRL é PROXY do WDO, não o contrato

`USDBRL=X` é o **câmbio à vista interbancário**. Não é o futuro de dólar.
Diferenças que importam:

| | USD/BRL à vista (Yahoo) | WDO (B3) |
|---|---|---|
| carrego | nenhum | embute cupom cambial; existe base spot-futuro |
| horário | ~24h | 09:00–18:30 (BRT) |
| volume | não publicado (coluna zerada) | real, por contrato |
| vencimento | não tem | mensal, exige rolagem |

**Use para:** regime de volatilidade, correlação, features macro, histórico
longo diário.
**Não use para:** estimar entrada/saída, custo de execução ou PnL de WDO.

O mesmo vale para `^BVSP` em relação a WIN/IND. Todo `MarketData` de proxy
vem com `is_proxy == True` e um `meta["proxy_warning"]`.

## Limites reais do Yahoo

Impostos pelo servidor do Yahoo, não pela biblioteca. O adaptador valida
**antes** de gastar a requisição e falha com mensagem explícita.

| intervalo | histórico máximo | uso viável |
|---|---|---|
| `1m` | 7 dias | quase nada |
| `5m`, `15m`, `30m` | 60 dias | encanamento, não validação |
| `1h` | 730 dias (~2 anos) | contexto |
| `1d`, `1wk`, `1mo` | completo | **décadas — é aqui que o Yahoo serve** |

```python
YahooAdapter().fetch("USDBRL", "5m", start="2020-01-01")
# LookbackExceeded: o Yahoo só entrega 60 dias de histórico em 5m ...
```

Passe `strict_lookback=False` para encurtar automaticamente com um aviso.

**Consequência para a pesquisa:** 60 dias de 5m é ruído amostral para
validar uma estratégia intradiária de WDO. O intradiário sério vem do MT5.

## Status do MT5

Scaffold completo e testado (mapeamento de símbolos, timeframes,
normalização), **sem conexão**. Sem o terminal conectado ele não quebra:
`is_available()` → `False`, `health()` lista as pendências, `fetch()`
levanta `AdapterUnavailable` com a instrução de setup.

```python
from b3base.adapters import AdapterChain, MT5Adapter, YahooAdapter
fonte = AdapterChain([MT5Adapter(), YahooAdapter()])  # MT5 quando houver, proxy até lá
```

O que depende de você: **[docs/MT5_SETUP.md](docs/MT5_SETUP.md)**.

## Documentação

- **[docs/INTEGRACAO.md](docs/INTEGRACAO.md)** — a interface que o pipeline
  do Econofisica vai consumir. Leia este antes de integrar.
- **[docs/MT5_SETUP.md](docs/MT5_SETUP.md)** — o que configurar para ligar
  o WDO real.
- **[docs/CUSTOS_E_IMPOSTOS.md](docs/CUSTOS_E_IMPOSTOS.md)** — modelo de
  custo e tributação, premissas e fontes.
- **[docs/CALENDARIO_B3.md](docs/CALENDARIO_B3.md)** — feriados, horários,
  gaps overnight.

## Testes

```bash
pytest              # 138 testes offline
pytest -m network   # 3 testes que batem no Yahoo de verdade
```

## Fontes

Apenas oficiais: páginas de horário de negociação e calendário da B3
(PUMA Trading System), comunicado oficial do calendário 2026, B3 Educação
para especificação de contrato, IN RFB 1.585/2015 e Leis 9.959/2000 e
11.033/2004 para tributação, pacotes `yfinance` e `MetaTrader5`. As
premissas que **não** são oficiais estão marcadas como tal no código e em
`docs/CUSTOS_E_IMPOSTOS.md`.
