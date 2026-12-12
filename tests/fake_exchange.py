from __future__ import annotations

import asyncio
import json
import socket
import time
from decimal import Decimal

import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect


class FakeExchangeServer:
    """Local REST + WebSocket exchange protocol fixture; never used by production config."""
    def __init__(self):
        self.app = FastAPI()
        self.connections = 0
        self.shutdown_event = asyncio.Event()
        self.server = None
        self.task = None
        self.port = None
        self._routes()

    def _routes(self):
        @self.app.get("/v5/market/instruments-info")
        async def instruments_info(category: str, symbol: str):
            if category != "linear" or symbol not in {"BTCUSDT", "XAUUSDT", "ETHUSDT"}:
                return {"retCode": 0, "retMsg": "OK", "result": {"list": []}}
            return {"retCode": 0, "retMsg": "OK", "result": {"list": [{
                "symbol": symbol, "contractType": "LinearPerpetual", "status": "Trading",
                "baseCoin": symbol.replace("USDT", ""), "quoteCoin": "USDT", "settleCoin": "USDT",
                "priceFilter": {"tickSize": "0.1"}, "lotSizeFilter": {"qtyStep": "0.001"},
            }]}}

        @self.app.get("/v5/market/recent-trade")
        async def recent_trade(category: str, symbol: str, limit: int = 1000):
            now = int(time.time() * 1000)
            return {"retCode": 0, "retMsg": "OK", "result": {"list": [{
                "i": "rest-seed", "s": symbol, "S": "Sell", "p": "999.9", "v": "1.25", "T": now - 360000,
            }]}}

        @self.app.get("/v5/market/kline")
        async def kline(category: str, symbol: str, interval: str = "1", limit: int = 500):
            now = int(time.time() * 1000)
            base = (now // 60000) * 60000
            rows = []
            for i in range(9, -1, -1):
                start = base - i * 60000
                rows.append([str(start), "998", "1004", "995", "1001", "120", "120120"])
            return {"retCode": 0, "retMsg": "OK", "result": {"list": rows}}

        @self.app.websocket("/v5/public/linear")
        async def websocket_feed(ws: WebSocket):
            await ws.accept()
            try:
                await ws.receive_text()  # subscribe request
                self.connections += 1
                connection_no = self.connections
                symbol = "BTCUSDT"
                now = int(time.time() * 1000)
                await ws.send_json({"topic": f"orderbook.50.{symbol}", "type": "snapshot", "ts": now,
                    "data": {"s": symbol, "u": 10 if connection_no == 1 else (20 if connection_no == 2 else 30),
                             "seq": 100, "b": [["999.8", "5"], ["999.7", "3"]],
                             "a": [["1000.2", "6"], ["1000.3", "4"]]}})
                if connection_no == 1:
                    await ws.send_json({"topic": f"publicTrade.{symbol}", "type": "snapshot", "ts": now,
                        "data": [{"T": now - 300000, "s": symbol, "S": "Buy", "v": "60", "p": "1000", "i": "gap-first"}]})
                    await ws.send_json({"topic": f"publicTrade.{symbol}", "type": "snapshot", "ts": now,
                        "data": [{"T": now - 300000, "s": symbol, "S": "Buy", "v": "60", "p": "1000", "i": "gap-first"}]})
                    await ws.send_json({"topic": f"orderbook.50.{symbol}", "type": "delta", "ts": now,
                        "data": {"s": symbol, "u": 11, "b": [["999.8", "7"]], "a": []}})
                    await ws.send_json({"topic": f"orderbook.50.{symbol}", "type": "delta", "ts": now,
                        "data": {"s": symbol, "u": 13, "b": [["999.8", "8"]], "a": []}})
                    await asyncio.sleep(0.05)
                    await ws.close(code=1011, reason="forced gap resynchronisation")
                    return
                if connection_no == 2:
                    await ws.send_text("{malformed-json")
                    # One genuine-looking deterministic test trade per minute. The test adapter
                    # timestamps are fixed relative to the test clock, not live market data.
                    sequence = [
                        ("t1", -5, "Buy", "60", "1000.0"),
                        ("t2", -4, "Sell", "30", "1001.0"),
                        ("t3", -3, "Buy", "50", "1002.0"),
                        ("t4", -2, "Sell", "80", "1001.0"),
                        ("t5", -1, "Buy", "60", "1003.0"),
                        ("t6", 0, "Sell", "25", "1002.0"),
                    ]
                    for trade_id, minute_offset, side, size, price in sequence:
                        ts = now + minute_offset * 60000
                        await ws.send_json({"topic": f"publicTrade.{symbol}", "type": "snapshot", "ts": now,
                            "data": [{"T": ts, "s": symbol, "S": side, "v": size, "p": price, "i": trade_id}]})
                        if trade_id == "t3":
                            # Duplicate execution ID must be processed only once.
                            await ws.send_json({"topic": f"publicTrade.{symbol}", "type": "snapshot", "ts": now,
                                "data": [{"T": ts, "s": symbol, "S": side, "v": size, "p": price, "i": trade_id}]})
                    await ws.send_json({"topic": f"orderbook.50.{symbol}", "type": "delta", "ts": now,
                        "data": {"s": symbol, "u": 21, "b": [["999.8", "10"]], "a": [["1000.2", "4"]]}})
                    await asyncio.sleep(0.1)
                    await ws.close(code=1012, reason="test disconnect")
                    return
                # Third connection demonstrates clean recovery after a disconnect and
                # leaves the valid book available while a browser test inspects it.
                await ws.send_json({"topic": f"publicTrade.{symbol}", "type": "snapshot", "ts": now,
                    "data": [{"T": now, "s": symbol, "S": "Buy", "v": "100", "p": "1004.0", "i": "t7"}]})
                while not self.shutdown_event.is_set():
                    await asyncio.sleep(0.1)
            except (WebSocketDisconnect, RuntimeError):
                return

    async def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0)); sock.listen(128); sock.setblocking(False)
        self.port = sock.getsockname()[1]
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error", access_log=False)
        self.server = uvicorn.Server(config)
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        for _ in range(200):
            if self.server.started:
                return self
            await asyncio.sleep(0.01)
        raise RuntimeError("fake exchange server failed to start")

    async def stop(self):
        self.shutdown_event.set()
        if self.server:
            self.server.should_exit = True
        if self.task:
            await asyncio.wait_for(self.task, timeout=5)

    @property
    def rest_url(self):
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_url(self):
        return f"ws://127.0.0.1:{self.port}/v5/public/linear"
