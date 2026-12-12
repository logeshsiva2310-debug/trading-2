from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.adapters.bybit import BybitAdapter
from app.calculations import aggregate_footprint, aggregate_profile, delta_summary, heatmap_group
from app.config import ROOT, Settings, settings as default_settings
from app.service import MarketService
from app.storage import Store

log = logging.getLogger("orderflow.api")

TIMEFRAMES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}


class ThresholdBody(BaseModel):
    large: str
    very_large: str
    institutional: str


def _candle_rows(store: Store, symbol: str, timeframe: str, limit: int) -> list[dict]:
    if timeframe == "1m":
        rows = store.get_candles("bybit", symbol, "1m", limit)
    else:
        base = store.get_candles("bybit", symbol, "1m", min(2000, limit * TIMEFRAMES[timeframe] + 5))
        mins = TIMEFRAMES[timeframe]
        grouped: dict[int, list[dict]] = {}
        span_ms = mins * 60000
        for row in base:
            bucket = (int(row["start_ts"]) // span_ms) * span_ms
            grouped.setdefault(bucket, []).append(row)
        rows = []
        for start, items in sorted(grouped.items()):
            items.sort(key=lambda x: x["start_ts"])
            complete = len(items) == mins and all(bool(x["flow_complete"]) for x in items)
            rows.append({
                "exchange": "bybit", "symbol": symbol, "timeframe": timeframe, "start_ts": start,
                "open": items[0]["open"], "high": str(max(Decimal(x["high"]) for x in items)),
                "low": str(min(Decimal(x["low"]) for x in items)), "close": items[-1]["close"],
                "volume": str(sum((Decimal(x["volume"]) for x in items), Decimal(0))),
                "buy_volume": str(sum((Decimal(x["buy_volume"]) for x in items), Decimal(0))) if complete else None,
                "sell_volume": str(sum((Decimal(x["sell_volume"]) for x in items), Decimal(0))) if complete else None,
                "flow_complete": complete,
            })
        rows = rows[-limit:]
    running_cvd = Decimal(0)
    running_day = None
    output = []
    for row in rows:
        item = dict(row)
        ts = int(item["start_ts"])
        utc_day = datetime.fromtimestamp(ts / 1000, timezone.utc).date().isoformat()
        if utc_day != running_day:
            running_day, running_cvd = utc_day, Decimal(0)
        if item.get("flow_complete"):
            buy = Decimal(str(item["buy_volume"]))
            sell = Decimal(str(item["sell_volume"]))
            stats = delta_summary(buy, sell, running_cvd)
            running_cvd = stats["cvd"]
            item.update({k: str(v) for k, v in stats.items()})
            item["delta"] = str(buy - sell)
        else:
            item.update({"buy": None, "sell": None, "total": None, "delta": None,
                         "delta_pct": None, "buy_sell_ratio": None, "cvd": None})
        output.append(item)
    return output


def create_app(config: Settings | None = None, adapter=None, store: Store | None = None) -> FastAPI:
    cfg = config or default_settings
    db = store or Store(cfg.database_path, cfg.retention_days)
    exchange_adapter = adapter or BybitAdapter(cfg.bybit_rest_url, cfg.bybit_ws_url,
                                                cfg.heartbeat_seconds, cfg.orderbook_depth)
    service = MarketService(cfg, db, exchange_adapter)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO),
                            format="%(asctime)s %(levelname)s %(name)s %(message)s")
        await service.start()
        app.state.service = service
        app.state.store = db
        yield
        await service.stop()
        db.close()

    app = FastAPI(title="Read-only Order Flow", version="1.0.0", lifespan=lifespan)
    app.state.service = service
    app.state.store = db
    static_dir = ROOT / "static"
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    def valid_symbol(symbol: str):
        symbol = symbol.upper()
        if symbol not in cfg.symbols:
            raise HTTPException(404, f"Unsupported symbol {symbol}; configured symbols: {', '.join(cfg.symbols)}")
        return symbol

    @app.get("/")
    async def home():
        return FileResponse(static_dir / "index.html")

    @app.get("/api/health")
    async def health():
        statuses = {s: service.stale_reason(s) for s in cfg.symbols}
        return {"ok": True, "exchange": "bybit", "read_only": True,
                "database": db.counts(), "retention_days": cfg.retention_days,
                "symbols": statuses, "connected_clients": len(service.hub.clients),
                "queue_capacity": cfg.client_queue_size, "timestamp": int(time.time() * 1000)}

    @app.get("/api/symbols")
    async def symbols():
        values = service.get_symbols()
        for item in values:
            item["status"] = service.stale_reason(item["symbol"])
        return {"symbols": values, "default_symbol": cfg.default_symbol}

    @app.get("/api/config")
    async def get_config():
        return {"thresholds": service.thresholds, "symbols": list(cfg.symbols),
                "default_symbol": cfg.default_symbol, "orderbook_depth": cfg.orderbook_depth,
                "retention_days": cfg.retention_days, "stale_after_seconds": cfg.stale_after_seconds,
                "exchange": "bybit", "read_only": True}

    @app.put("/api/config/tiers")
    async def put_tiers(body: ThresholdBody):
        try:
            values = service.update_thresholds(body.model_dump())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"thresholds": values}

    @app.get("/api/history/candles")
    async def history_candles(symbol: str = "XAUUSDT", timeframe: str = "1m", limit: int = 300):
        symbol = valid_symbol(symbol)
        timeframe = timeframe.lower()
        if timeframe not in TIMEFRAMES:
            raise HTTPException(422, "timeframe must be 1m, 5m, 15m, or 1h")
        values = _candle_rows(db, symbol, timeframe, min(1000, max(1, limit)))
        return {"exchange": "bybit", "symbol": symbol, "timeframe": timeframe, "candles": values,
                "recorded_since": db.get_first_seen("bybit", symbol)}

    @app.get("/api/history/trades")
    async def history_trades(symbol: str = "XAUUSDT", limit: int = 200,
                             big_only: bool = False, tier: str | None = None):
        symbol = valid_symbol(symbol)
        rows = db.get_trade_rows("bybit", symbol, min(2000, max(1, limit)))
        out = []
        for row in rows:
            notional = Decimal(row["notional"])
            from app.models import Trade
            trade = Trade("bybit", symbol, row["trade_id"], row["ts"], Decimal(row["price"]),
                          Decimal(row["size"]), row["taker_side"])
            from app.calculations import classify_big_trade
            mark = classify_big_trade(trade, service.thresholds)
            if big_only and not mark:
                continue
            if tier and mark != tier:
                continue
            out.append({"exchange": "bybit", "symbol": symbol, "id": row["trade_id"], "ts": row["ts"],
                        "price": row["price"], "size": row["size"], "takerSide": row["taker_side"],
                        "notional": str(notional), "tier": mark, "unit": "USDT"})
        return {"exchange": "bybit", "symbol": symbol, "trades": out,
                "thresholds": service.thresholds, "recorded_since": db.get_first_seen("bybit", symbol)}

    @app.get("/api/history/profile")
    async def history_profile(symbol: str = "XAUUSDT", range: str = "visible",
                              start: int | None = None, end: int | None = None,
                              row_ticks: int = 1, timeframe: str = "1m"):
        symbol = valid_symbol(symbol)
        now = int(time.time() * 1000)
        if range == "session":
            dt = datetime.now(timezone.utc)
            start = int(datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc).timestamp() * 1000)
            end = now
        elif range == "custom":
            if start is None or end is None or start > end:
                raise HTTPException(422, "custom range requires valid start and end timestamps in milliseconds")
        elif range == "visible":
            if start is None or end is None:
                duration = TIMEFRAMES.get(timeframe, 1) * 60 * 1000 * 100
                start, end = now - duration, now
        else:
            raise HTTPException(422, "range must be visible, session, or custom")
        instrument = service.instruments.get(symbol)
        tick = instrument.tick_size if instrument else Decimal("0.01")
        trades = db.get_trades("bybit", symbol, start, end, 20000)
        result = aggregate_profile(trades, tick, min(500, max(1, row_ticks)))
        return {"exchange": "bybit", "symbol": symbol, "range": range, "start": start, "end": end,
                "trade_count": len(trades), "recorded_since": db.get_first_seen("bybit", symbol), **result}

    @app.get("/api/history/delta")
    async def history_delta(symbol: str = "XAUUSDT", timeframe: str = "1m", limit: int = 300):
        symbol = valid_symbol(symbol)
        if timeframe not in TIMEFRAMES:
            raise HTTPException(422, "timeframe must be 1m, 5m, 15m, or 1h")
        rows = _candle_rows(db, symbol, timeframe, min(1000, max(1, limit)))
        return {"exchange": "bybit", "symbol": symbol, "timeframe": timeframe,
                "candles": [{k: row.get(k) for k in ("start_ts", "buy", "sell", "total", "delta", "delta_pct",
                                                       "buy_sell_ratio", "cvd", "flow_complete")} for row in rows],
                "cvd_reset": "UTC calendar day", "recorded_since": db.get_first_seen("bybit", symbol)}

    @app.get("/api/history/footprint")
    async def history_footprint(symbol: str = "XAUUSDT", timeframe: str = "1m", limit: int = 60,
                                imbalance_ratio: str = "3", row_ticks: int = 1):
        symbol = valid_symbol(symbol)
        if timeframe not in TIMEFRAMES:
            raise HTTPException(422, "timeframe must be 1m, 5m, 15m, or 1h")
        mins = TIMEFRAMES[timeframe]
        end = int(time.time() * 1000)
        start = end - min(500, max(1, limit)) * mins * 60000
        trades = db.get_trades("bybit", symbol, start, end, 20000)
        instrument = service.instruments.get(symbol)
        tick = instrument.tick_size if instrument else Decimal("0.01")
        try:
            ratio = Decimal(imbalance_ratio)
        except Exception as exc:
            raise HTTPException(422, "imbalance_ratio must be a decimal") from exc
        if ratio <= 1:
            raise HTTPException(422, "imbalance_ratio must be > 1")
        values = aggregate_footprint(trades, tick, mins * 60000, ratio, min(500, max(1, row_ticks)))
        return {"exchange": "bybit", "symbol": symbol, "timeframe": timeframe,
                "imbalance_ratio": str(ratio), "footprints": values[-limit:], "trade_count": len(trades),
                "recorded_since": db.get_first_seen("bybit", symbol)}

    @app.get("/api/history/heatmap")
    async def history_heatmap(symbol: str = "XAUUSDT", lookback_minutes: int = 60,
                              group_ticks: int = 1, percentile: int = 97):
        symbol = valid_symbol(symbol)
        since = int(time.time() * 1000) - min(1440, max(1, lookback_minutes)) * 60000
        all_samples = db.get_book_samples("bybit", symbol, since, 50000)
        # The database keeps every 1-second sample. The chart response is time-downsampled
        # to a bounded number of columns so 24-hour views remain practical in a browser.
        max_render_samples = 800
        if len(all_samples) > max_render_samples:
            stride = (len(all_samples) + max_render_samples - 1) // max_render_samples
            samples = [all_samples[min(i + stride, len(all_samples)) - 1]
                       for i in range(0, len(all_samples), stride)]
        else:
            samples = all_samples
        instrument = service.instruments.get(symbol)
        tick = instrument.tick_size if instrument else Decimal("0.01")
        data = heatmap_group(samples, min(100, max(1, group_ticks)), tick, Decimal(min(100, max(1, percentile))))
        data["stored_sample_count"] = len(all_samples)
        return {"exchange": "bybit", "symbol": symbol, "lookback_minutes": lookback_minutes,
                "recorded_since": db.get_first_seen("bybit", symbol), **data}

    @app.websocket("/ws")
    async def live_socket(ws: WebSocket, symbol: str = Query("XAUUSDT")):
        symbol = symbol.upper()
        if symbol not in cfg.symbols:
            await ws.close(code=1008, reason="unsupported symbol")
            return
        await ws.accept()
        queue = service.hub.subscribe(symbol)
        try:
            await ws.send_json({"type": "status", "status": service.stale_reason(symbol)})
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), timeout=10)
                    await ws.send_json(message)
                except asyncio.TimeoutError:
                    await ws.send_json({"type": "heartbeat", "ts": int(time.time() * 1000),
                                        "client_queue_drops": service.hub.clients.get(queue, {}).get("drops", 0)})
        except WebSocketDisconnect:
            pass
        finally:
            service.hub.unsubscribe(queue)

    return app


app = create_app()
