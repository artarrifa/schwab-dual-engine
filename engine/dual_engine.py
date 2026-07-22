#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
engine/dual_engine.py

Orquestador principal. 1 tick → 2 pistas paralelas (PAPER, LIVE) con
ledgers y states separados. Cada pista tiene su propia lógica pero
comparten quotes, VIX y settled cash del broker real.

Los tracks se ejecutan como corrutinas async en el mismo event loop.
"""

import asyncio
import json
import logging
import signal
import sys
import time
from pathlib import Path
from typing import Dict

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from configs import global_config as G
from tracks.paper_track import PaperTrack
from tracks.live_track import LiveTrack
from broker.schwab_client import SchwabClient
from broker.paper_broker import PaperBroker
from broker.mock_broker import MockBroker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout),
              logging.FileHandler(G.LOG_DIR / "dual.log", mode="a")],
)
log = logging.getLogger("DUAL")


class DualEngine:
    def __init__(self):
        self.running = True

        # Broker real (para quotes/VIX/cash — usado por AMBAS pistas)
        # PaperBroker delega quotes a SchwabClient pero simula fills.
        # LiveTrack usará SchwabClient directamente para fills reales
        # (sólo si REAL_TRACK_ENABLED).
        if G.PAPER_LIVE:
            log.warning("📡 PAPER_LIVE mode — quotes/VIX/cash reales, fills simulados en PAPER track")
            self.data_client = SchwabClient()
        else:
            log.info("DRY_RUN mode — MockBroker con replay histórico")
            self.data_client = None

        # Portfolio activo (viene del clasificador diario)
        self.portfolio = self._load_portfolio()
        self.runtime_cfg = self._load_runtime_config()

        # PAPER: opera TODOS los 100 tickers, sin filtros
        universe = self._load_universe()
        log.info(f"Universo desde consolidated_ranking: {len(universe)} tickers")

        self.paper_track = PaperTrack(
            tickers=universe,
            data_source=self.data_client,
            paper_broker=PaperBroker(self.data_client),
        )
        self.live_track = LiveTrack(
            portfolio=self.portfolio,
            runtime_cfg=self.runtime_cfg,
            data_source=self.data_client,
            paper_broker=PaperBroker(self.data_client),  # fills simulados hasta REAL flag
        )

        signal.signal(signal.SIGINT, self._shutdown)
        signal.signal(signal.SIGTERM, self._shutdown)

    def _shutdown(self, *_):
        log.warning("Shutdown signal received")
        self.running = False

    def _load_portfolio(self):
        if not G.ACTIVE_PORTFOLIO_JSON.exists():
            log.warning("active_portfolio.json no existe — usando default all-normal")
            return {"stars": [], "normals": [], "observations": [], "tickers": []}
        return json.loads(G.ACTIVE_PORTFOLIO_JSON.read_text())

    def _load_runtime_config(self):
        if not G.RUNTIME_CONFIG_JSON.exists():
            log.warning("runtime_config.json no existe — usando defaults")
            return {"buy_window_start_hhmm": "09:30",
                    "n_levels": G.N_LEVELS_DEFAULT,
                    "extra_cooldown_s": 0}
        return json.loads(G.RUNTIME_CONFIG_JSON.read_text())

    def _load_universe(self):
        """Cargar el universo completo desde el ranking semanal."""
        if not G.UNIVERSE_JSON.exists():
            log.error("consolidated_ranking.json no existe — necesita recalibración semanal")
            return []
        ranking = json.loads(G.UNIVERSE_JSON.read_text())
        return [r["ticker"] for r in ranking.get("ranking", [])]

    async def _hot_reload_watcher(self):
        """Detecta cambios en portfolio/runtime cada N segundos y recarga."""
        last_portfolio_mtime = 0
        last_runtime_mtime = 0
        while self.running:
            try:
                if G.ACTIVE_PORTFOLIO_JSON.exists():
                    mt = G.ACTIVE_PORTFOLIO_JSON.stat().st_mtime
                    if mt > last_portfolio_mtime:
                        last_portfolio_mtime = mt
                        new_portfolio = json.loads(G.ACTIVE_PORTFOLIO_JSON.read_text())
                        log.info(f"🔄 Portfolio recargado: {len(new_portfolio.get('stars',[]))} stars, "
                                 f"{new_portfolio.get('normals_count',0)} normal, "
                                 f"{new_portfolio.get('observations_count',0)} obs")
                        self.live_track.reload_portfolio(new_portfolio)
                if G.RUNTIME_CONFIG_JSON.exists():
                    mt = G.RUNTIME_CONFIG_JSON.stat().st_mtime
                    if mt > last_runtime_mtime:
                        last_runtime_mtime = mt
                        new_rc = json.loads(G.RUNTIME_CONFIG_JSON.read_text())
                        log.info(f"🔄 Runtime config recargado: buy_window={new_rc.get('buy_window_start_hhmm')}, "
                                 f"n_levels={new_rc.get('n_levels')}")
                        self.live_track.reload_runtime(new_rc)
            except Exception as e:
                log.exception(f"Hot reload error: {e}")
            await asyncio.sleep(30)

    async def run(self):
        log.info("=" * 70)
        log.info(f"DUAL ENGINE booting  DRY_RUN={G.DRY_RUN} PAPER_LIVE={G.PAPER_LIVE} "
                 f"REAL_TRACK={G.REAL_TRACK_ENABLED}")
        log.info(f"Budget total: ${G.TOTAL_BUDGET:,.0f}")
        log.info(f"Portfolio: {len(self.portfolio.get('stars',[]))} stars × ${G.STAR_CAPITAL:,.0f}, "
                 f"{self.portfolio.get('normals_count',0)} normal × ${G.NORMAL_CAPITAL:,.0f}, "
                 f"{self.portfolio.get('observations_count',0)} observation × $0")
        log.info(f"Runtime: buy_window_start={self.runtime_cfg.get('buy_window_start_hhmm','09:30')} "
                 f"n_levels={self.runtime_cfg.get('n_levels', G.N_LEVELS_DEFAULT)}")
        log.info("=" * 70)

        tasks = [
            asyncio.create_task(self.paper_track.run()),
            asyncio.create_task(self.live_track.run()),
            asyncio.create_task(self._hot_reload_watcher()),
        ]

        while self.running:
            await asyncio.sleep(30)
            paper_status = self.paper_track.status()
            live_status = self.live_track.status()
            log.info(f"❤️  PAPER nav=${paper_status['nav']:,.2f} open={paper_status['open']}  |  "
                     f"LIVE nav=${live_status['nav']:,.2f} open={live_status['open']}")

        for t in tasks:
            t.cancel()
        await self.paper_track.shutdown()
        await self.live_track.shutdown()
        log.info("Dual engine shut down cleanly.")


async def _amain():
    bot = DualEngine()
    await bot.run()


if __name__ == "__main__":
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        pass
