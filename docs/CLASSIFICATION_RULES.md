# Reglas de clasificación diaria

## STAR — receive 5× boost ($15,000 c/u)

Todos los criterios deben cumplirse (rolling window últimos 3 días desde
el PAPER track, que es el laboratorio sin filtros):

- `avg_pnl_per_sell >= $2.5` — genera valor real por transacción
- `sells >= 5` — evidencia estadística mínima
- `avg_hold_s < 900` (<15 min) — velocidad crítica para rotar capital
- `conversion (sells/buys) >= 0.90` — cierra casi todo lo que abre
- **Sin posiciones stuck actuales** (>24h abiertas)

Score = `avg_pnl_per_sell × sells_per_day × velocity_factor`
donde `velocity_factor = max(0.1, 900 / avg_hold_s)`.

**Sin cap por cantidad** — pueden ser 1 o 50 según cuántos califiquen.
El presupuesto es el cap real: hasta $180k/$15k = **12 tickers máximo con
boost 5× real**. Los que califican pero no caben en presupuesto reciben
tratamiento de Normal.

## OBSERVATION — capital $0 (paper only)

Priority anti-stuck rules — si cualquiera se cumple → OBSERVATION:

1. **Blacklist "nunca-cierra"** — `buys >= 3` en 3 días AND `sells == 0` en
   el mismo período. Ejemplos: WMT, O, PATH.
2. **Conversion baja crónica** — `buys >= 3` AND `conversion < 50%` en
   ventana rolling. El bot compra pero cierra menos de la mitad.
3. **Stuck acumulado** — el ticker tiene ≥2 posiciones actualmente abiertas
   con edad >24h. Pausa hasta que se resuelvan.

**Sale de OBSERVATION** cuando:
- Se recalibra el domingo (batch + salvage) y sale con mejor config.
- Manualmente vía flag en `state/manual_override.json`.

## NORMAL

Todo lo demás. Capital $1,000 (mismo tier C anterior).
Recibe capital solo si sobra después de allocar stars.

## Cola de recalibración semanal

Tickers que permanecen en OBSERVATION ≥3 días consecutivos entran en la
cola. El domingo 08:00, el LaunchAgent `recalibrate_weekly` corre batch
+ salvage con umbrales extremos (quantile 0.95+, overext 2%, hold 60min)
específicamente para esos tickers.

# Ajustes runtime diarios (adjuster)

Corre después del clasificador (16:35 ET). Publica `runtime_config.json`
para el motor LIVE del día siguiente.

## Regla 1: Late buy window

Si el % de compras de la primera hora (09:30–10:30) que **quedaron stuck**
supera 20 % → `buy_window_start` = 12:00 para mañana.

Requiere 2 días consecutivos con la señal para evitar oscilaciones.

## Regla 2: Reduce grid

Si el máximo de posiciones concurrentes globales del día > 150
→ `n_levels` de 3 a 2 para mañana (max 2 posiciones por ticker).

## Regla 3: VIX cooldown

Si VIX > 25 al cierre → añadir 300 s de cooldown global entre compras
del mismo ticker.

## Aplicación

Los cambios se leen en hot-reload — el motor DUAL detecta el mtime de
`runtime_config.json` cada 30 s y aplica sin restart.
