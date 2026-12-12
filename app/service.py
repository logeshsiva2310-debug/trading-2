from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from decimal import Decimal
from typing import Any

from app.calculations import classify_big_trade
from app.config import Settings
from app.models import BookDelta, BookSnapshot, Candle, Trade
from app.orderbook import BookResyncRequired, OrderBook
from app.storage import Store

log = logging.getLogger("orderflow.service")


class LiveHub:
    def __init__(self, queue_size: int):
        self.queue_size = max(10, queue_size)
        self.clients: dict[asyncio.Queue, dict[str, Any]] = {}

    def subscribe(self, symbol: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=self.queue_size)
        self.clients[queue] = {"symbol": symbol, "drops": 0}
        return queue

    def unsubscribe(self, queue: asyncio.Queue):
        self.clients.pop(queue, None)

    def publish(self, symbol: str, payload: dict):
        for queue, meta in list(self.clients.items()):
            if meta["symbol"] != symbol:
                continue
            if queue.full():
                try:
                    queue.get_nowait()
                    meta["drops"] += 1
                except asyncio.QueueEmpty:
                    pass
            message = dict(payload)
            message["client_queue_drops"] = meta["drops"]
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                meta["drops"] += 1


class CandleBuilder:
    """Only finalizes complete one-minute bars observed continuously on WS."""
    def __init__(self, store: Store, exchange: str, symbol: str):
        self.store, self.exchange, self.symbol = store, exchange, symbol
        self.current: dict | None = None
        self.first_bucket_after_connect: int | None = None
        self.last_trade_ts: int | None = None

    @staticmethod
    def _bucket(ts: int) -> int:
        return (ts // 60000) * 60000

    def on_reconnect(self):
        # A disconnect makes any in-progress minute incomplete; wait for the next
        # minute boundary before claiming complete trade-side coverage again.
        self.current = None
        self.first_bucket_after_connect = None

    def on_trade(self, trade: Trade) -> Candle | None:
        bucket = self._bucket(trade.ts)
        if self.current is None:
            self.first_bucket_after_connect = bucket
            self.current = self._new_bucket(bucket, trade)
            self.last_trade_ts = trade.ts
            return None
        if bucket < self.current["start_ts"]:
            return None
        if bucket > self.current["start_ts"]:
            previous = self.current
            # The first bucket after each connect is incomplete; all subsequent
            # closed buckets are complete if the connection remained intact.
            closed = self._save(previous) if previous.get("complete") else None
            complete = self.first_bucket_after_connect is not None and bucket > self.first_bucket_after_connect
            self.current = self._new_bucket(bucket, trade, complete=complete)
            self.last_trade_ts = trade.ts
            return closed
        self.current["high"] = max(self.current["high"], trade.price)
        self.current["low"] = min(self.current["low"], trade.price)
        self.current["close"] = trade.price
        self.current["volume"] += trade.size
        if trade.takerSide == "Buy":
            self.current["buy_volume"] += trade.size
        else:
            self.current["sell_volume"] += trade.size
        self.last_trade_ts = trade.ts
        return None

    def _new_bucket(self, start: int, trade: Trade, complete: bool = False) -> dict:
        return {"exchange": self.exchange, "symbol": self.symbol, "timeframe": "1m", "start_ts": start,
                "open": trade.price, "high": trade.price, "low": trade.price, "close": trade.price,
                "volume": trade.size, "buy_volume": trade.size if trade.takerSide == "Buy" else Decimal(0),
                "sell_volume": trade.size if trade.takerSide == "Sell" else Decimal(0),
                "flow_complete": complete, "source": "websocket_trades", "complete": complete}

    def _save(self, c: dict) -> Candle:
        candle = Candle(c["exchange"], c["symbol"], c["timeframe"], c["start_ts"],
                        c["open"], c["high"], c["low"], c["close"], c["volume"],
                        c["buy_volume"], c["sell_volume"], bool(c["complete"]))
        self.store.upsert_candle({
            "exchange": candle.exchange, "symbol": candle.symbol, "timeframe": candle.timeframe,
            "start_ts": candle.start_ts, "open": candle.open, "high": candle.high,
            "low": candle.low, "close": candle.close, "volume": candle.volume,
            "buy_volume": candle.buy_volume, "sell_volume": candle.sell_volume,
            "flow_complete": candle.flow_complete, "source": "websocket_trades",
        })
        return candle

    def finalize_for_shutdown(self):
        # Do not promote a partial final candle to complete on shutdown.
        self.current = None


class MarketService:
    def __init__(self, settings: Settings, store: Store, adapter):
        self.settings = settings
        self.store = store
        self.adapter = adapter
        self.hub = LiveHub(settings.client_queue_size)
        self.instruments: dict[str, Any] = {}
        self.books: dict[str, OrderBook] = {}
        self.status: dict[str, dict] = {}
        self.tasks: list[asyncio.Task] = []
        self.thresholds = self.store.get_metadata("big_trade_thresholds", settings.tier_defaults)
        self._last_book_sample_sec: dict[str, int] = {}
        self._start_ms = int(time.time() * 1000)
        self._builders: dict[str, CandleBuilder] = {}

    async def start(self):
        self.tasks = [asyncio.create_task(self._run_symbol(s), name=f"feed-{s}") for s in self.settings.symbols]
        self.tasks.append(asyncio.create_task(self._retention_loop(), name="retention"))
        self.tasks.append(asyncio.create_task(self._book_sampling_loop(), name="book-sampler"))

    async def stop(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        close = getattr(self.adapter, "close", None)
        if close:
            await close()

    async def _retention_loop(self):
        while True:
            await asyncio.sleep(3600)
            result = self.store.retention()
            log.info("retention cleanup: %s", result)

    async def _book_sampling_loop(self):
        while True:
            await asyncio.sleep(1)
            now_ms = int(time.time() * 1000)
            sample_ts = (now_ms // 1000) * 1000
            for symbol, book in self.books.items():
                # Periodically surface silent trade/book streams even when neither
                # stream emits a new event to trigger a status update.
                fresh_status = self.stale_reason(symbol)
                old_status = self.status.get(symbol, {})
                if any(fresh_status.get(k) != old_status.get(k) for k in ("feed", "book", "reason")):
                    self.status[symbol] = fresh_status
                    self.hub.publish(symbol, {"type": "status", "status": fresh_status})
                if not book.synced or book.ts is None:
                    continue
                if now_ms - book.ts > self.settings.stale_after_seconds * 1000:
                    continue
                data = book.top(self.settings.orderbook_depth)
                if data.get("synced"):
                    self.store.add_book_sample("bybit", symbol, sample_ts, data["bids"], data["asks"])

    def _set_status(self, symbol: str, **values):
        prev = self.status.get(symbol, {})
        prev.update(values)
        prev["symbol"] = symbol
        prev["exchange"] = "bybit"
        prev.setdefault("feed", "NOT LIVE")
        prev.setdefault("book", "NOT SYNCED")
        prev["updated_at"] = int(time.time() * 1000)
        self.status[symbol] = prev
        self.hub.publish(symbol, {"type": "status", "status": prev})

    async def _seed_history(self, symbol: str):
        try:
            recent = await self.adapter.fetch_recent_trades(symbol, self.settings.recent_trade_limit)
            inserted = 0
            for trade in recent:
                inserted += int(self.store.add_trade(trade))
            log.info("seeded %d/%d recent genuine trades for %s", inserted, len(recent), symbol)
        except Exception as exc:
            log.warning("recent-trade seed unavailable for %s: %s", symbol, exc)
        try:
            klines = await self.adapter.fetch_klines(symbol, "1", self.settings.candle_seed_limit)
            for c in klines:
                self.store.upsert_candle({"exchange": "bybit", "symbol": symbol, "timeframe": "1m", **c})
            log.info("seeded %d OHLCV-only candles for %s", len(klines), symbol)
        except Exception as exc:
            log.warning("kline seed unavailable for %s: %s", symbol, exc)

    async def _run_symbol(self, symbol: str):
        backoff = self.settings.reconnect_min_seconds
        seeded = False
        builder = CandleBuilder(self.store, "bybit", symbol)
        self._builders[symbol] = builder
        self.books[symbol] = OrderBook(symbol)
        while True:
            try:
                self._set_status(symbol, feed="CONNECTING", reason="checking instrument metadata", last_error=None)
                instrument = await self.adapter.get_instrument(symbol)
                self.instruments[symbol] = instrument
                if (instrument.status != "Trading" or instrument.contract_type != "LinearPerpetual" or
                    instrument.quote_coin != "USDT" or instrument.settle_coin != "USDT"):
                    reason = (f"instrument not eligible: status={instrument.status}, contract={instrument.contract_type}, "
                              f"quote={instrument.quote_coin}, settle={instrument.settle_coin}")
                    self._set_status(symbol, feed="NOT LIVE", reason=reason, instrument_status=instrument.status,
                                     tick_size=str(instrument.tick_size), qty_step=str(instrument.qty_step),
                                     size_unit=instrument.size_unit)
                    return
                if not seeded:
                    await self._seed_history(symbol)
                    seeded = True
                builder.on_reconnect()
                self.books[symbol].invalidate("awaiting fresh WebSocket snapshot")
                self._set_status(symbol, feed="CONNECTING", reason="subscribing to Bybit public trades and order book",
                                 instrument_status=instrument.status, tick_size=str(instrument.tick_size),
                                 qty_step=str(instrument.qty_step), size_unit=instrument.size_unit,
                                 book="NOT SYNCED")
                async for event in self.adapter.stream(symbol):
                    now_ms = int(time.time() * 1000)
                    if isinstance(event, Trade):
                        inserted = self.store.add_trade(event)
                        if not inserted:
                            continue  # duplicate execution ID: stored/processed once
                        closed_candle = builder.on_trade(event)
                        if closed_candle is not None:
                            self.hub.publish(symbol, {"type": "candle", "candle": {
                                "exchange": closed_candle.exchange, "symbol": closed_candle.symbol,
                                "timeframe": closed_candle.timeframe, "start_ts": closed_candle.start_ts,
                                "open": str(closed_candle.open), "high": str(closed_candle.high),
                                "low": str(closed_candle.low), "close": str(closed_candle.close),
                                "volume": str(closed_candle.volume), "buy_volume": str(closed_candle.buy_volume),
                                "sell_volume": str(closed_candle.sell_volume),
                                "flow_complete": closed_candle.flow_complete,
                            }})
                        tier = classify_big_trade(event, self.thresholds)
                        self._set_status(symbol, feed="LIVE", reason=None, last_trade_ts=event.ts,
                                         feed_latency_ms=max(0, now_ms - event.ts))
                        self.hub.publish(symbol, {"type": "trade", "trade": self.trade_payload(event, tier)})
                    elif isinstance(event, BookSnapshot):
                        try:
                            self.books[symbol].apply_snapshot(event)
                        except BookResyncRequired:
                            raise
                        self._set_status(symbol, book="SYNCED", book_ts=event.ts, last_book_ts=event.ts,
                                         book_latency_ms=max(0, now_ms - event.ts), feed="LIVE")
                        self._publish_book(symbol)
                    elif isinstance(event, BookDelta):
                        try:
                            changed = self.books[symbol].apply_delta(event)
                        except BookResyncRequired:
                            self._set_status(symbol, book="NOT SYNCED", reason=self.books[symbol].reason)
                            raise
                        if changed:
                            self._set_status(symbol, book="SYNCED", book_ts=event.ts, last_book_ts=event.ts,
                                             book_latency_ms=max(0, now_ms - event.ts), feed="LIVE")
                            self._publish_book(symbol)
                    backoff = self.settings.reconnect_min_seconds
                self._set_status(symbol, feed="NOT LIVE", reason="WebSocket ended without close reason")
            except asyncio.CancelledError:
                builder.finalize_for_shutdown()
                raise
            except BookResyncRequired as exc:
                self.books[symbol].invalidate(str(exc))
                self._set_status(symbol, feed="RESYNCING", book="NOT SYNCED", reason=str(exc))
                builder.on_reconnect()
                log.warning("%s order book invalid; reconnecting for a fresh snapshot: %s", symbol, exc)
            except Exception as exc:
                reason = str(exc)
                self.books[symbol].invalidate("connection unavailable; awaiting snapshot")
                self._set_status(symbol, feed="NOT LIVE", book="NOT SYNCED", reason=reason,
                                 last_error=reason)
                log.warning("%s feed error: %s", symbol, exc)
            await asyncio.sleep(backoff)
            backoff = min(self.settings.reconnect_max_seconds, max(backoff * 2, self.settings.reconnect_min_seconds))

    def _publish_book(self, symbol: str):
        book = self.books[symbol]
        data = book.top(self.settings.orderbook_depth)
        self.hub.publish(symbol, {"type": "book", "book": data})

    @staticmethod
    def trade_payload(t: Trade, tier: str | None) -> dict:
        return {"exchange": t.exchange, "symbol": t.symbol, "id": t.id, "ts": t.ts,
                "price": str(t.price), "size": str(t.size), "takerSide": t.takerSide,
                "notional": str(t.notional), "tier": tier, "unit": "USDT"}

    def get_symbols(self) -> list[dict]:
        result = []
        for symbol in self.settings.symbols:
            inst = self.instruments.get(symbol)
            status = self.status.get(symbol, {"feed": "CONNECTING", "book": "NOT SYNCED", "reason": "metadata pending"})
            result.append({"symbol": symbol, "exchange": "bybit", "instrument": ({
                "status": inst.status, "contract_type": inst.contract_type,
                "base_coin": inst.base_coin, "quote_coin": inst.quote_coin, "settle_coin": inst.settle_coin,
                "tick_size": str(inst.tick_size), "qty_step": str(inst.qty_step), "size_unit": inst.size_unit,
            } if inst else None), "status": status})
        return result

    def update_thresholds(self, values: dict[str, str]) -> dict:
        from decimal import Decimal
        required = ("large", "very_large", "institutional")
        if set(values) != set(required):
            raise ValueError("threshold keys must be large, very_large, institutional")
        parsed = {k: Decimal(str(values[k])) for k in required}
        if any(v <= 0 for v in parsed.values()) or not (parsed["large"] < parsed["very_large"] < parsed["institutional"]):
            raise ValueError("thresholds must be positive and strictly increasing")
        self.thresholds = {k: str(v) for k, v in parsed.items()}
        self.store.set_metadata("big_trade_thresholds", self.thresholds)
        return self.thresholds

    def stale_reason(self, symbol: str) -> dict:
        status = dict(self.status.get(symbol, {}))
        now_ms = int(time.time() * 1000)
        threshold_ms = self.settings.stale_after_seconds * 1000
        reasons = []
        trade_ts = int(status["last_trade_ts"]) if status.get("last_trade_ts") else None
        book_ts = int(status["last_book_ts"]) if status.get("last_book_ts") else None
        if status.get("feed") in ("LIVE", "STALE"):
            if trade_ts is None:
                status["feed"] = "STALE"
                reasons.append("no public trade event received yet")
            elif now_ms - trade_ts > threshold_ms:
                status["feed"] = "STALE"
                reasons.append(f"public trade feed silent for more than {self.settings.stale_after_seconds}s")
            else:
                status["feed"] = "LIVE"
        if symbol in self.books and not self.books[symbol].synced:
            status["book"] = "NOT SYNCED"
            reasons.append(self.books[symbol].reason or "order book awaiting a valid snapshot")
        elif book_ts is None:
            status["book"] = "NOT SYNCED"
            reasons.append("no valid order-book snapshot received yet")
        elif now_ms - book_ts > threshold_ms:
            status["book"] = "STALE"
            reasons.append(f"order book silent for more than {self.settings.stale_after_seconds}s")
        if reasons and status.get("feed") not in ("CONNECTING", "RESYNCING", "NOT LIVE"):
            status["reason"] = "; ".join(dict.fromkeys(reasons))
        elif not reasons and status.get("feed") == "LIVE":
            status["reason"] = None
        return status
