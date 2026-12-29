# quant_core

Motor quant modular, determinístico e anti-overfitting, construído sob quatro princípios:

1. **IA apenas como Pesquisadora Quant:** propõe hipóteses e gera código Python determinístico; **zero chamadas de LLM** no caminho de sinal, risco ou execução.
2. **Validação Anti-Overfitting como núcleo:** separação estrita IS/OOS (`HoldoutVault`), Walk-Forward real, CPCV, PBO, DSR com contador global de trials, custos realistas (maker/taker, slippage penalizado, funding histórico real) e análise por regime.
3. **Carteira Multi-Estratégia:** avaliação pela correlação real de retornos, contribuição marginal ao risco e *volatility targeting*.
4. **Arquitetura desacoplada de mercado:** Fase 1 focada em **Cripto (1h, 4h, 1D)** via Binance e Bybit (spot + perpétuos + funding + Open Interest); Fase 2 em **B3 day trade (WIN/WDO)** via `B3Base`, no pacote `quant_core.b3`.

## Estrutura

```text
quant_core/
├── configs/
│   ├── universe_crypto_phase1.yaml   # Universo líquido Cripto Fase 1
│   ├── holdout_registry.yaml         # Registro imutável de janelas de holdout (cripto)
│   ├── holdout_registry_b3.yaml      # Holdout da B3, separado do de cripto
│   └── validation_policy.yaml        # Política e thresholds anti-overfitting
├── src/quant_core/
│   ├── b3/                           # B3: importação de dados, simulador day trade e perfil de validação
│   ├── domain/                       # Contratos puros independentes de exchange/mercado
│   └── data/                         # Adaptadores (Binance/Bybit), ParquetDataStore, qualidade e HoldoutVault
└── tests/                            # Suíte offline + testes opcionais de rede (-m network)
```

## Uso rápido (Marco 1 — Pipeline de Dados)

```powershell
# Rodar testes offline
pytest

# Definir PYTHONPATH (ou instalar com pip install -e .)
$env:PYTHONPATH = "src"

# Verificar saúde das fontes (Binance + Bybit)
python -m quant_core.data.cli health

# Baixar histórico (1h, 4h, 1d — perp + spot + funding + OI)
# Nota PowerShell: sempre coloque listas com vírgula entre aspas ("1h,4h,1d")
python -m quant_core.data.cli sync --symbols "BTC,ETH,SOL" --timeframes "1h,4h,1d" --days 730 --include-spot --include-funding --include-oi

# Auditar qualidade e reconciliar Binance vs Bybit
python -m quant_core.data.cli audit --symbols "BTC,ETH,SOL" --timeframes "4h,1d"
python -m quant_core.data.cli reconcile --symbols "BTC,ETH,SOL" --timeframe 4h --funding

# Verificar status do HoldoutVault
python -m quant_core.data.cli holdout-status
```

## B3 day trade (Fase 2)

```powershell
pip install -e ../B3Base -e .

# Opção A: arquivo que você já tem (barras ou ticks do MT5, StrategyQuant, CSV OHLCV)
python -m quant_core.b3.cli import "C:\dados\WDO@N_BA.csv" --symbol WDO

# Opção B: baixar 1m do terminal MT5 aberto (Windows, pip install MetaTrader5)
# Baixa cada vencimento (WINZ22, WING23, ...) e emenda a série
python -m quant_core.b3.cli sync-mt5 --symbol WIN --start 2021-01-01
# Com a série contínua da corretora. Antes, em Ferramentas > Opções > Gráficos, ponha
# "Máx. barras no gráfico" em Unlimited e reabra o MT5; o padrão corta a série em ~100 mil candles
python -m quant_core.b3.cli sync-mt5 --symbol WIN --start 2021-01-01 --broker-symbol 'WIN$N'

python -m quant_core.b3.cli status
```

Na emenda, o contrato do dia é o que mais negociou no pregão anterior, e nenhum contrato é
operado no seu último dia de negociação (no WDO, o pregão antes do vencimento, em que o preço
fica preso à PTAX). `load_research_bars` desconta o salto das rolagens já ocorridas,
sem olhar para a frente (`adjust_rolls=False` devolve o preço real).

O importador descobre o fuso do arquivo pela abertura das 09:00, descarta candles fora do
pregão e lista pregões ausentes ou curtos. Os dados ficam em `quant_core/data/b3/`, fora do git.

```python
from quant_core.b3 import B3Account, B3DayTradeProfile, load_research_bars
from quant_core.validation import TrialCounter, validate_strategy

TRIALS = "data/reports/b3_trials.json"
trials = TrialCounter.load(TRIALS)          # toda hipótese testada conta no DSR
report = validate_strategy(
    minha_estrategia,
    load_research_bars("WIN", "5m"),        # já sem o holdout
    "5m",
    symbol="WIN",
    market=B3DayTradeProfile("WIN", B3Account(capital_brl=3_000, max_contracts=1)),
    trial_counter=trials,
)
trials.save(TRIALS)
```

O que muda em relação à cripto quando `market` é informado:

| | cripto | B3 day trade |
|---|---|---|
| tamanho | fração do capital | contratos inteiros |
| custo | % do nocional | R$ por contrato: taxas, corretagem, ISS, spread e slippage |
| execução | fechamento do candle anterior | abertura do candle seguinte ao sinal |
| fim do dia | carrega posição | zera a partir de 17:45; gap e rolagem nunca viram resultado |
| retorno avaliado | por candle, 365 dias | por pregão, 252 dias |
| causalidade | invariância à truncagem | idem, mais teste de defasagem de 1 candle |
| IR | não modela | 20% mensal com compensação de prejuízo (informado no resultado) |

**Holdout:** pesquisa até 2026-06-30. O segundo semestre de 2026 está trancado para uma única
avaliação final, e 2027 em diante para a seguinte.

**Limitações:**

- Stop e alvo só executam na abertura do candle seguinte. Para stops curtos, use 1m.
- Série contínua importada de CSV ou de `--broker-symbol` vem com o salto da rolagem. Ele não
  entra no resultado, mas distorce indicadores que cruzam a virada, como médias longas.
- As taxas padrão são valores divulgados por corretoras. Calibre com uma nota de corretagem
  real (`B3Base/docs/CUSTOS_E_IMPOSTOS.md`).
- Os gates usam o resultado antes do IR. O valor depois do IR sai em `net_after_tax_brl`.
