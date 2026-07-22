#!/bin/bash
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$DIR/state/logs"
tmux kill-session -t dual 2>/dev/null || true
tmux new-session -d -s dual -c "$DIR" \
    "/opt/homebrew/bin/python3.11 -u -m engine.dual_engine 2>&1 | tee -a state/logs/dual.log"
echo "✅ Dual engine iniciado (tmux session: dual)"
