#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
schwabV7/engine/exit_engine.py
Never-sell-negative exit rules — port of the backtest logic to live.

Given a position and the current market snapshot, returns:
  - None                    → hold
  - ("LIMIT", target_price) → target hit (limit sell)
  - ("TRAIL", bid)          → trailing giveback triggered
  - ("SLOPE", bid)          → 2 downticks preventative exit
  - ("TIME_BE", bid)        → time-based break-even after max_hold_s
  - ("EOD_BE", bid)         → forced end-of-day exit (only if ≥ break-even)

`recent_prices` is the last 3 tick prices (price[t-2], price[t-1], price[t])
for the SLOPE 2-downtick detection.

Fee-rate is 0 (Schwab commission-free) so base_min = entry price.
"""

from dataclasses import dataclass
from typing import Optional, Tuple


@dataclass
class Position:
    symbol: str
    entry_price: float
    qty: float
    entry_ts: int              # unix seconds
    limit_sell_target: float   # entry * (1 + target_profit), rounded
    peak_price: float          # updated in check_exits


def check_exits(pos: Position,
                now_ts: int,
                last_price: float,
                bid: float,
                ask: float,
                recent_prices: list,
                cfg,
                is_eod: bool = False,
                fee_rate: float = 0.0) -> Optional[Tuple[str, float]]:
    """
    Returns exit signal (type, price) or None.
    Priority order: LIMIT > TRAIL > SLOPE > TIME_BE > EOD_BE.
    """
    # Update peak (caller must persist)
    if last_price > pos.peak_price:
        pos.peak_price = last_price

    age = now_ts - pos.entry_ts
    base_min = pos.entry_price * (1 + 2 * fee_rate)   # break-even

    # (1) Limit target hit — fills at target price
    if last_price >= pos.limit_sell_target:
        return ("LIMIT", pos.limit_sell_target)

    # (2) Trailing stop — armed once we've hit +arm%, sell on giveback
    trail_arm = pos.entry_price * (1 + cfg.trail_arm_pct)
    trail_floor = pos.entry_price * (1 + cfg.trail_arm_pct - cfg.trail_giveback_pct)
    if pos.peak_price >= trail_arm:
        if bid <= pos.peak_price * (1 - cfg.trail_giveback_pct) and bid >= trail_floor:
            return ("TRAIL", bid)

    # (3) SLOPE — 2 consecutive downticks + still profitable
    if bid >= base_min and len(recent_prices) >= 3:
        p0, p1, p2 = recent_prices[-3], recent_prices[-2], recent_prices[-1]
        if p2 < p1 and p1 < p0:
            return ("SLOPE", bid)

    # (4) Time-based break-even (anti-freeze)
    time_min = pos.entry_price * (1 + cfg.min_time_exit_profit)
    if age >= cfg.max_hold_s and bid >= time_min:
        return ("TIME_BE", bid)

    # (5) End of day forced close — only if profitable (never negative)
    if is_eod and bid >= base_min:
        return ("EOD_BE", bid)

    return None
