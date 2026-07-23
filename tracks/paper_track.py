#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tracks/paper_track.py

PAPER TRACK — ground truth sin filtros.

- Opera TODOS los tickers del universo.
- Cada ticker recibe $1,000 (baseline).
- NO respeta observation/star tiers — es el laboratorio.
- Fills 100% simulados (quotes son reales via Schwab en PAPER_LIVE).
- Ledger + state separados.
"""

import asyncio
import json
import time
from pathlib import Path

from configs import global_config as G
from engine.tick_loop import per_symbol_loop, TickBuffer
from engine.entry_engine import EntryEngine
from engine.state_manager import StateManager, Ledger


class _CfgProxy:
    """Proxy dataclass-like para EntryEngine y check_exits."""
    def __init__(self, sym, meta=None):
        m = meta or {}
        self.symbol = sym
        self.engine_module = m.get("engine_module", f"sol_{sym.lower()}.engine_{sym.lower()}")
        self.regime_lookback_s = 5 * 23400
        self.regime_max_drop_pct = m.get("regime", 0.05)
        self.overext_lookback_s = 2880 if m.get("overext_pct", 0) > 0 else 0
        self.overext_min_drop_pct = m.get("overext_pct", 0) or 0
        self.target_profit = G.TARGET_PROFIT
        self.min_time_exit_profit = G.MIN_TIME_EXIT_PROFIT
        self.max_hold_s = G.MAX_HOLD_S
        self.trail_arm_pct = G.TRAIL_ARM_PCT
        self.trail_giveback_pct = G.TRAIL_GIVEBACK_PCT
        self.cooldown_s = G.COOLDOWN_S
        self.n_levels = G.N_LEVELS_DEFAULT
        self.allocation_nav = G.ALLOCATION_NAV
        self.calibration_quantile = m.get("quantile", 0.75)


class PaperTrack:
    NAME = "PAPER"

    def __init__(self, tickers, data_source, paper_broker):
        self.tickers = tickers
        self.broker = paper_broker
        self.data = data_source
        self.running = True
        self.buffers = {sym: TickBuffer() for sym in tickers}
        self.entries = {}
        initial_cap = {sym: G.NORMAL_CAPITAL for sym in tickers}
        self.state = StateManager("PAPER", G.TRADING_STATE_PAPER,
                                   G.LEDGER_PAPER_CSV, initial_cap)
        self.ledger = Ledger("PAPER", G.LEDGER_PAPER_CSV)
        self.live_snapshot = {}
        self.vix_value = None
        self.vix_ts = None

    async def _vix_poller(self):
        while self.running:
            if self.data:
                try:
                    v, ts = await self.data.get_vix()
                    if v: self.vix_value, self.vix_ts = v, ts
                except Exception: pass
            else:
                self.vix_value, self.vix_ts = 18.0, time.time()
            await asyncio.sleep(G.VIX_POLL_S)

    async def _snapshot_saver(self):
        while self.running:
            try:
                tmp = G.LIVE_SNAPSHOT_PAPER.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.live_snapshot))
                tmp.replace(G.LIVE_SNAPSHOT_PAPER)
            except Exception: pass
            await asyncio.sleep(2.0)

    async def _state_saver(self):
        while self.running:
            try: self.state.save(); self.state._check_session_rollover()
            except Exception: pass
            await asyncio.sleep(G.STATE_SAVE_S)

    async def _preload_thresholds(self):
        v7_root = Path.home() / "StockProcessAnalisysHighPerformance"
        for sym in self.tickers:
            cfg_proxy = _CfgProxy(sym)
            try:
                e = EntryEngine(cfg_proxy)
                e.load_thresholds(
                    thresholds={"hurst": 0.55, "kurtosis": -1.5, "cvd_slope": 0.0,
                                "ou_theta": 0.0, "hilbert_phase": 0.0, "wasserstein": 0.02},
                    mask=(True, True, True, True, True, True),
                )
                self.entries[sym] = e
            except Exception:
                self.entries[sym] = None

    async def run(self):
        await self._preload_thresholds()
        tasks = [
            asyncio.create_task(self._vix_poller()),
            asyncio.create_task(self._snapshot_saver()),
            asyncio.create_task(self._state_saver()),
        ]
        for sym in self.tickers:
            if self.entries.get(sym) is None: continue
            cfg = _CfgProxy(sym)
            tasks.append(asyncio.create_task(per_symbol_loop(
                track_name="PAPER", sym=sym,
                ticker_cfg={"symbol": sym, "target_profit": cfg.target_profit,
                            "allocation_nav": cfg.allocation_nav},
                buffer=self.buffers[sym], entry_engine=self.entries[sym],
                state=self.state, ledger=self.ledger, broker=self.broker,
                vix_getter=lambda: (self.vix_value, self.vix_ts),
                settled_cash_getter=lambda: G.TOTAL_BUDGET,
                committed_capital_getter=lambda: 0.0,
                live_snapshot_dict=self.live_snapshot,
                is_live_track=False, tier_of_ticker=None,
                n_levels=G.N_LEVELS_DEFAULT,
                extra_cooldown_s=0, buy_window_start_override=None,
            )))
        while self.running:
            await asyncio.sleep(30)
        for t in tasks: t.cancel()

    async def shutdown(self):
        self.running = False
        self.state.save()

    def status(self):
        return {"nav": self.state.total_nav(),
                "open": sum(len(g.open_positions) for g in self.state.grids.values())}
