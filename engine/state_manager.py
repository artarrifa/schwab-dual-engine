#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
engine/state_manager.py

Portado de schwabV7 pero adaptado para tracks DUALES:
cada track (PAPER/LIVE) tiene su propio state file + ledger.
"""

import csv
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Dict

from configs import global_config as G
from engine.grid_manager import Grid


class StateManager:
    """Un StateManager por track. state_path y ledger_path se pasan al init."""

    def __init__(self, track_name: str, state_path: Path, ledger_path: Path,
                 initial_capital_per_ticker: dict):
        """initial_capital_per_ticker: dict {ticker: capital_usd}."""
        self.track = track_name
        self.state_path = state_path
        self.ledger_path = ledger_path
        self.initial_cap = initial_capital_per_ticker
        G.STATE_DIR.mkdir(parents=True, exist_ok=True)
        G.LOG_DIR.mkdir(parents=True, exist_ok=True)

        self.grids: Dict[str, Grid] = {}
        self._total_capital = sum(initial_capital_per_ticker.values())
        self.session_start_nav: float = self._total_capital
        self.session_start_date: str = ""
        self.daily_capital_spent: float = 0.0
        self.daily_capital_limit: float = self._total_capital
        self.load_or_init()

    def load_or_init(self):
        if self.state_path.exists():
            data = json.loads(self.state_path.read_text())
            self.grids = {sym: Grid.from_dict(g) for sym, g in data["grids"].items()}
            self.session_start_nav = data.get("session_start_nav", self._total_capital)
            self.session_start_date = data.get("session_start_date", "")
            self.daily_capital_limit = data.get("daily_capital_limit", self._total_capital)
            self.daily_capital_spent = self._recompute_daily_spent_from_ledger()
            self._check_session_rollover()

            # Rebalance grids si active_portfolio cambió
            for sym, cap in self.initial_cap.items():
                if sym not in self.grids:
                    self.grids[sym] = Grid(symbol=sym, cash=float(cap))
            return
        # Fresh start
        for sym, cap in self.initial_cap.items():
            self.grids[sym] = Grid(symbol=sym, cash=float(cap))
        self.session_start_nav = self._total_capital
        self.session_start_date = datetime.now().strftime("%Y-%m-%d")
        self.daily_capital_spent = self._recompute_daily_spent_from_ledger()
        self.daily_capital_limit = self._total_capital
        self.save()

    def _recompute_daily_spent_from_ledger(self) -> float:
        if not self.ledger_path.exists():
            return 0.0
        today = datetime.now().strftime("%Y-%m-%d")
        total = 0.0
        try:
            with open(self.ledger_path, newline="") as f:
                reader = csv.reader(f)
                next(reader, None)
                for row in reader:
                    if len(row) < 9 or row[3] != "BUY":
                        continue
                    row_date = datetime.fromtimestamp(int(row[0])).strftime("%Y-%m-%d")
                    if row_date != today:
                        continue
                    total += float(row[5]) * float(row[6])
        except Exception:
            pass
        return total

    def _check_session_rollover(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if self.session_start_date != today:
            self.session_start_nav = self.total_nav()
            self.session_start_date = today
            self.daily_capital_spent = 0.0
            self.daily_capital_limit = self._total_capital
            self.save()

    def total_nav(self) -> float:
        return sum(g.nav() for g in self.grids.values())

    def daily_capital_remaining(self) -> float:
        return self.daily_capital_limit - self.daily_capital_spent

    def record_buy_spend(self, amount: float):
        self.daily_capital_spent += amount

    def save(self):
        payload = {
            "track": self.track,
            "session_start_nav": self.session_start_nav,
            "session_start_date": self.session_start_date,
            "daily_capital_spent": self.daily_capital_spent,
            "daily_capital_limit": self.daily_capital_limit,
            "saved_ts": int(time.time()),
            "grids": {sym: g.to_dict() for sym, g in self.grids.items()},
        }
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2))
        tmp.replace(self.state_path)


class Ledger:
    HEADERS = ["ts_utc", "iso_utc", "symbol", "action", "reason",
               "price", "qty", "cash_delta", "pnl", "grid_cash_after",
               "grid_open_after", "dry_run", "track"]

    def __init__(self, track_name: str, path: Path):
        self.track = track_name
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with open(path, "w", newline="") as f:
                csv.writer(f).writerow(self.HEADERS)

    def log(self, symbol: str, action: str, reason: str,
            price: float, qty: float, cash_delta: float, pnl: float,
            grid_cash_after: float, grid_open_after: int, dry_run: bool):
        ts = int(time.time())
        iso = datetime.utcnow().isoformat(timespec="seconds") + "Z"
        with open(self.path, "a", newline="") as f:
            csv.writer(f).writerow([
                ts, iso, symbol, action, reason,
                f"{price:.4f}", f"{qty:.6f}", f"{cash_delta:.4f}", f"{pnl:.4f}",
                f"{grid_cash_after:.4f}", grid_open_after, int(dry_run), self.track,
            ])
