#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
engine/tick_loop.py

Loop de trading por-símbolo compartido entre tracks PAPER y LIVE.
Portado de schwabV7/engine/main.py::per_symbol_loop pero parametrizado por
`track` (nombre, ledger, state, filtros).

Cada track pasa:
  - config (StateManager, Ledger, EntryEngine, TickBuffer)
  - filtros propios (allow_ticker_fn callback)
  - broker (PaperBroker o SchwabClient)

El loop implementa:
  1. Fetch quote → push a buffer
  2. Check exits en posiciones abiertas (LIMIT / TRAIL / SLOPE / TIME_BE / EOD_BE)
  3. Gates: kill switch, daily loss, buy window, VIX, cooldown, grid full
  4. Gate settled cash + daily budget
  5. Entry: 6 reglas físicas + z-score dip
  6. Registro en ledger + snapshot para dashboard
"""

import asyncio
import json
import logging
import time
from collections import deque
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from configs import global_config as G
from engine.entry_engine import EntryEngine
from engine.exit_engine import Position, check_exits
from engine.grid_manager import Grid, round_qty_shares
from engine.risk_gate import (
    kill_switch_active, check_daily_loss_kill,
    is_buy_window_open, is_eod_close_window, vix_is_valid,
)
from engine.state_manager import StateManager, Ledger

log = logging.getLogger(__name__)


class TickBuffer:
    """Rolling buffer per-symbol para price/CVD/volume."""
    def __init__(self, maxlen: int = 3600):
        self.prices = deque(maxlen=maxlen)
        self.cvd = deque(maxlen=maxlen)
        self.vol = deque(maxlen=maxlen)
        self._cvd_run = 0.0
        self._last_price = None

    def push(self, price: float, vol_delta: float = 1.0):
        if self._last_price is None:
            sign = 0
        else:
            sign = 1 if price > self._last_price else (-1 if price < self._last_price else 0)
        self._cvd_run += sign * vol_delta
        self.prices.append(price); self.cvd.append(self._cvd_run); self.vol.append(vol_delta)
        self._last_price = price

    def np_arrays(self):
        return (np.array(self.prices), np.array(self.cvd), np.array(self.vol))


class SymbolContext:
    """Estado por-ticker para una track."""
    def __init__(self, ticker: str, cfg_ticker: dict, buffer: TickBuffer):
        self.ticker = ticker
        self.cfg = cfg_ticker    # dict con calibración del ticker
        self.buffer = buffer
        self.entry_engine = None  # se setea despues del preload

    def load_thresholds(self, thresholds: dict, mask: tuple):
        # Usa un shim: EntryEngine espera un dataclass, pasamos dict directo
        self.entry_engine = _SimpleEntryEngine(thresholds, mask, self.cfg)


class _SimpleEntryEngine:
    """Adaptador liviano — evita depender del cfg dataclass del V7."""
    def __init__(self, thresholds, mask, cfg_ticker):
        self.thresholds = thresholds
        self.mask = mask
        self.cfg_ticker = cfg_ticker  # tiene target_profit, quantile, etc.

    def should_buy(self, prices, cvd, vol, now_idx):
        """Portada literal de schwabV7/engine/entry_engine.py"""
        # Placeholder: full logic requires porting entry_engine.should_buy properly.
        # For now, delegate to entry_engine module functions if available.
        try:
            # Import at use time to avoid circular
            from engine import entry_engine as ee
            # Build ad-hoc EntryEngine from cfg_ticker
            e = ee.EntryEngine(_TickerCfgProxy(self.cfg_ticker))
            e.load_thresholds(self.thresholds, self.mask)
            return e.should_buy(prices, cvd, vol, now_idx)
        except Exception as ex:
            return False, f"engine_err:{ex}"


class _TickerCfgProxy:
    """Emulates the TickerConfig dataclass from V7 con los atributos que EntryEngine usa."""
    def __init__(self, cfg_dict):
        self.symbol = cfg_dict.get("symbol", "")
        self.engine_module = cfg_dict.get("engine_module", "")
        # Rellenar defaults desde G
        self.regime_lookback_s = G.STOP_COOLDOWN_S * 3
        self.regime_max_drop_pct = cfg_dict.get("regime_max_drop_pct", 0.05)
        self.overext_lookback_s = cfg_dict.get("overext_lookback_s", 0)
        self.overext_min_drop_pct = cfg_dict.get("overext_min_drop_pct", 0.0)


async def per_symbol_loop(
    track_name: str,
    sym: str,
    ticker_cfg: dict,
    buffer: TickBuffer,
    entry_engine: EntryEngine,
    state: StateManager,
    ledger: Ledger,
    broker,
    vix_getter: Callable[[], tuple],       # returns (vix_value, vix_ts)
    settled_cash_getter: Callable[[], Optional[float]],
    committed_capital_getter: Callable[[], float],
    live_snapshot_dict: dict,
    is_live_track: bool,                    # True si este track debe respetar tier
    tier_of_ticker: Optional[str],          # STAR, NORMAL, OBSERVATION (solo LIVE)
    n_levels: int,                          # runtime-adjusted
    extra_cooldown_s: int,                  # runtime-adjusted
    buy_window_start_override,              # datetime.time o None
):
    """El loop principal. Corre hasta que state.running=False."""
    grid = state.grids[sym]
    while True:
        try:
            q = await broker.get_quote(sym)
            if q is None:
                _snapshot(live_snapshot_dict, sym, grid, "no_quote")
                await asyncio.sleep(1.0); continue
            buffer.push(q.last)
            now_ts = int(time.time())

            # ---- Exit checks ----
            prices_list = list(buffer.prices)
            recent3 = prices_list[-3:] if len(prices_list) >= 3 else prices_list
            is_eod = is_eod_close_window()

            for pos in list(grid.open_positions):
                exit_sig = check_exits(pos, now_ts, q.last, q.bid, q.ask,
                                        recent3, _TickerCfgProxy(ticker_cfg),
                                        is_eod=is_eod)
                if exit_sig is None: continue
                exit_type, sell_price = exit_sig
                rec = await broker.place_limit_sell(sym, int(pos.qty), sell_price)
                if rec.get("status") != "FILLED": continue
                pnl = grid.register_sell(pos, sell_price)
                ledger.log(symbol=sym, action="SELL", reason=exit_type,
                           price=sell_price, qty=pos.qty,
                           cash_delta=pos.qty*sell_price, pnl=pnl,
                           grid_cash_after=grid.cash,
                           grid_open_after=len(grid.open_positions),
                           dry_run=(G.DRY_RUN or not is_live_track))
                log.info(f"[{track_name}/{sym}] SELL {exit_type} qty={pos.qty} "
                         f"@${sell_price:.2f} pnl=${pnl:+.2f}")
                _snapshot(live_snapshot_dict, sym, grid, f"SELL:{exit_type}",
                          q.last, q.bid, q.ask)

            # ---- Kill switch / gates ----
            if kill_switch_active():
                _snapshot(live_snapshot_dict, sym, grid, "kill_switch", q.last, q.bid, q.ask)
                await asyncio.sleep(5.0); continue

            nav = state.total_nav()
            if check_daily_loss_kill(state.session_start_nav, nav):
                log.critical(f"[{track_name}] KILL SWITCH nav=${nav:.2f}")
                await asyncio.sleep(5.0); continue

            # LIVE track respeta OBSERVATION: cero capital → skip entries
            if is_live_track and tier_of_ticker == "OBSERVATION":
                _snapshot(live_snapshot_dict, sym, grid, "observation", q.last, q.bid, q.ask)
                await asyncio.sleep(2.0); continue

            # Buy window custom (adjuster puede posponerla)
            if not _is_within_buy_window(buy_window_start_override):
                _snapshot(live_snapshot_dict, sym, grid, "buy_window_closed", q.last, q.bid, q.ask)
                await asyncio.sleep(1.0); continue

            vix_v, vix_ts = vix_getter()
            if not vix_is_valid(vix_v, vix_ts):
                _snapshot(live_snapshot_dict, sym, grid, "vix_invalid", q.last, q.bid, q.ask)
                await asyncio.sleep(1.0); continue

            # Grid cooldown + full
            cooldown_effective = G.COOLDOWN_S + extra_cooldown_s
            if now_ts - grid.last_buy_ts < cooldown_effective:
                _snapshot(live_snapshot_dict, sym, grid, "cooldown", q.last, q.bid, q.ask)
                await asyncio.sleep(1.0); continue
            if len(grid.open_positions) >= n_levels:
                _snapshot(live_snapshot_dict, sym, grid, "grid_full", q.last, q.bid, q.ask)
                await asyncio.sleep(1.0); continue

            if len(prices_list) < 300:
                _snapshot(live_snapshot_dict, sym, grid, "warming_up", q.last, q.bid, q.ask)
                await asyncio.sleep(1.0); continue

            prices_arr, cvd_arr, vol_arr = buffer.np_arrays()
            should, buy_reason = entry_engine.should_buy(
                prices_arr, cvd_arr, vol_arr, len(prices_arr) - 1)
            if not should:
                _snapshot(live_snapshot_dict, sym, grid, "WAIT", q.last, q.bid, q.ask)
                await asyncio.sleep(1.0); continue

            _snapshot(live_snapshot_dict, sym, grid, f"BUY:{buy_reason}", q.last, q.bid, q.ask)

            # Sizing NAV
            allocation = ticker_cfg.get("allocation_nav", G.ALLOCATION_NAV)
            order_cash = min(grid.cash, grid.nav() * allocation / n_levels)
            qty = round_qty_shares(order_cash, q.ask)
            if qty < 1:
                await asyncio.sleep(1.0); continue

            # Settled cash gate + daily budget (solo LIVE track)
            if is_live_track:
                settled = settled_cash_getter()
                if settled is None:
                    _snapshot(live_snapshot_dict, sym, grid, "settled_cash_unknown", q.last, q.bid, q.ask)
                    await asyncio.sleep(1.0); continue
                if committed_capital_getter() + (qty * q.ask) > settled * G.SETTLED_CASH_USABLE_PCT:
                    _snapshot(live_snapshot_dict, sym, grid, "settled_cash_limit", q.last, q.bid, q.ask)
                    await asyncio.sleep(1.0); continue
                if state.daily_capital_remaining() < qty * q.ask:
                    _snapshot(live_snapshot_dict, sym, grid, "daily_budget_hit", q.last, q.bid, q.ask)
                    await asyncio.sleep(1.0); continue

            # BUY
            buy_rec = await broker.place_limit_buy(sym, qty, q.ask)
            if buy_rec.get("status") != "FILLED":
                await asyncio.sleep(1.0); continue

            fill = buy_rec["fill_price"]
            target_profit = ticker_cfg.get("target_profit", G.TARGET_PROFIT)
            pos = Position(symbol=sym, entry_price=fill, qty=qty, entry_ts=now_ts,
                           limit_sell_target=round(fill * (1 + target_profit), 2),
                           peak_price=fill)
            grid.register_buy(pos)
            state.record_buy_spend(fill * qty)
            ledger.log(symbol=sym, action="BUY", reason=buy_reason,
                       price=fill, qty=qty, cash_delta=-fill*qty, pnl=0.0,
                       grid_cash_after=grid.cash,
                       grid_open_after=len(grid.open_positions),
                       dry_run=(G.DRY_RUN or not is_live_track))
            log.info(f"[{track_name}/{sym}] BUY qty={qty} @${fill:.2f} target=${pos.limit_sell_target}")

        except Exception as e:
            log.exception(f"[{track_name}/{sym}] loop error: {e}")
            await asyncio.sleep(2.0)
        await asyncio.sleep(1.0)


def _snapshot(live_dict, sym, grid, status, price=None, bid=None, ask=None):
    avg_entry = None
    unreal = 0.0
    if grid.open_positions:
        total_qty = sum(p.qty for p in grid.open_positions)
        if total_qty:
            avg_entry = sum(p.entry_price*p.qty for p in grid.open_positions) / total_qty
        if price is not None:
            unreal = sum((price - p.entry_price)*p.qty for p in grid.open_positions)
    live_dict[sym] = {
        "price": price, "bid": bid, "ask": ask, "status": status,
        "open_positions": len(grid.open_positions),
        "avg_entry": avg_entry, "unrealized_pnl": unreal,
        "cash": grid.cash, "ts": time.time(),
    }


def _is_within_buy_window(start_override) -> bool:
    """Igual a is_buy_window_open pero con override."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    et = ZoneInfo("America/New_York")
    now_et = datetime.now(et)
    if now_et.weekday() >= 5: return False
    t = now_et.time()
    start = start_override if start_override else G.BUY_WINDOW_START_DEFAULT
    return start <= t <= G.BUY_WINDOW_END
