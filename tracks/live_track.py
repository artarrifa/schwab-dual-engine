#!/usr/bin/env python3
"""LIVE TRACK — filtrado, boost stars, respeta runtime_config.

Consume active_portfolio.json (tiers) y runtime_config.json (ajustes).
Si REAL_TRACK_ENABLED, dispara órdenes reales via SchwabClient.
"""
from .base_track import BaseTrack

class LiveTrack(BaseTrack):
    NAME = "LIVE"
    def __init__(self, portfolio, runtime_cfg, data_source, paper_broker):
        # Solo opera tickers en portfolio con capital_live > 0
        active_tks = [t["ticker"] for t in portfolio.get("tickers", [])
                      if t.get("capital_live", 0) > 0]
        super().__init__(active_tks, data_source, paper_broker)
        self.portfolio = portfolio
        self.runtime_cfg = runtime_cfg
        # aplica: n_levels dinámico, buy_window_start, cooldown_extra, star_capital

    def reload_portfolio(self, new_portfolio):
        self.portfolio = new_portfolio
        active_tks = [t["ticker"] for t in new_portfolio.get("tickers", [])
                      if t.get("capital_live", 0) > 0]
        self.tickers = active_tks

    def reload_runtime(self, new_rc):
        self.runtime_cfg = new_rc
