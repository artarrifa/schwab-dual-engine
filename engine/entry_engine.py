#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
schwabV7/engine/entry_engine.py
Entry decision — mirrors the calibrated backtest.

Given a tick buffer (last N price/bid/ask/vol samples), config, and current
state, decides whether to BUY at this instant. Returns (should_buy, reason)
where reason is a diagnostic string for the ledger.

Uses the same 6-filter physical rules + z-score dip detector + regime +
overextension filter as the calibrator. Signal candidates come from
the strategy_module attached to the ticker's config (sol_amd.engine_amd,
sol_gev.engine_gev, ...).

Cooldown, N_LEVELS grid and cash checks live in per_symbol_loop — this
module only says "the strategy fires" or not.
"""

import importlib
import sys
from pathlib import Path
import numpy as np

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


class EntryEngine:
    def __init__(self, cfg):
        self.cfg = cfg
        # sol_<ticker> uses flat imports (import at_funciones_xxx). Add its
        # folder to sys.path so those resolve when we load its engine module.
        module_path = cfg.engine_module           # e.g. sol_amd.engine_amd
        pkg = module_path.split(".", 1)[0]
        pkg_dir = str(_REPO_ROOT / pkg)
        if pkg_dir not in sys.path:
            sys.path.insert(0, pkg_dir)
        # The submodule name (engine_amd) is now importable directly
        submod = module_path.split(".", 1)[1] if "." in module_path else module_path
        self.engine = importlib.import_module(submod)
        # Thresholds recomputed nightly via retrain job; cached here per symbol
        self._thresholds = None
        self._mask = None

    def load_thresholds(self, thresholds: dict, mask: tuple):
        """Called by orchestrator after nightly recalibration."""
        self._thresholds = thresholds
        self._mask = mask

    def should_buy(self, prices: np.ndarray, cvd: np.ndarray, vol: np.ndarray,
                   now_idx: int) -> tuple[bool, str]:
        """
        prices/cvd/vol are 1-D arrays of the last N seconds ending at now_idx.
        Returns (True/False, reason string).
        """
        if self._thresholds is None or self._mask is None:
            return False, "not_calibrated"

        # (1) Check if we're at a z-score dip candidate
        window = 180
        if now_idx < window:
            return False, "warmup"
        recent = prices[-window:]
        z = (prices[-1] - recent.mean()) / (recent.std() + 1e-9)
        if z > -1.5:
            return False, f"no_dip_z={z:.2f}"

        # (2) Regime filter — 5-session drift
        rl = self.cfg.regime_lookback_s
        if now_idx >= rl:
            drift = (prices[-1] - prices[-rl]) / prices[-rl]
            if drift <= -self.cfg.regime_max_drop_pct:
                return False, f"regime_bad_{drift*100:.2f}%"

        # (3) Overextension filter — buy only if below recent peak
        if self.cfg.overext_lookback_s > 0 and now_idx >= self.cfg.overext_lookback_s:
            recent_max = float(prices[-self.cfg.overext_lookback_s:].max())
            if prices[-1] >= recent_max * (1 - self.cfg.overext_min_drop_pct):
                return False, f"overext"

        # (4) 6-physics filter using calibrated engine's feature extraction
        try:
            feats = self.engine.features_at(prices, cvd, vol, len(prices) - 1)
        except Exception as e:
            return False, f"feat_err:{e}"
        if feats is None:
            return False, "no_features"

        # Build a 1-row DataFrame-lite for rule_pass compatibility
        import pandas as pd
        df = pd.DataFrame([feats])
        try:
            ok_arr = self.engine.rule_pass(df, self._thresholds, self._mask)
        except Exception as e:
            return False, f"rule_err:{e}"
        if not bool(ok_arr[0]):
            return False, "rules_fail"

        return True, "BUY_SIGNAL"
