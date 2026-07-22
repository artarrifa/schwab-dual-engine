#!/usr/bin/env python3
"""PaperBroker — quotes reales via SchwabClient, fills 100% simulados.
Nunca hace POST /order al broker real. Compatible con PaperLiveBroker de V7."""
import time
class PaperBroker:
    def __init__(self, data_client):
        self._client = data_client
        self._next_id = 1
        self.orders_log = []
    async def get_quote(self, s): return await self._client.get_quote(s) if self._client else None
    async def get_vix(self):      return await self._client.get_vix()      if self._client else (18.0, time.time())
    async def get_available_cash(self):
        if self._client: return await self._client.get_available_cash()
        from configs import global_config as G
        return G.TOTAL_BUDGET
    async def place_limit_buy(self, symbol, qty, limit_price):
        oid = self._next_id; self._next_id += 1
        rec = {"order_id": oid, "symbol": symbol, "side": "BUY", "qty": qty,
               "limit_price": limit_price, "fill_price": limit_price,
               "status": "FILLED", "ts": time.time(), "theoretical": True}
        self.orders_log.append(rec); return rec
    async def place_limit_sell(self, symbol, qty, limit_price):
        oid = self._next_id; self._next_id += 1
        q = await self.get_quote(symbol)
        status = "FILLED" if (q and q.bid >= limit_price) else "OPEN"
        fill_price = limit_price if status == "FILLED" else None
        rec = {"order_id": oid, "symbol": symbol, "side": "SELL", "qty": qty,
               "limit_price": limit_price, "fill_price": fill_price,
               "status": status, "ts": time.time(), "theoretical": True}
        self.orders_log.append(rec); return rec
