#!/bin/bash
# Recalibración semanal para schwab-dual-engine
# - Reutiliza el batch_calibrate.py + salvage_no_clean.py del repo V7 (mismo pipeline probado)
# - Publica el nuevo ranking a state/consolidated_ranking.json para que el motor DUAL
#   lo lea en hot-reload
# - Gate 24h + PID lock igual que V7 (evita ejecución duplicada 08:00/20:00)

set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
V7_DIR="$HOME/StockProcessAnalisysHighPerformance"
PY="/opt/homebrew/bin/python3.11"
STATE_DIR="$DIR/state"
LOG_DIR="$STATE_DIR/logs"
mkdir -p "$LOG_DIR"
STAMP=$(date +%Y%m%d_%H%M%S)
LOG="$LOG_DIR/recalibration_$STAMP.log"
SUCCESS_FLAG="$STATE_DIR/last_recalibration_success"
LOCK_FILE="$STATE_DIR/recalibration.lock"

echo "=====================================================" | tee -a "$LOG"
echo "  DUAL RECALIBRATION — $STAMP" | tee -a "$LOG"
echo "=====================================================" | tee -a "$LOG"

# Gate 24h
if [ -f "$SUCCESS_FLAG" ]; then
    LAST_TS=$(head -1 "$SUCCESS_FLAG")
    AGE_H=$(( ($(date +%s) - LAST_TS) / 3600 ))
    if [ "$AGE_H" -lt 24 ]; then
        echo "✅ Última recalibración hace ${AGE_H}h. Skip." | tee -a "$LOG"; exit 0
    fi
fi

# Lock PID
if [ -f "$LOCK_FILE" ] && kill -0 "$(cat "$LOCK_FILE")" 2>/dev/null; then
    echo "⚠️  Ya corre otra instancia. Abort." | tee -a "$LOG"; exit 0
fi
echo $$ > "$LOCK_FILE"; trap "rm -f $LOCK_FILE" EXIT

if [ ! -d "$V7_DIR" ]; then
    echo "❌ V7 dir no existe: $V7_DIR — abort" | tee -a "$LOG"; exit 1
fi

# 1. Backup ranking previo
if [ -f "$STATE_DIR/consolidated_ranking.json" ]; then
    ARCH="$STATE_DIR/ranking_archive"
    mkdir -p "$ARCH"
    cp "$STATE_DIR/consolidated_ranking.json" "$ARCH/ranking_$STAMP.json"
fi

# 2. Correr batch + salvage del V7 (mismo pipeline probado)
cd "$V7_DIR"
rm -f reports/batch_calibration.jsonl reports/salvage_calibration.jsonl

echo "[$(date +%H:%M:%S)] batch_calibrate (~19h)..." | tee -a "$LOG"
$PY -u optimizer/batch_calibrate.py --workers 10 2>&1 | tee -a "$LOG"

echo "[$(date +%H:%M:%S)] salvage_no_clean (~4h)..." | tee -a "$LOG"
$PY -u optimizer/salvage_no_clean.py --workers 10 2>&1 | tee -a "$LOG"

# 3. Regenerar ranking consolidado
$PY -c "
import json
from pathlib import Path
V7 = Path('$V7_DIR')
batch = [json.loads(l) for l in (V7/'reports/batch_calibration.jsonl').read_text().splitlines()]
salvage = [json.loads(l) for l in (V7/'reports/salvage_calibration.jsonl').read_text().splitlines()]
ok = sorted(
    [r for r in batch if r['status']=='OK'] + [r for r in salvage if r['status']=='OK'],
    key=lambda r: -r['realized_roi_pct'])
ranking = [{'rank': i+1, 'ticker': r['ticker'],
            'roi': r['realized_roi_pct'], 'trades': r['trades'],
            'quantile': r['quantile'], 'regime': r['regime_max_drop_pct'],
            'hold': r['max_hold_s'], 'grid': r.get('grid','default'),
            'overext_pct': r.get('overext_min_drop_pct', 0)}
           for i, r in enumerate(ok)]
out = {'generated': '$STAMP',
       'ranking': ranking,
       'irrecuperables': [r['ticker'] for r in salvage if r['status']=='STILL_NO_CLEAN'],
       'skip_insufficient_data': [r['ticker'] for r in batch if r['status']=='SKIP']}
(Path('$STATE_DIR/consolidated_ranking.json')).write_text(json.dumps(out, indent=2, default=str))
print(f'Ranking regenerado: {len(ok)} OK, {len(out[\"irrecuperables\"])} irrec, {len(out[\"skip_insufficient_data\"])} skip')
" 2>&1 | tee -a "$LOG"

# 4. Success + signal hot-reload
date +%s > "$SUCCESS_FLAG"
echo "# $STAMP" >> "$SUCCESS_FLAG"
touch "$STATE_DIR/PORTFOLIO_RELOADED"

echo "[$(date +%H:%M:%S)] Recalibración completa" | tee -a "$LOG"
echo "El motor DUAL recargará el nuevo universo en el próximo classifier run (16:30 ET)"
