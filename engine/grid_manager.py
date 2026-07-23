#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
schwabV7/engine/grid_manager.py
Per-symbol grid manager: NAV equity sizing, N_LEVELS slot limit,
cooldown enforcement.

Same math as backtest:
  NAV = cash + Σ (entry_price × qty)  for open positions in this symbol
  order_size = min(cash, NAV × allocation_nav / n_levels)
"""

from dataclasses import dataclass, field
from typing import List
from math import floor

from .exit_engine import Position


@dataclass
class Grid:
    symbol: str
    cash: float
    open_positions: List[Position] = field(default_factory=list)
    last_buy_ts: int = 0
    stop_cooldown_until_ts: int = 0

    def nav(self) -> float:
        return self.cash + sum(p.entry_price * p.qty for p in self.open_positions)

    def can_open(self, now_ts: int, cfg) -> tuple[bool, str]:
        if now_ts - self.last_buy_ts < cfg.cooldown_s:
            return False, "cooldown"
        if len(self.open_positions) >= cfg.n_levels:
            return False, "grid_full"
        if now_ts < self.stop_cooldown_until_ts:
            return False, "stop_cooldown"
        return True, "ok"

    def order_size(self, cfg) -> float:
        """Equity NAV sizing — SOL formula."""
        nav = self.nav()
        return min(self.cash, nav * cfg.allocation_nav / cfg.n_levels)

    def register_buy(self, pos: Position):
        self.open_positions.append(pos)
        self.cash -= pos.entry_price * pos.qty
        self.last_buy_ts = pos.entry_ts

    def register_sell(self, pos: Position, sell_price: float) -> float:
        """Returns realized PnL."""
        proceeds = pos.qty * sell_price
        self.cash += proceeds
        self.open_positions = [p for p in self.open_positions if p is not pos]
        return proceeds - (pos.entry_price * pos.qty)

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "cash": self.cash,
            "last_buy_ts": self.last_buy_ts,
            "stop_cooldown_until_ts": self.stop_cooldown_until_ts,
            "open_positions": [
                {
                    "symbol": p.symbol,
                    "entry_price": p.entry_price,
                    "qty": p.qty,
                    "entry_ts": p.entry_ts,
                    "limit_sell_target": p.limit_sell_target,
                    "peak_price": p.peak_price,
                }
                for p in self.open_positions
            ],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Grid":
        g = cls(symbol=d["symbol"], cash=d["cash"])
        g.last_buy_ts = d.get("last_buy_ts", 0)
        g.stop_cooldown_until_ts = d.get("stop_cooldown_until_ts", 0)
        for pd_ in d.get("open_positions", []):
            g.open_positions.append(Position(
                symbol=pd_["symbol"],
                entry_price=pd_["entry_price"],
                qty=pd_["qty"],
                entry_ts=pd_["entry_ts"],
                limit_sell_target=pd_["limit_sell_target"],
                peak_price=pd_["peak_price"],
            ))
        return g


def round_qty_shares(cash: float, price: float) -> int:
    """Whole-share round-down for equities (Schwab requires integer shares
    on most equity orders; fractional shares are a separate order type)."""
    if price <= 0:
        return 0
    return int(floor(cash / price))
