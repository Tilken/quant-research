# Calendário e sessões da B3

O B3 **não é 24/7**. Esse fato contamina qualquer feature que atravesse o
fechamento: retorno, volatilidade, média móvel, ATR. Este módulo existe
para que o pipeline nunca trate um gap overnight como variação intradiária.

---

## 1. Horários de negociação (FATO — fonte oficial B3)

| instrumento | pré-abertura | negociação | observações |
|---|---|---|---|
| **DOL / WDO** | 08:55 | **09:00 – 18:30** | janela de ajuste 15:50–16:00 |
| **IND / WIN** | 08:55 | **09:00 – 18:25** | call de fechamento 18:25; ajuste 17:00–17:15; no dia do vencimento o contrato vincendo encerra às 17:00 |
| **Ações à vista** | 09:30–09:45 | **10:00 – 16:55** | call de fechamento 16:55–17:00; after-market 17:30–18:00 |

Horários em **hora de Brasília** (`America/Sao_Paulo`).

Fontes:
- [Horário de negociação — derivativos, câmbio e dólar pronto](https://www.b3.com.br/pt_br/solucoes/plataformas/puma-trading-system/para-participantes-e-traders/horario-de-negociacao/derivativos/cambio-e-dolar-pronto/)
- [Horário de negociação — derivativos, índices](https://www.b3.com.br/pt_br/solucoes/plataformas/puma-trading-system/para-participantes-e-traders/horario-de-negociacao/derivativos/indices/)
- [Horário de negociação — ações](https://www.b3.com.br/pt_br/solucoes/plataformas/puma-trading-system/para-participantes-e-traders/horario-de-negociacao/acoes/)

**PREMISSA:** as páginas oficiais consultadas em 2026-09-29 não publicam
tabela separada para o horário de verão do hemisfério norte. Os horários
acima são tratados como válidos o ano todo. A B3 emite Ofício Circular
quando ajusta sazonalmente — se isso ocorrer, sobrescreva o `SessionSpec`
do instrumento em vez de editar o módulo:

```python
from dataclasses import replace
from b3base.calendars import SESSION_B3_FX_FUTURES
import datetime as dt
sessao_verao = replace(SESSION_B3_FX_FUTURES, close=dt.time(17, 30))
```

Note que a nota de "mercado 24h" do `USDBRL` é outra coisa: o câmbio à
vista é OTC e negocia praticamente ininterrupto em dias úteis. Por isso
`SESSION_FX_SPOT_24H` tem `continuous_24h=True` e ignora feriados da B3.

---

## 2. Feriados

O calendário é **regra derivada**, não cópia do PDF da B3: feriados fixos +
datas móveis calculadas a partir da Páscoa (algoritmo gregoriano).

### Sem negociação

| data | feriado |
|---|---|
| 01/01 | Confraternização Universal |
| Páscoa − 48, −47 | Carnaval (segunda e terça) |
| Páscoa − 2 | Sexta-feira Santa |
| 21/04 | Tiradentes |
| 01/05 | Dia do Trabalho |
| Páscoa + 60 | Corpus Christi |
| 07/09 | Independência |
| 12/10 | N. Sra. Aparecida |
| 02/11 | Finados |
| 15/11 | Proclamação da República |
| 20/11 | Consciência Negra (nacional desde 2024) |
| 25/12 | Natal |
| **24/12** | **véspera de Natal — sem pregão** |
| **31/12** | **véspera de Ano Novo — sem pregão** |

24/12 e 31/12 não são feriados legais, mas a B3 **não tem sessão de
negociação** nessas datas. Confirmado no comunicado oficial de 2026.

### Sessão parcial

**Quarta-feira de Cinzas** (Páscoa − 46): pré-abertura 12:45, negociação a
partir de **13:00**. É dia útil com sessão curta, não feriado —
`session_window()` devolve a janela reduzida com `is_partial=True`.

### Premissas históricas

1. **A partir de 2022** a B3 deixou de observar feriados estaduais e
   municipais de São Paulo (25/01, 09/07). O comunicado de 2026 confirma
   09/07 como dia normal. Para anos **≤ 2021** o módulo inclui esses
   feriados, porque backtest longo em dado diário atravessa esse período.
2. **20/11** é feriado nacional desde 2024 (Lei 14.759/2023). Até 2021 a B3
   já parava por ser feriado municipal de SP; em **2022 e 2023 houve
   negociação normal**.

### Validação

O calendário derivado para 2026 bate **exatamente** com o comunicado
oficial da B3 (`test_2026_matches_official_b3_communique`), incluindo a
ausência correta de 15/11 (domingo em 2026).

Validação cruzada contra dado real: o Ibovespa diário do Yahoo de 2024-01-01
em diante tem **687 candles e 0 pregões ausentes** contra este calendário.

### Ajustes pontuais

A B3 publica alterações eventuais (luto oficial, incidentes). Parametrize,
não edite:

```python
from b3base.calendars import B3HolidayCalendar
import datetime as dt
cal = B3HolidayCalendar(
    extra_holidays={dt.date(2026, 3, 10): "luto oficial"},
    removed_holidays=[dt.date(2026, 5, 1)],
)
```

---

## 3. API

```python
from b3base import B3SessionCalendar
from b3base.calendars import SESSION_B3_FX_FUTURES

cal = B3SessionCalendar(SESSION_B3_FX_FUTURES)   # WDO

cal.is_open(ts)                 # ts precisa ser tz-aware; naive levanta ValueError
cal.reason_closed(ts)           # None | "fim de semana" | "feriado B3: Natal" | ...
cal.is_trading_day(date)
cal.session_window(date)        # SessionWindow(open_utc, close_utc, is_partial)
```

Timestamp naive é **rejeitado de propósito**. Adivinhar fuso é a origem
mais comum de erro silencioso em dado brasileiro.

### Segmentação e qualidade

```python
cal.session_dates(df.index)     # timestamp -> data local do pregão
cal.filter_trading_hours(df)    # descarta fora do pregão
cal.overnight_gaps(df)          # prev_close, open, gap_points, gap_pct
cal.missing_sessions(df.index, start, end)   # pregões ausentes
```

**Use `session_dates` para agrupar por pregão.** Agrupar por data UTC
quebra a sessão brasileira: 18:00 BRT é 21:00 UTC do mesmo dia, mas o
diário ancorado em 00:00 UTC cairia no dia anterior em BRT. Foi exatamente
esse bug que o adaptador Yahoo corrigiu ao ancorar o diário em 00:00 no
fuso da bolsa.

**Gaps overnight.** No WDO o gap costuma dominar o risco de um trade
intradiário: o mercado fecha 18:30 e reabre 09:00, com o dólar global
tendo andado a noite inteira. `overnight_gaps()` quantifica isso — rode
antes de decidir se a estratégia pode carregar posição.

**`missing_sessions` antes de todo backtest.** Pregão esperado que não
aparece nos dados é dado furado; descobrir isso depois do resultado é caro.

---

## 4. Fonte do dia útil bancário

`darf_due_date()` usa o calendário de pregão da B3 como proxy de dia útil
bancário para o vencimento do DARF. Aproximação boa, com a ressalva de que
banco e bolsa podem divergir em casos raros.
