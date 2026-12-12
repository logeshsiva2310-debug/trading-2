#!/usr/bin/env python3
"""Read-only live Bybit verification. No keys and no order endpoints are used."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from decimal import Decimal
from pathlib import Path

import httpx
import websockets


def load_env_file(path: Path) -> None:
    """Read the project's optional .env without requiring python-dotenv."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


load_env_file(Path(__file__).resolve().parents[1] / ".env")
REST_URL = os.getenv("BYBIT_REST_URL", "https://api.bybit.com").rstrip("/")
WS_URL = os.getenv("BYBIT_WS_URL", "wss://stream.bybit.com/v5/public/linear")
HEARTBEAT = int(os.getenv("HEARTBEAT_SECONDS", "20"))
DEPTH = int(os.getenv("ORDERBOOK_DEPTH", "50"))


def emit(symbol: str, check: str, passed: bool, reason: str):
    label = "PASS" if passed else "FAIL"
    print(f"[{label}] {symbol} | {check} | {reason}")


async def verify_symbol(symbol: str, timeout: float):
    results = {}
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "orderflow-exchange-verifier/1.0"}) as client:
        try:
            response = await client.get(f"{REST_URL}/v5/market/instruments-info",
                                        params={"category": "linear", "symbol": symbol})
            response.raise_for_status()
            data = response.json()
            if data.get("retCode") != 0:
                raise RuntimeError(f"Bybit retCode={data.get('retCode')}: {data.get('retMsg')}")
            entries = data.get("result", {}).get("list", [])
            entry = next((x for x in entries if x.get("symbol") == symbol), None)
            if not entry:
                emit(symbol, "symbol exists", False, "symbol absent from category=linear instruments-info")
                return False
            emit(symbol, "symbol exists", True, f"returned by category=linear; contractType={entry.get('contractType')}")
            results["exists"] = True
            tradable = entry.get("status") == "Trading" and entry.get("contractType") == "LinearPerpetual" and entry.get("quoteCoin") == "USDT" and entry.get("settleCoin") == "USDT"
            emit(symbol, "Trading USDT linear perpetual", tradable,
                 f"status={entry.get('status')}, contractType={entry.get('contractType')}, quote={entry.get('quoteCoin')}, settle={entry.get('settleCoin')}")
            results["trading"] = tradable
            tick = entry.get("priceFilter", {}).get("tickSize")
            qty = entry.get("lotSizeFilter", {}).get("qtyStep")
            try:
                valid_steps = Decimal(tick) > 0 and Decimal(qty) > 0
            except Exception:
                valid_steps = False
            emit(symbol, "tickSize / qtyStep", valid_steps, f"tickSize={tick!r}, qtyStep={qty!r}")
            results["steps"] = valid_steps
            base = entry.get("baseCoin")
            emit(symbol, "trade size unit", bool(base),
                 f"Bybit USDT-contract candle-volume docs specify base-coin units; instrument baseCoin={base!r}. No ounce/lot multiplier is assumed.")
            results["unit"] = bool(base)
        except Exception as exc:
            emit(symbol, "REST reachability / instrument info", False, f"{type(exc).__name__}: {exc}")
            return False

    book_synced = False
    snapshot_seen = False
    delta_seen = False
    trade_seen = False
    book_reason = "no valid snapshot received before timeout"
    trade_reason = "no public trade received before timeout"
    last_update = None
    bids, asks = {}, {}
    malformed = 0

    async def heartbeat(ws):
        while True:
            await asyncio.sleep(HEARTBEAT)
            await ws.send(json.dumps({"op": "ping"}))

    try:
        async with websockets.connect(WS_URL, ping_interval=None, open_timeout=10, close_timeout=3,
                                      max_queue=10000) as ws:
            await ws.send(json.dumps({"op": "subscribe", "args": [
                f"publicTrade.{symbol}", f"orderbook.{DEPTH}.{symbol}"
            ]}))
            beat = asyncio.create_task(heartbeat(ws))
            deadline = time.monotonic() + timeout
            try:
                while time.monotonic() < deadline and not (book_synced and trade_seen):
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=max(0.1, min(2, deadline - time.monotonic())))
                    except asyncio.TimeoutError:
                        continue
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        malformed += 1
                        continue
                    topic = msg.get("topic", "")
                    if topic.startswith("publicTrade."):
                        for tr in msg.get("data", []):
                            if tr.get("s") == symbol and tr.get("S") in ("Buy", "Sell") and tr.get("i") and tr.get("p") and tr.get("v"):
                                trade_seen = True
                                trade_reason = f"trade id={tr.get('i')}; taker side={tr.get('S')}; price={tr.get('p')}; size={tr.get('v')}"
                                break
                    elif topic.startswith("orderbook."):
                        data = msg.get("data") or {}
                        kind = msg.get("type")
                        try:
                            update = int(data["u"])
                            bnew = {Decimal(p): Decimal(q) for p, q in data.get("b", [])}
                            anew = {Decimal(p): Decimal(q) for p, q in data.get("a", [])}
                            if any(q < 0 for q in list(bnew.values()) + list(anew.values())):
                                raise ValueError("negative book quantity")
                            if kind == "snapshot":
                                bids = {p: q for p, q in bnew.items() if q > 0}
                                asks = {p: q for p, q in anew.items() if q > 0}
                                last_update = update
                                snapshot_seen = True
                                delta_seen = False
                                book_synced = False
                            elif kind == "delta" and last_update is not None:
                                if update <= last_update:
                                    continue
                                if update != last_update + 1:
                                    raise ValueError(f"update gap expected {last_update + 1}, received {update}")
                                for p, q in bnew.items():
                                    if q == 0: bids.pop(p, None)
                                    else: bids[p] = q
                                for p, q in anew.items():
                                    if q == 0: asks.pop(p, None)
                                    else: asks[p] = q
                                last_update = update
                                delta_seen = True
                            if bids and asks and max(bids) < min(asks):
                                book_synced = snapshot_seen and delta_seen
                                book_reason = (f"valid snapshot + sequential delta; update_id={last_update}; "
                                               f"best bid={max(bids)} < best ask={min(asks)}") if book_synced else "valid snapshot; waiting for sequential delta"
                            else:
                                book_synced = False
                                snapshot_seen = False
                                delta_seen = False
                                last_update = None
                                bids, asks = {}, {}
                                book_reason = "book empty or crossed; awaiting a fresh snapshot"
                        except Exception as exc:
                            book_synced = False
                            book_reason = str(exc)
                            # Wait for a future snapshot; this check is not a trading connection.
                            if "gap" in book_reason:
                                snapshot_seen = False; delta_seen = False
                                last_update = None; bids, asks = {}, {}
            finally:
                beat.cancel()
                try: await beat
                except asyncio.CancelledError: pass
        emit(symbol, "public WebSocket trade feed", trade_seen, trade_reason)
        emit(symbol, "order-book synchronisation", book_synced, book_reason)
        emit(symbol, "malformed WebSocket messages", True, f"ignored {malformed}; no fabricated records")
        results["trade"] = trade_seen
        results["book"] = book_synced
        return all(results.get(x, False) for x in ("exists", "trading", "steps", "unit", "trade", "book"))
    except Exception as exc:
        emit(symbol, "public WebSocket reachability", False, f"{type(exc).__name__}: {exc}")
        return False


async def main():
    parser = argparse.ArgumentParser(description="Verify Bybit public market-data availability (read-only)")
    parser.add_argument("--symbol", action="append", help="Symbol to verify; repeatable")
    parser.add_argument("--timeout", type=float, default=20, help="Maximum WebSocket wait per symbol")
    args = parser.parse_args()
    symbols = args.symbol or [x.strip().upper() for x in os.getenv("SYMBOLS", "XAUUSDT,BTCUSDT,ETHUSDT").split(",") if x.strip()]
    all_ok = True
    for symbol in symbols:
        ok = await verify_symbol(symbol, args.timeout)
        all_ok = all_ok and ok
    print("\nOVERALL:", "PASS" if all_ok else "FAIL / INCOMPLETE")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
