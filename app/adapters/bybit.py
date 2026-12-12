from __future__ import annotations

import asyncio
import json
import logging
from decimal import Decimal
from typing import AsyncIterator

import httpx
import websockets

from app.models import BookDelta, BookSnapshot, Instrument, Trade

log = logging.getLogger("orderflow.bybit")


class ExchangeAPIError(RuntimeError):
    pass


class RegionBlocked(ExchangeAPIError):
    pass


class BybitAdapter:
    name = "bybit"

    def __init__(self, rest_url: str, ws_url: str, heartbeat_seconds: int = 20,
                 orderbook_depth: int = 50, http_timeout: float = 12):
        self.rest_url = rest_url.rstrip("/")
        self.ws_url = ws_url
        self.heartbeat_seconds = heartbeat_seconds
        self.orderbook_depth = orderbook_depth
        self.http_timeout = http_timeout
        self.client = httpx.AsyncClient(timeout=http_timeout, headers={"User-Agent": "local-orderflow-readonly/1.0"})
        self.malformed_messages = 0

    async def close(self):
        await self.client.aclose()

    async def _get(self, path: str, params: dict) -> dict:
        try:
            response = await self.client.get(f"{self.rest_url}{path}", params=params)
        except httpx.RequestError as exc:
            raise ExchangeAPIError(f"REST network error: {exc}") from exc
        if response.status_code in (403, 451):
            raise RegionBlocked(f"region/IP blocked by HTTP {response.status_code}: {response.text[:200]}")
        if response.status_code >= 400:
            raise ExchangeAPIError(f"REST HTTP {response.status_code}: {response.text[:200]}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ExchangeAPIError("REST returned malformed JSON") from exc
        if payload.get("retCode") != 0:
            raise ExchangeAPIError(f"Bybit retCode={payload.get('retCode')}: {payload.get('retMsg')}")
        return payload.get("result", {})

    async def get_instrument(self, symbol: str) -> Instrument:
        result = await self._get("/v5/market/instruments-info", {"category": "linear", "symbol": symbol})
        matches = result.get("list", [])
        if not matches:
            raise ExchangeAPIError(f"symbol {symbol} not returned by category=linear instruments-info")
        item = matches[0]
        base = item.get("baseCoin", "")
        quote = item.get("quoteCoin", "")
        return Instrument(
            symbol=item["symbol"], status=item.get("status", "unknown"),
            contract_type=item.get("contractType", "unknown"), base_coin=base,
            quote_coin=quote, settle_coin=item.get("settleCoin", ""),
            tick_size=Decimal(item["priceFilter"]["tickSize"]),
            qty_step=Decimal(item["lotSizeFilter"]["qtyStep"]),
            # Bybit documents USDT/USDC contract kline volume in base-coin units.
            # This label deliberately does not infer an ounce/lot multiplier.
            size_unit=f"base coin units ({base})" if base else "exchange quantity units",
        )

    @staticmethod
    def parse_trade(item: dict, symbol: str, exchange: str = "bybit") -> Trade:
        side = item.get("S")
        if side not in ("Buy", "Sell"):
            raise ValueError(f"invalid exchange taker side: {side!r}")
        trade_id = item.get("i")
        if trade_id is None:
            raise ValueError("trade missing exchange trade id i")
        return Trade(exchange, item.get("s", symbol), str(trade_id), int(item["T"]),
                     Decimal(item["p"]), Decimal(item["v"]), side)

    @staticmethod
    def _levels(rows: list) -> tuple[tuple[Decimal, Decimal], ...]:
        return tuple((Decimal(str(r[0])), Decimal(str(r[1]))) for r in rows)

    async def fetch_recent_trades(self, symbol: str, limit: int = 1000) -> list[Trade]:
        result = await self._get("/v5/market/recent-trade", {
            "category": "linear", "symbol": symbol, "limit": min(1000, max(1, limit))
        })
        values = []
        for item in result.get("list", []):
            try:
                values.append(self.parse_trade(item, symbol))
            except (KeyError, ValueError, ArithmeticError) as exc:
                log.warning("Skipping malformed REST trade for %s: %s", symbol, exc)
        return values

    async def fetch_klines(self, symbol: str, interval: str = "1", limit: int = 500) -> list[dict]:
        result = await self._get("/v5/market/kline", {
            "category": "linear", "symbol": symbol, "interval": interval,
            "limit": min(1000, max(1, limit)),
        })
        rows = []
        for raw in result.get("list", []):
            # Bybit returns [start, open, high, low, close, base-volume, quote-turnover].
            rows.append({"start_ts": int(raw[0]), "open": Decimal(raw[1]), "high": Decimal(raw[2]),
                         "low": Decimal(raw[3]), "close": Decimal(raw[4]), "volume": Decimal(raw[5]),
                         "buy_volume": Decimal(0), "sell_volume": Decimal(0), "flow_complete": False,
                         "source": "rest_ohlcv_only"})
        return rows

    async def _heartbeat(self, ws):
        while True:
            await asyncio.sleep(self.heartbeat_seconds)
            await ws.send(json.dumps({"op": "ping"}))

    async def stream(self, symbol: str) -> AsyncIterator[Trade | BookSnapshot | BookDelta]:
        topics = [f"publicTrade.{symbol}", f"orderbook.{self.orderbook_depth}.{symbol}"]
        async with websockets.connect(
            self.ws_url, ping_interval=None, close_timeout=5, max_queue=10000,
            open_timeout=self.http_timeout,
        ) as ws:
            await ws.send(json.dumps({"op": "subscribe", "args": topics}))
            heartbeat = asyncio.create_task(self._heartbeat(ws))
            try:
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except (json.JSONDecodeError, TypeError):
                        self.malformed_messages += 1
                        log.warning("Ignoring malformed WebSocket JSON for %s", symbol)
                        continue
                    topic = msg.get("topic", "")
                    if topic.startswith("publicTrade."):
                        for item in msg.get("data", []):
                            try:
                                yield self.parse_trade(item, symbol)
                            except (KeyError, ValueError, ArithmeticError) as exc:
                                log.warning("Ignoring malformed trade for %s: %s", symbol, exc)
                    elif topic.startswith("orderbook."):
                        data = msg.get("data") or {}
                        try:
                            event_type = msg.get("type")
                            common = {
                                "exchange": self.name, "symbol": data.get("s", symbol),
                                "ts": int(msg.get("ts", 0)), "update_id": int(data["u"]),
                            }
                            bids, asks = self._levels(data.get("b", [])), self._levels(data.get("a", []))
                            if event_type == "snapshot":
                                yield BookSnapshot(**common, bids=bids, asks=asks)
                            elif event_type == "delta":
                                yield BookDelta(**common, bids=bids, asks=asks)
                        except (KeyError, ValueError, TypeError, ArithmeticError) as exc:
                            self.malformed_messages += 1
                            log.warning("Ignoring malformed orderbook message for %s: %s", symbol, exc)
            finally:
                heartbeat.cancel()
                try:
                    await heartbeat
                except asyncio.CancelledError:
                    pass
