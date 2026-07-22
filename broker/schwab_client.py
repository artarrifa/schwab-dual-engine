#!/usr/bin/env python3
"""Cliente REST → localhost:8000 (quotes) + localhost:8080 (orders).
Compatible con schwabV7/broker/schwab_client.py (mismo contrato)."""
import time
from dataclasses import dataclass
from typing import Dict, Optional
import aiohttp
from configs import global_config as G

@dataclass
class Quote:
    symbol: str; last: float; bid: float; ask: float; ts: float

class SchwabClient:
    def __init__(self):
        self.quotes_url = G.QUOTES_API_URL
        self.orders_url = G.ORDERS_API_URL
        self._session = None
    async def _sess(self):
        if not self._session or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session
    async def get_quote(self, symbol):
        try:
            s = await self._sess()
            async with s.get(f"{self.quotes_url}/quotes/{symbol}", timeout=2) as r:
                if r.status == 200:
                    d = await r.json()
                    return Quote(symbol=d.get("symbol", symbol),
                                 last=float(d.get("last") or 0),
                                 bid=float(d.get("bid") or 0),
                                 ask=float(d.get("ask") or 0),
                                 ts=time.time())
        except Exception: pass
        return None
    async def get_vix(self):
        try:
            s = await self._sess()
            async with s.get(f"{self.orders_url}/vix", timeout=3) as r:
                if r.status == 200:
                    d = await r.json()
                    return float(d.get("value") or d.get("vix") or 0), time.time()
        except Exception: pass
        return None, None
    async def get_available_cash(self):
        try:
            s = await self._sess()
            async with s.get(f"{self.orders_url}/positions", timeout=30) as r:
                if r.status == 200:
                    d = await r.json()
                    return float(d.get("securitiesAccount", {})
                                  .get("currentBalances", {})
                                  .get("cashAvailableForWithdrawal", 0))
        except Exception: pass
        return 0.0
    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()
