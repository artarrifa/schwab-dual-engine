#!/bin/bash
# Semanal — corre batch + salvage sobre universo completo, publica consolidated_ranking.json
DIR="$(cd "$(dirname "$0")/.." && pwd)"
STAMP=$(date +%Y%m%d_%H%M%S)
LOG="$DIR/state/logs/recalibration_$STAMP.log"
mkdir -p "$DIR/state/logs"

# TODO: portar batch_calibrate.py + salvage_no_clean.py del repo StockProcessAnalisysHighPerformance
# Este script llama al calibrador y actualiza consolidated_ranking.json
echo "[$(date)] recalibración semanal iniciada" | tee -a "$LOG"
echo "TODO: portar batch + salvage" | tee -a "$LOG"
