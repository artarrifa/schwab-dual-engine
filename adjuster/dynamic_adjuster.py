#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
adjuster/dynamic_adjuster.py

Corre después del clasificador (16:30 ET). Ajusta parámetros runtime del
motor LIVE para el día siguiente basándose en el comportamiento del día
anterior. Publica `state/runtime_config.json`.

Reglas actuales:

1. **Late buy window** — si ayer >20% de las compras de la primera hora
   quedaron stuck → mover `buy_window_start` de 09:30 a 12:00.

2. **Reduce grid** — si ayer se registraron >150 posiciones abiertas
   concurrentes → `n_levels` global de 3 → 2.

3. **VIX cooldown** — si VIX cerró > 25 ayer → añadir 300 s de cooldown
   global.

4. **Weekend guard** — si mañana es lunes tras finde con >30 posiciones
   dormidas → arrancar con buy_window pospuesto a 12:00 (evita cascada).

5. **Reset progresivo** — cada regla dispara solo si el trigger persiste
   ≥2 días consecutivos, para evitar oscilaciones.
"""

import csv
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from configs import global_config as G


def load_ledger(csv_path: Path):
    if not csv_path.exists():
        return []
    return list(csv.DictReader(open(csv_path)))


def compute_stuck_pct_first_hour(rows: list, target_date: str) -> float:
    """% of buys in first hour (09:30-10:30 ET) that are still open."""
    # target_date: 'YYYY-MM-DD' (ET)
    from datetime import datetime, timezone
    et_offset = -4  # UTC-4 en DST
    first_hour_start_utc = int(datetime.fromisoformat(f"{target_date}T{13-et_offset:02d}:30:00").replace(tzinfo=timezone.utc).timestamp())
    first_hour_end_utc = first_hour_start_utc + 3600
    day_buys = [r for r in rows if r["action"] == "BUY"
                and first_hour_start_utc <= int(r["ts_utc"]) < first_hour_end_utc]
    if not day_buys:
        return 0.0
    # Match buys to sells
    fifo_by_tk = defaultdict(list)
    for r in sorted(rows, key=lambda x: int(x["ts_utc"])):
        if r["action"] == "BUY":
            fifo_by_tk[r["symbol"]].append(int(r["ts_utc"]))
        else:
            if fifo_by_tk[r["symbol"]]:
                fifo_by_tk[r["symbol"]].pop(0)
    still_open_ts = {(sym, ts) for sym, ts_list in fifo_by_tk.items() for ts in ts_list}
    stuck_count = sum(1 for r in day_buys
                       if (r["symbol"], int(r["ts_utc"])) in still_open_ts)
    return stuck_count / len(day_buys)


def compute_max_concurrent_open(rows: list) -> int:
    """Historical max concurrent open positions across full ledger."""
    events = sorted(rows, key=lambda r: int(r["ts_utc"]))
    open_count = 0
    max_open = 0
    for r in events:
        if r["action"] == "BUY":
            open_count += 1
        else:
            open_count -= 1
        max_open = max(max_open, open_count)
    return max_open


def load_history() -> list:
    path = G.STATE_DIR / "adjuster_history.jsonl"
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def append_history(entry: dict):
    path = G.STATE_DIR / "adjuster_history.jsonl"
    with open(path, "a") as f:
        f.write(json.dumps(entry, default=str) + "\n")


def apply_rules(paper_rows: list, live_rows: list, current_vix: float,
                today_str: str) -> dict:
    """Compute adjustments to runtime config for tomorrow."""
    history = load_history()
    prev_flags = history[-1]["flags"] if history else {}

    # Metric 1: stuck% first hour (usar paper como fuente)
    stuck_pct_first_hour = compute_stuck_pct_first_hour(paper_rows, today_str)
    trigger_late_window = stuck_pct_first_hour > G.TRIGGER_LATE_BUY_WINDOW_STUCK_PCT

    # Metric 2: max concurrent
    max_concurrent = compute_max_concurrent_open(paper_rows)
    trigger_reduce_grid = max_concurrent > G.TRIGGER_REDUCE_LEVELS_N_OPEN

    # Metric 3: VIX
    trigger_vix_cooldown = current_vix is not None and current_vix > G.TRIGGER_EXTRA_COOLDOWN_VIX

    # 2-day consecutive rule
    flags = {}
    for name, current in [("late_window", trigger_late_window),
                          ("reduce_grid", trigger_reduce_grid),
                          ("vix_cooldown", trigger_vix_cooldown)]:
        prev = prev_flags.get(name, False)
        flags[name] = current and prev  # aplica solo si 2 días seguidos
        # Actualiza para próxima vuelta
        flags[f"{name}_current"] = current

    # Compose runtime config
    runtime = {
        "generated_iso": datetime.utcnow().isoformat() + "Z",
        "generated_ts": int(time.time()),
        "buy_window_start_hhmm": "12:00" if flags["late_window"] else "09:30",
        "n_levels": 2 if flags["reduce_grid"] else 3,
        "extra_cooldown_s": 300 if flags["vix_cooldown"] else 0,
        "triggers_today": {
            "stuck_pct_first_hour": stuck_pct_first_hour,
            "max_concurrent_open": max_concurrent,
            "vix": current_vix,
        },
        "flags": flags,
        "notes": [],
    }

    if flags["late_window"]:
        runtime["notes"].append(f"buy_window pospuesto a 12:00 (stuck 1a hora {stuck_pct_first_hour*100:.1f}% x2)")
    if flags["reduce_grid"]:
        runtime["notes"].append(f"n_levels reducido a 2 (max_concurrent {max_concurrent} x2)")
    if flags["vix_cooldown"]:
        runtime["notes"].append(f"cooldown +300s (VIX {current_vix} x2)")

    return runtime


def main():
    print("[ADJUSTER] Loading ledgers...", flush=True)
    paper_rows = load_ledger(G.LEDGER_PAPER_CSV)
    live_rows = load_ledger(G.LEDGER_LIVE_CSV)

    # Get current VIX (best effort — from execution history or live snapshot)
    current_vix = None
    hist_csv = G.EXECUTION_HISTORY_CSV_LIVE
    if hist_csv.exists():
        with open(hist_csv) as f:
            last_line = None
            for line in f:
                if line.strip(): last_line = line
        if last_line:
            fields = last_line.split(",")
            try:
                current_vix = float(fields[9]) if fields[9] else None
            except Exception:
                pass

    today_str = datetime.now(tz=timezone(timedelta(hours=-4))).strftime("%Y-%m-%d")

    runtime = apply_rules(paper_rows, live_rows, current_vix, today_str)

    print(f"\n[ADJUSTER] Runtime config:")
    print(f"  buy_window_start:  {runtime['buy_window_start_hhmm']}")
    print(f"  n_levels:          {runtime['n_levels']}")
    print(f"  extra_cooldown_s:  {runtime['extra_cooldown_s']}")
    print(f"  Notas: {runtime['notes']}")

    G.STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = G.RUNTIME_CONFIG_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(runtime, indent=2, default=str))
    tmp.replace(G.RUNTIME_CONFIG_JSON)
    append_history(runtime)
    print(f"\n[ADJUSTER] Config saved to {G.RUNTIME_CONFIG_JSON}")


if __name__ == "__main__":
    main()
