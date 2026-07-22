#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
classifier/daily_classifier.py

Corre diariamente a las 16:30 ET (después del EOD). Lee los ledgers PAPER y
LIVE de los últimos N días (rolling window), clasifica cada ticker en
STAR / NORMAL / OBSERVATION, y publica `active_portfolio.json`.

STARS: hasta 12 tickers × $15,000 (5× boost). Cumplir TODOS:
  - avg_pnl per sell >= $2.5 (3-day rolling)
  - sells >= 5 (evidencia estadística)
  - avg_hold_s < 900 (<15 min — velocity rápida)
  - conversion (sells/buys) >= 90%
  - NO tiene stuck actual >24h

OBSERVATION (prioridad anti-stuck):
  - buys >= 3 en rolling AND (sells == 0 OR conversion < 50%)
  - O ticker en `never_close_blacklist` (nunca vendió 3+ días seguidos: WMT, O, PATH)
  - O tiene actualmente >=2 posiciones stuck >24h

NORMAL:
  - todo lo demás, capital $1,000
  - solo si sobra budget después de stars

Publica:
  state/active_portfolio.json  {stars: [...], normals: [...], observations: [...]}
  state/classifier_history.jsonl (append-only, 1 línea por día)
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
    with open(csv_path) as f:
        return list(csv.DictReader(f))


def rolling_stats(rows: list, days_back: int) -> dict:
    """Aggregate per-ticker stats over the last N calendar days from now."""
    cutoff_utc = datetime.now(tz=timezone.utc) - timedelta(days=days_back)
    cutoff_ts = int(cutoff_utc.timestamp())

    by_tk = defaultdict(lambda: {
        "buys": 0, "sells": 0, "pnl": 0.0,
        "buy_ts_list": [], "sell_ts_list": [], "holds": [],
    })

    # Match buys to sells FIFO for hold_s
    fifo = defaultdict(list)
    for r in sorted(rows, key=lambda x: int(x["ts_utc"])):
        ts = int(r["ts_utc"])
        if ts < cutoff_ts:
            continue
        tk = r["symbol"]
        if r["action"] == "BUY":
            by_tk[tk]["buys"] += 1
            by_tk[tk]["buy_ts_list"].append(ts)
            fifo[tk].append(ts)
        else:  # SELL
            by_tk[tk]["sells"] += 1
            by_tk[tk]["pnl"] += float(r["pnl"])
            by_tk[tk]["sell_ts_list"].append(ts)
            if fifo[tk]:
                buy_ts = fifo[tk].pop(0)
                by_tk[tk]["holds"].append(ts - buy_ts)

    # Derived fields
    for tk, d in by_tk.items():
        d["avg_pnl_per_sell"] = d["pnl"] / d["sells"] if d["sells"] else 0
        d["conversion"] = d["sells"] / d["buys"] if d["buys"] else 0
        d["avg_hold_s"] = sum(d["holds"]) / len(d["holds"]) if d["holds"] else -1
        # Sells per active day
        active_days = len(set(datetime.utcfromtimestamp(t).date() for t in d["buy_ts_list"] + d["sell_ts_list"]))
        d["sells_per_day"] = d["sells"] / active_days if active_days else 0
    return dict(by_tk)


def current_stuck_positions(state_json: Path, threshold_h: float = 24.0) -> dict:
    """Returns {ticker: [(entry_ts, entry_price, age_h), ...]} for positions
    older than threshold_h hours."""
    if not state_json.exists():
        return {}
    st = json.loads(state_json.read_text())
    now_ts = time.time()
    out = defaultdict(list)
    for tk, g in st.get("grids", {}).items():
        for p in g.get("open_positions", []):
            age_h = (now_ts - p["entry_ts"]) / 3600
            if age_h >= threshold_h:
                out[tk].append((p["entry_ts"], p["entry_price"], age_h))
    return dict(out)


def never_close_blacklist(rows: list, min_days: int = 3) -> set:
    """Tickers with buys >= 3 in the last min_days days AND ZERO sells."""
    stats = rolling_stats(rows, min_days)
    return {tk for tk, d in stats.items()
            if d["buys"] >= 3 and d["sells"] == 0}


def classify(rolling_paper: dict, rolling_live: dict, stuck_live: dict,
             blacklist: set, cfg=G) -> dict:
    """Returns the tiered classification dict."""
    # Use PAPER stats as ground truth (unfiltered universe)
    # Fall back to LIVE if PAPER unavailable
    universe = set(rolling_paper.keys()) | set(rolling_live.keys())

    stars = []
    observation = set()
    normal_pool = set()

    for tk in universe:
        p = rolling_paper.get(tk, {"buys": 0, "sells": 0, "pnl": 0.0,
                                    "avg_pnl_per_sell": 0, "conversion": 0,
                                    "avg_hold_s": -1, "sells_per_day": 0})
        l = rolling_live.get(tk, {"buys": 0, "sells": 0})

        # PRIORIDAD 1: OBSERVATION (anti-stuck)
        # Blacklist duro
        if tk in blacklist:
            observation.add(tk)
            continue
        # 2+ stuck actuales >24h
        if tk in stuck_live and len(stuck_live[tk]) >= 2:
            observation.add(tk)
            continue
        # Conversion <50% con >=3 buys
        if p["buys"] >= 3 and p["conversion"] < 0.50:
            observation.add(tk)
            continue
        # No sells con buys en la ventana
        if p["buys"] >= cfg.OBS_MIN_BUYS and p["sells"] == 0:
            observation.add(tk)
            continue

        # PRIORIDAD 2: STAR (criterios estrictos)
        is_star = (
            p["avg_pnl_per_sell"] >= cfg.STAR_MIN_AVG_PNL
            and p["sells"] >= cfg.STAR_MIN_SELLS
            and 0 < p["avg_hold_s"] < cfg.STAR_MAX_HOLD_S
            and p["conversion"] >= cfg.STAR_MIN_CONVERSION
            and tk not in stuck_live  # no puede tener nada stuck ahora
        )
        if is_star:
            # score = avg_pnl × sells_per_day × velocity_factor
            velocity_factor = max(0.1, 900 / max(p["avg_hold_s"], 60))
            score = p["avg_pnl_per_sell"] * p["sells_per_day"] * velocity_factor
            stars.append((tk, score, p))
            continue

        # Todo lo demás: candidato a NORMAL
        normal_pool.add(tk)

    # Todos los que cumplen criterio son stars — no hay cap por count.
    # El cap real es el presupuesto: se asigna $15k a top-N por score hasta
    # agotar budget. Los que califican pero no caben en budget quedan
    # marcados como "star_candidate" pero reciben tratamiento de normal.
    stars.sort(key=lambda x: -x[1])
    all_star_tickers = [s[0] for s in stars]

    # ¿Cuántos caben con $15k cada uno?
    max_stars_budget = int(cfg.TOTAL_BUDGET / cfg.STAR_CAPITAL)
    top_stars_funded = all_star_tickers[:max_stars_budget]
    star_candidates_no_budget = all_star_tickers[max_stars_budget:]

    # Los star_candidates sin budget se mezclan con normales (aún operan)
    normal_pool |= set(star_candidates_no_budget)

    return {
        "stars": top_stars_funded,                      # reciben boost 5×
        "star_candidates_no_budget": star_candidates_no_budget,  # califican pero cap presupuestal
        "normals": sorted(normal_pool),
        "observations": sorted(observation),
        "star_scores": {tk: score for tk, score, _ in stars},
        "total_star_qualifiers": len(all_star_tickers),
    }


def emit_active_portfolio(classification: dict, out_path: Path,
                          stars_capital: float, normal_capital: float):
    """Materialize active_portfolio.json for the engine to load next session."""
    tickers = []
    star_budget = len(classification["stars"]) * stars_capital
    remaining = G.TOTAL_BUDGET - star_budget

    for tk in classification["stars"]:
        tickers.append({
            "ticker": tk, "tier": "STAR",
            "capital_live": stars_capital,
            "capital_paper": stars_capital,   # paper mismo
            "score": classification["star_scores"].get(tk, 0),
        })

    # Normals reciben del capital que sobre
    if classification["normals"]:
        per_normal = min(normal_capital, remaining / len(classification["normals"])) if remaining > 0 else 0
    else:
        per_normal = 0

    for tk in classification["normals"]:
        tickers.append({
            "ticker": tk, "tier": "NORMAL",
            "capital_live": per_normal,
            "capital_paper": normal_capital,   # paper always $1k
        })

    for tk in classification["observations"]:
        tickers.append({
            "ticker": tk, "tier": "OBSERVATION",
            "capital_live": 0.0,
            "capital_paper": normal_capital,   # paper si opera
        })

    payload = {
        "generated_iso": datetime.utcnow().isoformat() + "Z",
        "generated_ts": int(time.time()),
        "total_budget": G.TOTAL_BUDGET,
        "stars_count": len(classification["stars"]),
        "normals_count": len(classification["normals"]),
        "observations_count": len(classification["observations"]),
        "stars_budget_used": star_budget,
        "normal_capital_per_ticker": per_normal,
        "tickers": tickers,
    }
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str))
    tmp.replace(out_path)
    return payload


def main():
    print("[CLASSIFIER] Loading ledgers...", flush=True)
    paper_rows = load_ledger(G.LEDGER_PAPER_CSV)
    live_rows = load_ledger(G.LEDGER_LIVE_CSV)
    print(f"  paper: {len(paper_rows)} rows, live: {len(live_rows)} rows")

    days = G.CLASSIFIER_ROLLING_DAYS
    print(f"[CLASSIFIER] Rolling window: {days} days")
    rolling_paper = rolling_stats(paper_rows, days)
    rolling_live = rolling_stats(live_rows, days)

    stuck_live = current_stuck_positions(G.TRADING_STATE_LIVE)
    print(f"[CLASSIFIER] Stuck positions >24h in LIVE: "
          f"{sum(len(v) for v in stuck_live.values())} across {len(stuck_live)} tickers")

    # Blacklist de nunca-vendedores (usa paper como fuente confiable)
    blacklist = never_close_blacklist(paper_rows, min_days=3)
    print(f"[CLASSIFIER] Blacklist 'never closes': {sorted(blacklist)}")

    result = classify(rolling_paper, rolling_live, stuck_live, blacklist)
    print(f"\n[CLASSIFIER] Result:")
    print(f"  STARS       ({len(result['stars'])}): {result['stars']}")
    print(f"  NORMAL      ({len(result['normals'])}): {len(result['normals'])} tickers")
    print(f"  OBSERVATION ({len(result['observations'])}): {sorted(result['observations'])}")

    G.STATE_DIR.mkdir(parents=True, exist_ok=True)
    payload = emit_active_portfolio(result, G.ACTIVE_PORTFOLIO_JSON,
                                     stars_capital=G.STAR_CAPITAL,
                                     normal_capital=G.NORMAL_CAPITAL)
    print(f"\n[CLASSIFIER] Portfolio published to {G.ACTIVE_PORTFOLIO_JSON}")
    print(f"  stars_budget: ${payload['stars_budget_used']:,.0f} of ${G.TOTAL_BUDGET:,.0f}")
    print(f"  normal_capital_per_ticker: ${payload['normal_capital_per_ticker']:,.2f}")

    # Append to history
    hist_path = G.STATE_DIR / "classifier_history.jsonl"
    with open(hist_path, "a") as f:
        f.write(json.dumps({
            "ts": time.time(),
            "iso": datetime.utcnow().isoformat() + "Z",
            "stars": result["stars"],
            "normals_count": len(result["normals"]),
            "observations": result["observations"],
            "blacklist": sorted(blacklist),
            "stuck_tickers_at_classify": list(stuck_live.keys()),
        }, default=str) + "\n")


if __name__ == "__main__":
    main()
