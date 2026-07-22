#!/bin/bash
DIR="$(cd "$(dirname "$0")/.." && pwd)"
tmux kill-session -t dual_monitor 2>/dev/null || true
tmux new-session -d -s dual_monitor -c "$DIR" \
    "/opt/homebrew/bin/python3.11 -u monitor/dashboard.py"
echo "✅ Monitor iniciado. tmux attach -t dual_monitor"
