# schwab-dual-engine

**Dual-track quantitative trading engine** con capa adaptativa diaria.

Deriva de `schwabV7` (mismo modelo SOL calibrado sobre 100 tickers) pero corre
**dos pistas en paralelo**:

- **PAPER** — laboratorio: opera **TODOS** los 100 tickers, sin filtros, sin cap
  de capital. Genera el "ground truth" contra el cual comparar la pista LIVE.
- **LIVE** — producción: opera con filtros dinámicos ajustados **cada día a
  las 4:30 PM ET** basados en el comportamiento del día previo (analizado
  contra la pista PAPER como referencia).

## 🎯 Objetivo

Maximizar el ROI dando **5× capital** a los tickers "estrella" (top-6 por
avg_pnl+conversion+velocity), **cero capital real** a los "en observación"
(no venden hace 3 días) y capital normal al resto.

Con presupuesto $180k:
- **6 STAR** × $15,000 = $90,000
- **~90 NORMAL** × $1,000 = $90,000
- **~20 OBSERVATION** × $0 (paper-only, esperando recalibración semanal)

## 📊 Arquitectura

```
                     ┌─────────────────────────────┐
                     │  Schwab (via api local :80) │
                     └──────────────┬──────────────┘
                                    │  quotes/VIX/cash real
                     ┌──────────────▼──────────────┐
                     │      dual_engine.py         │
                     │   1 tick router → 2 tracks  │
                     └──┬──────────────────────┬───┘
                        │                      │
             ┌──────────▼──────────┐  ┌────────▼─────────┐
             │  PAPER TRACK        │  │  LIVE TRACK      │
             │  todos 100 tickers  │  │  filtrado tiers  │
             │  sin filtros        │  │  boost 5x stars  │
             │  fills simulados    │  │  fills reales    │
             │  ledger_paper.csv   │  │  ledger_live.csv │
             └──────────┬──────────┘  └────────┬─────────┘
                        │                      │
                        └──────────┬───────────┘
                                   │  al cierre (16:30 ET)
                     ┌─────────────▼───────────────┐
                     │  daily_classifier.py        │
                     │  clasifica cada ticker      │
                     │  → active_portfolio.json    │
                     └─────────────┬───────────────┘
                                   │
                     ┌─────────────▼───────────────┐
                     │  dynamic_adjuster.py        │
                     │  ajusta buy_window,         │
                     │  N_LEVELS, cooldown, etc.   │
                     │  → runtime_config.json      │
                     └─────────────────────────────┘

  [1x/semana domingo 08:00] recalibración full: batch + salvage → thresholds
```

## Estructura

```
schwab-dual-engine/
├── engine/
│   ├── dual_engine.py           # orquestador principal
│   ├── entry_engine.py          # 6 reglas físicas (mismo SOL)
│   ├── exit_engine.py           # never-sell-negative + trailing + time_BE
│   ├── grid_manager.py          # NAV equity sizing con N_LEVELS variable
│   ├── risk_gate.py             # VIX/hours/EOD/kill switch
│   └── state_manager.py         # persistence, ledgers separados
├── tracks/
│   ├── paper_track.py           # unfiltered, todos los 100
│   └── live_track.py            # filtrado dinámico
├── broker/
│   ├── schwab_client.py         # cliente REST (via localhost:8000/8080)
│   ├── paper_broker.py          # fills simulados (sin POST real)
│   └── mock_broker.py           # solo para DRY_RUN offline
├── configs/
│   ├── global_config.py         # capital, kill switch, market hours
│   ├── tier_capitals.py         # $15k star, $1k normal, $0 obs
│   └── runtime_config.json      # ajustes dinámicos actuales
├── classifier/
│   ├── daily_classifier.py      # corre 16:30 ET, produce active_portfolio.json
│   └── star_criteria.py         # reglas: top-6 por avg_pnl × conversion × velocity
├── adjuster/
│   ├── dynamic_adjuster.py      # ajusta parámetros runtime (buy_window etc)
│   └── rules.py                 # reglas: "si stuck>X ayer → restringir buy hasta 12"
├── monitor/
│   ├── dashboard.py             # TUI Rich, dual paper+live
│   └── metrics_publisher.py     # publica métricas a iCloud
├── deploy/
│   ├── start_dual.sh
│   ├── stop_dual.sh
│   ├── start_monitor.sh
│   └── launchagents/
│       ├── com.tarrifa.dual.recalibration.plist  # domingo 08:00
│       └── com.tarrifa.dual.classifier.plist     # todos días 16:30
├── docs/
│   ├── DESIGN.md
│   ├── DEPLOY_MAC_MINI.md
│   └── CLASSIFICATION_RULES.md
└── schemas/
    ├── active_portfolio.schema.json
    └── runtime_config.schema.json
```

## Reglas de clasificación

Ver `docs/CLASSIFICATION_RULES.md` para detalles.

Resumen:

- **STAR (top 6):** rolling 3 días — avg_pnl ≥ $2.5/sell AND sells ≥ 5 AND
  avg_hold_s < 900 (15 min) AND conversion ≥ 90 %.
- **OBSERVATION:** buys ≥ 3 en rolling 3 días AND (sells == 0 OR
  avg_pnl < $0.5/sell) — pausa capital real, sigue en paper.
- **NORMAL:** todo lo demás — $1,000 capital, operativa estándar.

## Ajustes dinámicos diarios

Ver `docs/CLASSIFICATION_RULES.md` sección "adjuster".

Ejemplos:
- Si ayer >150 posiciones abiertas concurrentes → **N_LEVELS de 3 → 2** hoy.
- Si ayer stuck_rate > 20 % en primera hora → **buy window empieza a las 12:00**.
- Si VIX > 25 sostenido ayer → activar **cooldown extra global 300 s**.

## Fuente de calibración

- Universo y thresholds vienen de la **recalibración semanal** (misma que V7).
- LaunchAgent domingo 08:00 corre `batch_calibrate.py + salvage` sobre las 200
  tickers → publica en `state/consolidated_ranking.json`.
- El clasificador diario **filtra dentro del universo activo**, no lo cambia.
