#!/usr/bin/env python3
"""schwab-dual-engine global config."""
from datetime import time as dt_time
from pathlib import Path

# ==================== Mode ====================
DRY_RUN = True            # replay offline
PAPER_LIVE = True         # real quotes+VIX+cash, simulated fills for PAPER
REAL_TRACK_ENABLED = False # LIVE track sends real orders (only after validation)

# ==================== Universe ====================
# viene de state/consolidated_ranking.json — recalibrado semanalmente
UNIVERSE_JSON = Path(__file__).resolve().parent.parent / "state" / "consolidated_ranking.json"

# ==================== Capital tiers (5x boost)  ====================
# Filosofía: MAX prioridad a stars, capital rota rápido (T+1), compound diario.
# Si stars agotan el budget, normal no opera ese día — está OK.
# Cada día el settled cash crece → soporta más operativa.
# STARS son DINÁMICOS — pueden ser 1 o 50 según cuántos califiquen ese día.
# El cap real NO es un count, es el presupuesto total.
# Todos los tickers que cumplan criterios son "estrella"; el presupuesto se
# asigna en orden de score hasta agotarse. Las "estrellas sin capital" caen
# a normal (aún son marcadas como star_candidate para tracking).
STAR_MAX_COUNT = 9999        # sin cap por count (limitado por budget)
STAR_CAPITAL = 15000.0       # 5× de $3k tier A
NORMAL_CAPITAL = 1000.0      # llena el hueco cuando quede budget
OBSERVATION_CAPITAL = 0.0    # paper only, sin real, esperando recalibración semanal
TOTAL_BUDGET = 180000.0
STARS_PRIORITY = True        # buys de stars ANTES que normales (por si compiten por cash)
# Con boost 5× a $15k/star:
#   1 star → $15k, restan $165k para normales
#   6 stars → $90k, restan $90k
#   12 stars → $180k (100% budget en stars, cero para normales)
#   >12 stars → todos son marcados star pero solo top-12 reciben capital real
#              (el resto opera como normal si sobra o queda idle)

# ==================== Anti-stuck rules (críticas — user directive) ====================
# Blacklist duro: tickers con conversion <10% en 3+ días → NUNCA compra real
ANTI_STUCK_MIN_CONVERSION_3D = 0.10
# Time_BE más agresivo para stars (cerrar rápido, rotar cash)
STAR_MIN_TIME_EXIT_PROFIT = 0.001    # +0.1% (vs 0.3% default)
STAR_MAX_HOLD_S_LIVE = 3600           # 1h (vs 3h default)
# Para tickers que quedan stuck se aplica al día siguiente:
#   - se mueven a OBSERVATION (paper only)
#   - se marcan para recalibración semanal urgente

# ==================== Kill switch ====================
DAILY_LOSS_HALT_PCT = 0.03

# ==================== Market hours (ET) ====================
MARKET_OPEN = dt_time(9, 30)
MARKET_CLOSE = dt_time(16, 0)
BUY_WINDOW_END = dt_time(15, 30)
EOD_FORCED_CLOSE = dt_time(15, 45)

# Puede ser override en runtime_config.json (por adjuster diario)
BUY_WINDOW_START_DEFAULT = MARKET_OPEN

EARLY_CLOSE_DATES = {
    (2026, 11, 27), (2026, 12, 24), (2026, 7, 3),
}

# ==================== Risk gates ====================
MAX_VIX = 25.0
VIX_MAX_AGE_S = 300
STOP_COOLDOWN_S = 1800

# ==================== Poll cadence ====================
QUOTE_POLL_HZ = 1
VIX_POLL_S = 30
STATE_SAVE_S = 10
SETTLED_CASH_POLL_S = 30
SETTLED_CASH_USABLE_PCT = 0.90
EXECUTION_HISTORY_INTERVAL_S = 60

# ==================== Grid params (defaults, adjuster puede modificar) ====================
COOLDOWN_S = 60
N_LEVELS_DEFAULT = 3
ALLOCATION_NAV = 0.80
TARGET_PROFIT = 0.008
TRAIL_ARM_PCT = 0.005
TRAIL_GIVEBACK_PCT = 0.003
MAX_HOLD_S = 10800
MIN_TIME_EXIT_PROFIT = 0.003

# ==================== Classifier params (rolling window) ====================
CLASSIFIER_ROLLING_DAYS = 3
STAR_MIN_AVG_PNL = 2.5
STAR_MIN_SELLS = 5
STAR_MAX_HOLD_S = 900        # <15 min
STAR_MIN_CONVERSION = 0.90   # sells/buys ratio
OBS_NO_SELLS_DAYS = 3        # 3 días consecutivos sin ventas
OBS_MIN_BUYS = 3
OBS_MAX_AVG_PNL = 0.5

# ==================== Adjuster daily rules ====================
ADJUSTER_TRIGGER_TIME = dt_time(16, 30)   # 4:30 PM ET (después EOD)
ADJUSTER_TIMEZONE = "America/New_York"

# Umbrales para gatillar ajustes runtime
TRIGGER_LATE_BUY_WINDOW_STUCK_PCT = 0.20   # si stuck primer hora >20% → ventana empieza 12:00
TRIGGER_REDUCE_LEVELS_N_OPEN = 150          # si abiertas >150 concurrentes → N_LEVELS 3→2
TRIGGER_EXTRA_COOLDOWN_VIX = 25             # si VIX >25 → cooldown +300s

# ==================== Broker services ====================
QUOTES_API_URL = "http://localhost:8000"
ORDERS_API_URL = "http://localhost:8080"

# ==================== iCloud sync (para monitor remoto) ====================
ICLOUD_EXECUTION_DIR = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/desarrolloSoftware/schwab_dual_historico"
EXECUTION_HISTORY_CSV_LIVE = ICLOUD_EXECUTION_DIR / "execution_history_LIVE.csv"
EXECUTION_HISTORY_CSV_PAPER = ICLOUD_EXECUTION_DIR / "execution_history_PAPER.csv"

# ==================== Paths ====================
ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
LOG_DIR = STATE_DIR / "logs"
LEDGER_LIVE_CSV = STATE_DIR / "ledger_live.csv"
LEDGER_PAPER_CSV = STATE_DIR / "ledger_paper.csv"
TRADING_STATE_LIVE = STATE_DIR / "trading_state_live.json"
TRADING_STATE_PAPER = STATE_DIR / "trading_state_paper.json"
LIVE_SNAPSHOT_LIVE = STATE_DIR / "live_snapshot_LIVE.json"
LIVE_SNAPSHOT_PAPER = STATE_DIR / "live_snapshot_PAPER.json"
ACTIVE_PORTFOLIO_JSON = STATE_DIR / "active_portfolio.json"     # tiers stars/normal/obs
RUNTIME_CONFIG_JSON = STATE_DIR / "runtime_config.json"          # ajustes daily
KILL_SWITCH_FILE = STATE_DIR / "KILL_SWITCH"
REAL_MODE_CONFIRMED = STATE_DIR / "REAL_MODE_CONFIRMED"
