# MT5 — o que falta para ligar o WDO real

O adaptador `b3base/adapters/mt5.py` está **estruturado e testado**; o que
falta é exclusivamente conexão com corretora. Este documento é a lista do
que depende de você.

## Por que MT5 e não Yahoo

O Yahoo **não publica contratos futuros da B3**. Não existe `WDO` no Yahoo,
nem por aproximação. O que existe é `USDBRL=X`, o câmbio à vista — proxy
com base, horário e volume diferentes (ver README).

O MT5 de corretora brasileira publica o contrato de verdade: WDO e WIN por
vencimento e nas séries contínuas `WDO$`/`WIN$`, com M1 real, volume e
book. É a única fonte gratuita prática do instrumento que você vai operar.

## Passo a passo

### 1. Conta em corretora BR com MetaTrader 5

Conta **demo serve** para baixar histórico. Corretoras brasileiras que
oferecem MT5: XP, Clear, Rico, Modal, Genial, BTG, Terra.

O que anotar: **login**, **senha** e o **nome exato do servidor** (ex.:
`ClearInvestimentos-DEMO`) — aparece na tela de login do terminal.

### 2. Instalar e logar no terminal

Baixe o instalador **da corretora** (não o genérico da MetaQuotes: o
genérico não vem com os símbolos da B3). Faça login e confirme no canto
inferior direito que aparece a conexão com o servidor.

### 3. Habilitar os símbolos no Market Watch

**Este é o passo que mais falha.** Símbolo não habilitado não devolve
histórico, e o erro que volta é genérico.

```
Market Watch → clique direito → Símbolos → B3 → Futuros
  ☑ WDO$   (mini dólar, série contínua)
  ☑ WIN$   (mini índice, série contínua)
  ☑ WDOZ26 (opcional: vencimento específico)
```

**Contínuo (`WDO$`) × vencimento (`WDOZ26`):**

| | contínuo `WDO$` | vencimento `WDOZ26` |
|---|---|---|
| histórico | longo, emendado | só a vida do contrato |
| rolagem | já feita pela corretora | você faz |
| preço no rollover | tem salto artificial na emenda | limpo |
| uso | pesquisa, feature de regime | execução, backtest fiel |

Comece pelo contínuo para ter histórico. Para validar a estratégia que vai
rodar de verdade, use vencimentos e trate a rolagem explicitamente — o
salto do contínuo vira trade fantasma no backtest.

Algumas corretoras usam sufixos diferentes (`WDO$N`, `WDO$D`). O adaptador
cobre isso:

```python
MT5Adapter(symbol_overrides={"WDO": "WDO$N"})
```

### 4. Forçar o download do histórico

O terminal só guarda o que você já olhou.

```
Ferramentas → Opções → Gráficos → "Máx. barras no gráfico" = Ilimitado
```

Depois abra o gráfico de `WDO$` em **M1** e role para trás até parar de
carregar. Sem isso, `copy_rates_range` devolve vazio para datas antigas e
parece bug do código.

### 5. Instalar o pacote Python

```bash
pip install MetaTrader5
```

Requisitos do pacote (MetaQuotes): **Windows** e **Python 64-bit**. Não
funciona em Linux/macOS nativo nem em Python 32-bit.

### 6. Credenciais (opcional)

Com o terminal já aberto e logado, `mt5.initialize()` anexa na sessão
existente e **nada mais é necessário**. Para login programático:

```bash
setx B3BASE_MT5_LOGIN    123456
setx B3BASE_MT5_PASSWORD sua-senha
setx B3BASE_MT5_SERVER   ClearInvestimentos-DEMO
```

Senha **não vai para o código nem para o git** — `MT5Config` lê do ambiente
e o `__repr__` mascara o valor.

### 7. Validar

```bash
python -m b3base.cli health
```

Esperado depois do setup:

```
[OK] mt5: conectado: conta 123456 @ ClearInvestimentos-DEMO (Clear), moeda BRL
```

Então:

```python
from b3base.adapters import MT5Adapter
data = MT5Adapter().fetch("WDO", "5m", start="2026-01-01")
print(data, data.df.tail())
```

## Comportamento sem conexão (hoje)

Nada quebra:

```python
adapter = MT5Adapter()
adapter.is_available()   # False, sem exceção
print(adapter.health())  # lista todas as pendências acima
adapter.fetch("WDO", "5m")
# AdapterUnavailable: MetaTrader 5 não conectado — pacote MetaTrader5
# não instalado. Pendências: ...
```

Com `AdapterChain([MT5Adapter(), YahooAdapter()])` o pipeline continua
rodando no proxy e sinaliza a degradação via `is_proxy` e
`meta["resolved_by"]`.

## Ponto a validar na primeira conexão

**Fuso do servidor.** O MT5 devolve o timestamp das barras no horário do
**servidor da corretora**, que costuma ser UTC+2/+3 (herança de servidor
europeu) e **não** BRT. O adaptador hoje interpreta o campo `time` como
epoch UTC, que é o comportamento documentado do pacote.

Confirme assim na primeira conexão:

```python
data = MT5Adapter().fetch("WDO", "5m", limit=500)
print(data.local().index[0])   # a primeira barra do dia deve ser 09:00 BRT
```

Se a primeira barra não cair às 09:00, o servidor está publicando em outro
fuso e precisamos aplicar um deslocamento no adaptador. Isso está anotado
em `meta["mt5_server_time_note"]` de todo `MarketData` do MT5. (O comando
`python -m quant_core.b3.cli sync-mt5` já faz essa detecção e corrige o fuso sozinho.) Um erro de
fuso aqui desloca todo o intradiário e invalida qualquer filtro de horário.

## Resumo do que depende de você

| # | item | tempo |
|---|---|---|
| 1 | conta (demo serve) em corretora BR com MT5 | ~15 min |
| 2 | instalar terminal da corretora e logar | ~10 min |
| 3 | habilitar `WDO$` / `WIN$` no Market Watch | 2 min |
| 4 | barras ilimitadas + rolar o gráfico M1 para baixar histórico | ~10 min |
| 5 | `pip install MetaTrader5` | 1 min |
| 6 | rodar `python -m b3base.cli health` e me mandar a saída | 1 min |
| 7 | validar o fuso do servidor (primeira barra às 09:00 BRT) | 2 min |

Nada disso exige mudança de código, exceto o item 7 se o fuso divergir.
