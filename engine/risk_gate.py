#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
schwabV7/engine/risk_gate.py
Risk gates: kill switch, market hours, VIX staleness, EOD check.

check_all() returns (allow_entry: bool, is_eod: bool, reason: str).
- allow_entry=False disables NEW buys.
- is_eod=True triggers EOD_BE exit check on all positions.

State file KILL_SWITCH activates permanent halt (requires manual delete).
"""

import time
from datetime import datetime, date
from zoneinfo import ZoneInfo
from pathlib import Path

from configs import global_config as G


ET = ZoneInfo("America/New_York")


def kill_switch_active() -> bool:
    return G.KILL_SWITCH_FILE.exists()


def trigger_kill_switch(reason: str):
    G.KILL_SWITCH_FILE.parent.mkdir(parents=True, exist_ok=True)
    G.KILL_SWITCH_FILE.write_text(
        f"triggered_ts={int(time.time())}\nreason={reason}\n"
    )


def clear_kill_switch():
    if G.KILL_SWITCH_FILE.exists():
        G.KILL_SWITCH_FILE.unlink()


def is_market_open_now() -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:            # Sat/Sun
        return False
    t = now_et.time()
    return G.MARKET_OPEN <= t <= G.MARKET_CLOSE


def is_buy_window_open() -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    t = now_et.time()
    return G.MARKET_OPEN <= t <= G.BUY_WINDOW_END


def is_eod_close_window() -> bool:
    now_et = datetime.now(ET)
    if now_et.weekday() >= 5:
        return False
    t = now_et.time()
    return G.EOD_FORCED_CLOSE <= t <= G.MARKET_CLOSE


def is_early_close_today() -> bool:
    d = datetime.now(ET).date()
    return (d.year, d.month, d.day) in G.EARLY_CLOSE_DATES


def vix_is_valid(vix_value: float | None, vix_ts: float | None) -> bool:
    if vix_value is None or vix_ts is None:
        return False
    if time.time() - vix_ts > G.VIX_MAX_AGE_S:
        return False
    return vix_value <= G.MAX_VIX


def check_daily_loss_kill(session_start_nav: float, current_nav: float) -> bool:
    """Returns True if daily loss threshold crossed → trigger kill."""
    if session_start_nav <= 0:
        return False
    drop = (session_start_nav - current_nav) / session_start_nav
    if drop >= G.DAILY_LOSS_HALT_PCT:
        trigger_kill_switch(
            f"daily_loss_{drop*100:.2f}%_start={session_start_nav:.2f}_now={current_nav:.2f}"
        )
        return True
    return False


def gate_summary(vix_value, vix_ts, session_start_nav, current_nav) -> dict:
    """Snapshot of all gates for logging / dashboard."""
    return {
        "kill_switch": kill_switch_active(),
        "market_open": is_market_open_now(),
        "buy_window": is_buy_window_open(),
        "eod": is_eod_close_window(),
        "early_close_day": is_early_close_today(),
        "vix_ok": vix_is_valid(vix_value, vix_ts),
        "vix_value": vix_value,
        "vix_age_s": (time.time() - vix_ts) if vix_ts else None,
        "session_start_nav": session_start_nav,
        "current_nav": current_nav,
        "daily_loss_pct": ((session_start_nav - current_nav) / session_start_nav * 100
                           if session_start_nav > 0 else 0),
    }
