#!/bin/bash
tmux kill-session -t dual 2>/dev/null && echo "✅ Dual detenido" || echo "no estaba corriendo"
