#!/usr/bin/env python3
"""PAPER TRACK — todos los tickers, sin filtros, fills simulados.

Ground truth: usa quotes/VIX reales, simula compras+ventas al target.
NO se ve afectado por active_portfolio.json (opera universe completo).
"""
from .base_track import BaseTrack

class PaperTrack(BaseTrack):
    NAME = "PAPER"
    def __init__(self, tickers, data_source, paper_broker):
        super().__init__(tickers, data_source, paper_broker)
        # todos los tickers reciben $1k (baseline)
        # sin filtros de star/obs
        # ledger_paper.csv separado
