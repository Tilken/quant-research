# Spec de integração — B3Base ↔ pipeline do Econofisica

Contrato da interface que o pipeline consome. O objetivo é que a integração
na Semana 2 seja **só plugar**: o pipeline não importa `yfinance`, não sabe
o que é `USDBRL=X`, não calcula emolumento e não tem tabela de feriado.

**Direção da dependência:** Econofisica → B3Base. Nunca o contrário. O
B3Base não conhece estratégia, genoma, otimizador nem backtester.

---

## 1. Superfície pública (o que importar)

Tudo que o pipeline precisa sai de quatro pontos:

```python
from b3base import YahooAdapter, MT5Adapter, AdapterChain   # dados
from b3base import get_instrument, MarketData               # metadados
from b3base import B3SessionCalendar                        # sessão
from b3base.costs import apply_costs_and_tax, breakeven_points
```

Qualquer coisa fora disso é interno e pode mudar.

---

## 2. Interface de dados

### 2.1 `MarketDataAdapter` — o único jeito de pedir dado

```python
adapter.fetch(symbol, timeframe="1d", *, start=None, end=None, limit=None) -> MarketData
```

Métodos de capacidade, todos seguros de chamar sem conexão:

```python
adapter.is_available() -> bool            # nunca levanta exceção
adapter.health()       -> AdapterHealth   # diz o que falta para funcionar
adapter.supported_timeframes() -> tuple[Timeframe, ...]
adapter.max_lookback(timeframe) -> timedelta | None
adapter.supports(symbol, timeframe) -> bool
```

Implementações: `YahooAdapter`, `MT5Adapter`, `AdapterChain`.

### 2.2 `MarketData` — o formato canônico

```python
@dataclass
class MarketData:
    symbol: str              # canônico: "WDO", "USDBRL", "IBOV", "PETR4"
    timeframe: Timeframe
    df: pd.DataFrame         # ver contrato abaixo
    instrument: InstrumentSpec
    source: str              # "yahoo:USDBRL=X", "mt5:WDO$"
    fetched_at: datetime
    meta: dict
```

**Contrato do `df` — garantido por validação no construtor:**

| item | garantia |
|---|---|
| índice | `DatetimeIndex` **tz-aware em UTC**, nome `timestamp` |
| ordenação | estritamente crescente, sem duplicatas |
| colunas | exatamente `open, high, low, close, volume`, nessa ordem |
| dtype | `float64` em todas |
| timestamp | **início** do candle (left-labeled) |

Violar isso levanta `SchemaError` na hora da construção, não no meio do
backtest.

**Convenção de timestamp diário.** O Yahoo devolve data sem hora em `1d+`.
Ancoramos em 00:00 **no fuso da bolsa** e convertemos para UTC (Ibovespa:
03:00Z). Ancorar em 00:00 UTC pareceria mais simples e está errado — ao
converter de volta para BRT a barra cai no pregão anterior e todo
agrupamento por sessão sai deslocado em um dia. Ver
`meta["timestamp_convention"]`.

Helpers: `data.local()` (índice no fuso da bolsa, para inspeção),
`data.slice(start, end)`, `data.to_csv()` / `MarketData.from_csv()`,
`len(data)`, `data.start`, `data.end`.

### 2.3 `InstrumentSpec` — metadados do instrumento

```python
spec = get_instrument("WDO")
spec.tick_size      # 0.5   pontos
spec.multiplier     # 10.0  R$ por ponto por contrato
spec.tick_value     # 5.00  R$ por tick  (tick_size * multiplier)
spec.currency       # "BRL"
spec.session        # SessionSpec: 09:00-18:30 America/Sao_Paulo
spec.is_proxy       # False
spec.points_to_cash(10, contracts=3)   # 300.0
```

Registro: `WDO`, `DOL`, `WIN`, `IND`, `USDBRL`, `IBOV`, mais qualquer
ticker `.SA` (construído sob demanda).

### 2.4 Flag de proxy — o pipeline PRECISA checar

```python
if data.is_proxy:
    ...  # dado à vista, não é o contrato negociável
```

`USDBRL` e `IBOV` são proxies de `WDO` e `WIN`. Aceitável para features de
regime e correlação; **inválido** para PnL, custo de execução ou sinal de
entrada/saída. `meta["proxy_warning"]` traz o texto.

---

## 3. Padrão de consumo recomendado

```python
from b3base import AdapterChain, MT5Adapter, YahooAdapter

fonte = AdapterChain([MT5Adapter(), YahooAdapter()])

data = fonte.fetch("WDO", "5m", start="2026-01-01")   # MT5 quando conectado
# sem MT5: AdapterUnavailable, com a lista do que falta

data = fonte.fetch("USDBRL", "1d", start="2010-01-01")  # sempre funciona
```

`data.meta["resolved_by"]` diz qual adaptador atendeu. Registre isso junto
com o resultado do backtest: um resultado de WDO obtido via proxy não é
comparável a um obtido via MT5.

---

## 4. Interface de sessão

```python
from b3base import B3SessionCalendar
from b3base.calendars import SESSION_B3_FX_FUTURES

cal = B3SessionCalendar(SESSION_B3_FX_FUTURES)   # horário do WDO

cal.is_open(ts)                 # bool — ts precisa ser tz-aware
cal.reason_closed(ts)           # None | "fim de semana" | "feriado B3: ..." | ...
cal.session_window(date)        # SessionWindow(open_utc, close_utc, is_partial)
cal.is_trading_day(date)        # bool

cal.session_dates(df.index)     # Series: timestamp -> data local do pregão
cal.filter_trading_hours(df)    # descarta candles fora do pregão
cal.overnight_gaps(df)          # DataFrame: prev_close, open, gap_points, gap_pct
cal.missing_sessions(df.index, start, end)   # pregões ausentes = dado furado
```

**Recomendação forte:** rode `missing_sessions` antes de todo backtest e
`filter_trading_hours` antes de calcular qualquer feature que atravesse o
fechamento. O B3 não é 24/7 — retorno calculado sobre o gap overnight não é
retorno intradiário.

Use `session_dates` para o `groupby` de sessão. Agrupar por data UTC quebra
o pregão brasileiro ao meio.

---

## 5. Interface de custos e imposto

### 5.1 Por trade

```python
from b3base.costs import compute_round_trip_costs, BROKER_TIPICO

b = compute_round_trip_costs(
    get_instrument("WDO"), contracts=1,
    entry_price=5000.0, exit_price=5020.0, side="long",
    config=BROKER_TIPICO, is_day_trade=True,
)
b.gross_pnl, b.total_costs, b.net_pnl_before_tax
b.brokerage, b.iss, b.exchange_fees, b.spread_cost, b.slippage_cost
```

### 5.2 Filtro de viabilidade — use isso cedo

```python
from b3base.costs import breakeven_points
breakeven_points(get_instrument("WDO"), contracts=1)
# {'total_cost_brl': 7.40, 'breakeven_points': 0.74, 'breakeven_ticks': 1.48}
```

Uma estratégia de WDO precisa render **mais de ~1,5 tick por trade** só para
empatar. Descarte candidatos abaixo disso antes de gastar CPU com eles.

### 5.3 Sobre um log de trades (o ponto de integração principal)

```python
from b3base.costs import apply_costs_and_tax

out = apply_costs_and_tax(trades_df, broker=BROKER_TIPICO)
out.gross_pnl, out.total_costs, out.net_before_tax, out.total_tax, out.net_after_tax
out.trades    # log + colunas de custo por trade
out.monthly   # apuração mensal de IR por cesta, com compensação
out.summary()
```

**Formato do log** (o pipeline produz, o B3Base consome):

| coluna | tipo | conteúdo |
|---|---|---|
| `entry_time` | timestamp tz-aware | abertura |
| `exit_time` | timestamp tz-aware | fechamento |
| `symbol` | str | `"WDO"`, `"WIN"`, … |
| `side` | str | `"long"` / `"short"` |
| `contracts` | float | quantidade |
| `entry_price` | float | pontos |
| `exit_price` | float | pontos |

O regime (day trade × comum) é inferido comparando a **data local da
sessão** de entrada e saída — é assim que a Receita classifica. O pipeline
não precisa marcar nada.

Detalhes e premissas: [CUSTOS_E_IMPOSTOS.md](CUSTOS_E_IMPOSTOS.md).

---

## 6. Erros — todos herdam de `AdapterError`

| exceção | significado | o que o pipeline faz |
|---|---|---|
| `AdapterUnavailable` | fonte fora do ar / não configurada | cai para a próxima fonte, ou aborta com a mensagem |
| `SymbolNotSupported` | fonte não tem esse símbolo | erro de configuração, aborta |
| `TimeframeNotSupported` | fonte não tem esse timeframe | erro de configuração, aborta |
| `LookbackExceeded` | janela maior que o limite da fonte | reduza a janela ou troque a fonte |
| `NoDataReturned` | fonte respondeu vazio | trate como falha, não como "sem trades" |
| `SchemaError` | dado violou o contrato de OHLCV | bug no adaptador, reporte |

`AdapterUnavailable` é **estado esperado**, não bug: é o MT5 antes da
corretora estar configurada.

---

## 7. Garantias de estabilidade

O que **não** muda sem bump de versão:

- assinatura de `fetch()` e o contrato do `df`;
- nomes e semântica das colunas OHLCV e do índice UTC;
- nomes canônicos dos símbolos (`WDO`, `WIN`, `USDBRL`, `IBOV`);
- campos de `InstrumentSpec`, `CostBreakdown` e `MonthlyTaxResult`;
- hierarquia de exceções.

O que **pode** mudar: os números default de emolumento e spread (são
premissas a calibrar, ver `CUSTOS_E_IMPOSTOS.md`), e o conteúdo de `meta`,
que é informativo.

---

## 8. Checklist de integração (Semana 2)

- [ ] `python -m b3base.cli health` roda e mostra Yahoo OK
- [ ] Pipeline importa só da superfície pública da seção 1
- [ ] Pipeline usa `AdapterChain([MT5Adapter(), YahooAdapter()])`
- [ ] Pipeline checa `data.is_proxy` e registra `meta["resolved_by"]`
- [ ] Pipeline roda `missing_sessions()` antes do backtest
- [ ] Pipeline passa o log de trades por `apply_costs_and_tax()` e reporta
      resultado **líquido de custo e IR**, nunca bruto
- [ ] Candidatos filtrados por `breakeven_points()` antes da otimização
- [ ] Emolumentos calibrados contra uma nota de corretagem real
