# Modelo de custo e tributação — premissas e fontes

Documento de referência do que `b3base/costs/` calcula, **com o que é fato
oficial e o que é premissa a calibrar claramente separado**.

---

## 1. Por que isso decide a viabilidade da estratégia

Números do WDO, 1 contrato:

| item | valor |
|---|---|
| 1 tick (0,5 ponto) | **R$ 5,00** |
| emolumentos + registro, round trip | **R$ 2,40** |
| spread cruzado (0,5 tick por lado) | **R$ 5,00** |
| **custo total, corretagem zero** | **R$ 7,40 = 1,48 tick** |
| custo total, perfil pessimista | R$ 13,45 = **2,69 ticks** |

Uma estratégia de WDO precisa render **mais de ~1,5 tick por trade só para
empatar**, e quase 3 ticks no cenário conservador. Depois disso ainda vem
20% de IR sobre o que sobrar.

Isso não escala: o custo do WDO é **por contrato**, então dobrar a posição
dobra o custo. O breakeven **em pontos** não melhora com tamanho
(`test_breakeven_points_scale_invariant`). Só corretagem por boleta dilui.

```bash
python -m b3base.cli costs WDO --contracts 1
```

---

## 2. Custos de transação

### 2.1 Componentes

| componente | como é modelado | onde |
|---|---|---|
| corretagem | R$/contrato/lado e/ou R$/boleta/lado | `BrokerCostConfig` |
| ISS | % sobre a corretagem (2–5%) | `iss_rate` |
| emolumentos B3 | por contrato **ou** % do nocional | `ExchangeFeeSpec` |
| taxa de registro | idem, somada aos emolumentos | `ExchangeFeeSpec` |
| spread | ticks por lado × `tick_value` | `spread_ticks` |
| slippage | ticks por lado × `tick_value` | `slippage_ticks` |

Spread e slippage são separados de propósito: o spread é estrutural
(atravessar o book), o slippage é condicional (abertura, notícia, leilão).
Dá para estressar um sem mexer no outro.

### 2.2 Estrutura oficial da B3 (FATO)

Para derivativos financeiros a B3 cobra uma **Taxa Unificada**, percentual
sobre o valor de referência do contrato, com:

- tabela por faixa de **ADV** (volume médio diário do participante);
- **fator do contrato**, específico por produto;
- **redução de day trade** (percentual de desconto);
- **PIS/COFINS 9,25% e ISS 2–5% já embutidos** nas taxas divulgadas.

Fonte: [tarifas de listados à vista e derivativos, B3](https://www.b3.com.br/pt_br/produtos-e-servicos/tarifas/listados-a-vista-e-derivativos/)

Por isso `ExchangeFeeSpec` tem dois modos:

```python
FeeMode.PER_CONTRACT    # R$ fixo por contrato por lado — como aparece na nota
FeeMode.NOTIONAL_RATE   # % do nocional × fator, com redução de day trade
```

### 2.3 Valores default (PREMISSA — CALIBRAR)

⚠️ Os defaults **não são a tabela oficial da B3**. São valores de
referência divulgados por corretoras:

| contrato | R$/contrato/lado | round trip |
|---|---|---|
| WDO | 1,20 | 2,40 |
| WIN | 0,25 | 0,50 |
| DOL | 6,00 | 12,00 |
| IND | 1,25 | 2,50 |

Esses números **variam**:
- com a faixa de ADV do participante;
- com a **cotação do dólar do fechamento do mês anterior** (a taxa do WDO é
  indexada);
- com a política da corretora.

**Calibre com uma nota de corretagem real antes de decidir capital.** A
diferença entre R$ 1,20 e R$ 1,60 por lado é 33% do custo de taxa — em
estratégia de edge fino isso é a diferença entre viável e inviável.

```python
from b3base.costs import BrokerCostConfig, ExchangeFeeSpec
meu = BrokerCostConfig(
    name="minha-corretora",
    brokerage_per_contract=0.0,
    spread_ticks=0.5,
).with_fees("WDO", ExchangeFeeSpec(registration=0.70, trading=0.58,
                                   source="nota de corretagem 2026-09"))
```

### 2.4 Perfis prontos

| perfil | corretagem | ISS | spread | slippage | uso |
|---|---|---|---|---|---|
| `BROKER_ZERO_CORRETAGEM` | R$ 0 | 0% | 0,5 tick | 0 | piso otimista |
| `BROKER_TIPICO` | R$ 0,50/contrato | 5% | 0,5 tick | 0,5 tick | **cenário base** |

Valide contra o `BROKER_TIPICO`. Estratégia que só sobrevive no perfil
otimista não sobrevive ao mercado.

---

## 3. Tributação (pessoa física residente)

### 3.1 Alíquotas (FATO)

Base legal: **IN RFB 1.585/2015**, **Lei 9.959/2000** (day trade),
**Lei 11.033/2004** (IRRF).

| operação | IR | IRRF ("dedo-duro") |
|---|---|---|
| **Day trade** (qualquer ativo) | **20%** | 1% sobre o ganho líquido do dia |
| Futuros, não day trade | 15% | 0,005% sobre a soma dos ajustes, se positiva |
| Ações à vista, não day trade | 15% | 0,005% sobre o valor da venda |

**A diferença day trade × swing é de 5 pontos percentuais**, e vale para
qualquer ativo — não é específico de futuro. Para o mesmo resultado bruto,
o swing entrega ~6,25% mais no líquido. Isso não compensa carregar WDO
overnight sem modelar o gap (ver `overnight_gaps`), mas entra na conta na
hora de escolher o horizonte.

### 3.2 Compensação de prejuízo (FATO)

Regra da IN RFB 1.585/2015, implementada em `BrazilTaxEngine`:

- prejuízo de **day trade** só compensa ganho de **day trade**;
- prejuízo de operação **comum** só compensa ganho **comum**;
- **as duas cestas não se misturam** (`test_buckets_do_not_mix`);
- **sem prazo limite**: o saldo é carregado indefinidamente, inclusive para
  anos seguintes (`test_carryforward_crosses_years`).

Consequência para backtest: apurar imposto sobre o resultado anual inteiro
**superestima o líquido**. A apuração é mensal, e um mês bom paga imposto
mesmo que o ano feche no zero — o prejuízo posterior só volta como crédito
futuro. `apply_costs_and_tax()` faz isso mês a mês, na ordem cronológica.

### 3.3 Apuração e recolhimento (FATO)

- apuração **mensal**; DARF até o **último dia útil do mês seguinte**;
- código **6015** (renda variável PF);
- DARF abaixo de **R$ 10,00** não é recolhido: acumula (art. 68 da Lei
  9.430/1996) — implementado em `min_darf`;
- o **IRRF é antecipação**: abate o imposto do mês e, se sobrar, vira
  crédito para meses seguintes.

`darf_due_date(ano, mes)` calcula o vencimento usando o calendário de
pregão da B3 como proxy de dia útil bancário.

### 3.4 Isenção de R$ 20.000 — cuidado

A isenção mensal vale **apenas para vendas de ações à vista em operações
comuns**.

**Não existe isenção para futuros. Não existe isenção para day trade.**

Por isso `DEFAULT_FUTURES_TAX` tem `monthly_exemption_sales=0.0`. Quem
modela WDO com isenção de R$ 20 mil superestima o líquido de forma grosseira.

### 3.5 Exemplo

```python
from b3base.costs import BrazilTaxEngine, TaxBucket

eng = BrazilTaxEngine()
eng.apply_month(2026, 1, {TaxBucket.DAY_TRADE: -4_000.0})   # prejuízo
r = eng.apply_month(2026, 2, {TaxBucket.DAY_TRADE: 10_000.0})
r[TaxBucket.DAY_TRADE]
# base 6.000 (10.000 - 4.000 compensados), IR 1.200, DARF 1.100 (IRRF 100)
```

---

## 4. Limites deste modelo

Não trata: pessoa jurídica, não residente, fundos, estratégias combinadas
com opções, compensação de IRRF entre corretoras diferentes, nem o custo de
carrego/margem. Não substitui contador.

O que ele faz bem, e é para isso que existe: dizer se o edge bruto de uma
estratégia de WDO sobrevive a custo e imposto.

---

## 5. Fontes

- [Tarifas de listados à vista e derivativos — B3](https://www.b3.com.br/pt_br/produtos-e-servicos/tarifas/listados-a-vista-e-derivativos/)
- [Futuro Mini de Taxa de Câmbio de Reais por Dólar Comercial — B3 Educação](https://edu.b3.com.br/w/mini-dolar)
- IN RFB 1.585/2015 — consolidação do IR sobre aplicações financeiras
- Lei 9.959/2000 — tributação de day trade
- Lei 11.033/2004 — IRRF em renda variável
- Lei 9.430/1996, art. 68 — valor mínimo de DARF
