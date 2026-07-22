# Deployment schwab-dual-engine en Mac Mini 3

## Prerrequisitos

- schwabV7 debe seguir corriendo (para no interrumpir la operativa actual).
- Este proyecto es paralelo — nuevo tmux, nuevos ledgers, nuevo repositorio.
- Los API servers de Schwab (`api_server_quotes` :8000, `api_server_orders` :8080)
  siguen siendo los mismos — ambos motores comparten quotes/VIX/cash.

## Instalación desde GitHub

```bash
cd ~
git clone https://github.com/artarrifa/schwab-dual-engine.git
cd schwab-dual-engine

# Dependencias (mismo Python 3.11 que V7)
/opt/homebrew/bin/python3.11 -m pip install --user numpy pandas scipy aiohttp rich

# Directorio de estado
mkdir -p state/logs
```

## Fase 1 — validación local (30 min DRY_RUN)

Requiere:
- `state/consolidated_ranking.json` — universo de tickers (copiar del proyecto
  V7: `~/StockProcessAnalisysHighPerformance/reports/final_consolidated_ranking.json`).

```bash
cp ~/StockProcessAnalisysHighPerformance/reports/final_consolidated_ranking.json \
   ~/schwab-dual-engine/state/consolidated_ranking.json

# Ejecución inicial del clasificador (con ledgers PAPER/LIVE vacíos → todos NORMAL)
/opt/homebrew/bin/python3.11 -u classifier/daily_classifier.py

# Ejecución del adjuster
/opt/homebrew/bin/python3.11 -u adjuster/dynamic_adjuster.py

# Verificar salidas
cat state/active_portfolio.json | python3 -m json.tool | head -20
cat state/runtime_config.json | python3 -m json.tool
```

## Fase 2 — arranque en tmux (PAPER_LIVE)

Con `DRY_RUN=True` + `PAPER_LIVE=True` + `REAL_TRACK_ENABLED=False`:

```bash
./deploy/start_dual.sh
tmux attach -t dual                    # ver logs del motor

./deploy/start_monitor.sh
tmux attach -t dual_monitor            # ver dashboard visual
```

Requiere terminal ancha (~185×48) para el dashboard.

## Fase 3 — LaunchAgents (recalibración + clasificador diario)

```bash
mkdir -p ~/Library/LaunchAgents

# Clasificador diario 16:30 ET
cp deploy/launchagents/com.tarrifa.dual.classifier.plist \
   ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.tarrifa.dual.classifier.plist

# Recalibración semanal domingo 08:00 + 20:00 fallback
cp deploy/launchagents/com.tarrifa.dual.recalibration.plist \
   ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.tarrifa.dual.recalibration.plist

# Verificar
launchctl list | grep dual
```

## Fase 4 — flip a REAL (después de validación)

Solo tras 3-5 días de PAPER_LIVE sin bugs:

1. `touch state/REAL_MODE_CONFIRMED`
2. Editar `configs/global_config.py`: `DRY_RUN=False`, `REAL_TRACK_ENABLED=True`
3. Verificar tokens Schwab (compartidos con V7)
4. Reiniciar: `./deploy/stop_dual.sh && ./deploy/start_dual.sh`

## Interacción con V7

- **NO detener V7** — corre en paralelo. Los API servers de Schwab son compartidos.
- Este motor usa tmux `dual` y `dual_monitor` (no `schwabV7`).
- Ledgers/state distintos → cero interferencia.

⚠️ **CUIDADO al pasar a REAL:** ambos motores estarían compitiendo por el
mismo capital de Schwab. En Fase 4, hay que decidir uno u otro. Recomendación:
- Corre `schwab-dual-engine` en modo real
- Deja `schwabV7` en modo PAPER_LIVE (deshabilita REAL_MODE_CONFIRMED)

## Monitoreo remoto vía iCloud

El motor DUAL escribe cada 60 s:
- `~/Library/Mobile Documents/com~apple~CloudDocs/desarrolloSoftware/schwab_dual_historico/execution_history_LIVE.csv`
- `~/Library/Mobile Documents/com~apple~CloudDocs/desarrolloSoftware/schwab_dual_historico/execution_history_PAPER.csv`

Sincronizan a iCloud → accesibles desde el iMac sin SSH.

## Cronograma de trabajo diario

| hora ET | proceso | qué hace |
|---|---|---|
| 09:30 | motor arranca | según `buy_window_start` en runtime_config |
| 15:30 | ventana cierra | no más buys |
| 15:45–16:00 | EOD close | vende todo lo ≥ break-even |
| 16:30 | LaunchAgent classifier | analiza día, produce active_portfolio + runtime_config |
| 16:35 | LaunchAgent adjuster | (encadenado con classifier) |
| 09:30 día+1 | motor levanta config nuevo | vía hot-reload en dual_engine |

## Cronograma semanal

| día/hora | proceso | qué |
|---|---|---|
| Dom 08:00 | recalibrate_weekly (primario) | batch + salvage universo completo |
| Dom 20:00 | recalibrate_weekly (fallback) | solo si 08:00 falló |
| Lun 09:30 | motor con universo actualizado | consolidated_ranking.json regenerado |
