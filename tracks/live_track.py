#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tracks/live_track.py

LIVE TRACK — filtrado dinámico + boost 5× stars + respeto de runtime.

- Consume active_portfolio.json (tiers STAR/NORMAL/OBSERVATION).
- OBSERVATION tickers: skip inmediato — capital_live == 0.
- STAR tickers: capital $15,000 c/u (5× boost).
- NORMAL tickers: capital variable según lo que sobre.
- runtime_config.json: buy_window_start, n_levels, extra_cooldown.
- Si REAL_TRACK_ENABLED=True → SchwabClient reales. Si no → PaperBroker.
"""

import asyncio
import json
import time
from datetime import time as dt_time
from pathlib import Path

from configs import global_config as G
from engine.tick_loop import per_symbol_loop, TickBuffer
from engine.entry_engine import EntryEngine
from engine.state_manager import StateManager, Ledger


class _CfgProxy:
    def __init__(self, sym, meta=None):
        m = meta or {}
        self.symbol = sym
        self.engine_module = m.get("engine_module", f"sol_{sym.lower()}.engine_{sym.lower()}")
        self.regime_lookback_s = 5 * 23400
        self.regime_max_drop_pct = m.get("regime_max_drop_pct") or m.get("regime", 0.05)
        self.overext_lookback_s = 2880 if (m.get("overext_min_drop_pct") or m.get("overext_pct", 0)) > 0 else 0
        self.overext_min_drop_pct = m.get("overext_min_drop_pct") or m.get("overext_pct", 0) or 0
        self.target_profit = G.TARGET_PROFIT
        self.min_time_exit_profit = m.get("min_time_exit_profit", G.MIN_TIME_EXIT_PROFIT)
        self.max_hold_s = m.get("max_hold_s", G.MAX_HOLD_S)
        self.trail_arm_pct = G.TRAIL_ARM_PCT
        self.trail_giveback_pct = G.TRAIL_GIVEBACK_PCT
        self.cooldown_s = G.COOLDOWN_S
        self.allocation_nav = G.ALLOCATION_NAV
        self.calibration_quantile = m.get("quantile", 0.75)


class LiveTrack:
    NAME = "LIVE"

    def __init__(self, portfolio, runtime_cfg, data_source, paper_broker):
        self.portfolio = portfolio
        self.runtime_cfg = runtime_cfg
        self.data = data_source
        # Broker: si REAL_TRACK_ENABLED y REAL_MODE_CONFIRMED existe → real
        # Por ahora usamos paper broker (fills simulados sobre quotes reales)
        self.broker = paper_broker
        self.running = True

        # Sólo tickers con capital_live > 0 (skip observation)
        self._build_tickers_and_capital()

        self.buffers = {sym: TickBuffer() for sym in self.tickers}
        self.entries = {}

        self.state = StateManager("LIVE", G.TRADING_STATE_LIVE,
                                   G.LEDGER_LIVE_CSV, self.initial_cap)
        self.ledger = Ledger("LIVE", G.LEDGER_LIVE_CSV)
        self.live_snapshot = {}
        self.vix_value = None
        self.vix_ts = None
        self.settled_cash = None
        self.settled_cash_ts = None

    def _build_tickers_and_capital(self):
        self.tickers = []
        self.initial_cap = {}
        self.tier_of = {}
        for t in self.portfolio.get("tickers", []):
            sym = t["ticker"]
            cap = t.get("capital_live", 0)
            tier = t.get("tier", "NORMAL")
            self.tier_of[sym] = tier
            if cap > 0:
                self.tickers.append(sym)
                self.initial_cap[sym] = cap

    def reload_portfolio(self, new_portfolio):
        self.portfolio = new_portfolio
        old_tks = set(self.tickers)
        self._build_tickers_and_capital()
        new_tks = set(self.tickers)
        for sym in new_tks - old_tks:
            self.buffers[sym] = TickBuffer()
            # Nuevas entries se cargan en próximo _preload
        # NOTA: no matamos tasks de tickers removidos — se apagan solos por observation gate

    def reload_runtime(self, new_rc):
        self.runtime_cfg = new_rc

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

    async def _settled_cash_poller(self):
        while self.running:
            if self.data:
                try:
                    v = await self.data.get_available_cash()
                    if v and v > 0:
                        self.settled_cash = v; self.settled_cash_ts = time.time()
                except Exception: pass
            else:
                self.settled_cash = G.TOTAL_BUDGET; self.settled_cash_ts = time.time()
            await asyncio.sleep(G.SETTLED_CASH_POLL_S)

    def committed_capital(self) -> float:
        return sum(p.entry_price * p.qty
                   for g in self.state.grids.values() for p in g.open_positions)

    async def _snapshot_saver(self):
        while self.running:
            try:
                tmp = G.LIVE_SNAPSHOT_LIVE.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.live_snapshot))
                tmp.replace(G.LIVE_SNAPSHOT_LIVE)
            except Exception: pass
            await asyncio.sleep(2.0)

    async def _state_saver(self):
        while self.running:
            try: self.state.save(); self.state._check_session_rollover()
            except Exception: pass
            await asyncio.sleep(G.STATE_SAVE_S)

    async def _preload_thresholds(self):
        for sym in self.tickers:
            if sym in self.entries: continue
            cfg = _CfgProxy(sym)
            try:
                e = EntryEngine(cfg)
                e.load_thresholds(
                    thresholds={"hurst": 0.55, "kurtosis": -1.5, "cvd_slope": 0.0,
                                "ou_theta": 0.0, "hilbert_phase": 0.0, "wasserstein": 0.02},
                    mask=(True, True, True, True, True, True),
                )
                self.entries[sym] = e
            except Exception:
                self.entries[sym] = None

    def _parse_buy_window(self):
        s = self.runtime_cfg.get("buy_window_start_hhmm", "09:30")
        try:
            h, m = s.split(":")
            return dt_time(int(h), int(m))
        except Exception:
            return None

    async def run(self):
        await self._preload_thresholds()
        tasks = [
            asyncio.create_task(self._vix_poller()),
            asyncio.create_task(self._settled_cash_poller()),
            asyncio.create_task(self._snapshot_saver()),
            asyncio.create_task(self._state_saver()),
        ]
        n_levels = self.runtime_cfg.get("n_levels", G.N_LEVELS_DEFAULT)
        extra_cd = self.runtime_cfg.get("extra_cooldown_s", 0)
        bw_start = self._parse_buy_window()

        for sym in self.tickers:
            if self.entries.get(sym) is None: continue
            cfg = _CfgProxy(sym)
            tasks.append(asyncio.create_task(per_symbol_loop(
                track_name="LIVE", sym=sym,
                ticker_cfg={"symbol": sym, "target_profit": cfg.target_profit,
                            "allocation_nav": cfg.allocation_nav,
                            "max_hold_s": cfg.max_hold_s,
                            "min_time_exit_profit": cfg.min_time_exit_profit},
                buffer=self.buffers[sym], entry_engine=self.entries[sym],
                state=self.state, ledger=self.ledger, broker=self.broker,
                vix_getter=lambda: (self.vix_value, self.vix_ts),
                settled_cash_getter=lambda: self.settled_cash,
                committed_capital_getter=self.committed_capital,
                live_snapshot_dict=self.live_snapshot,
                is_live_track=True,
                tier_of_ticker=self.tier_of.get(sym, "NORMAL"),
                n_levels=n_levels,
                extra_cooldown_s=extra_cd,
                buy_window_start_override=bw_start,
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
