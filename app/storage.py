from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from decimal import Decimal

from app.models import Trade


class Store:
    def __init__(self, path: str, retention_days: int = 14):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.retention_days = max(1, retention_days)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self._schema()

    def _schema(self):
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS trades(
          exchange TEXT NOT NULL, symbol TEXT NOT NULL, trade_id TEXT NOT NULL,
          ts INTEGER NOT NULL, price TEXT NOT NULL, size TEXT NOT NULL,
          taker_side TEXT NOT NULL, notional TEXT NOT NULL,
          PRIMARY KEY(exchange, symbol, trade_id)
        );
        CREATE INDEX IF NOT EXISTS ix_trades_symbol_ts ON trades(exchange, symbol, ts);
        CREATE TABLE IF NOT EXISTS book_samples(
          id INTEGER PRIMARY KEY AUTOINCREMENT, exchange TEXT NOT NULL, symbol TEXT NOT NULL,
          ts INTEGER NOT NULL, bids_json TEXT NOT NULL, asks_json TEXT NOT NULL,
          UNIQUE(exchange, symbol, ts)
        );
        CREATE INDEX IF NOT EXISTS ix_book_symbol_ts ON book_samples(exchange, symbol, ts);
        CREATE TABLE IF NOT EXISTS candles(
          exchange TEXT NOT NULL, symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
          start_ts INTEGER NOT NULL, open TEXT NOT NULL, high TEXT NOT NULL,
          low TEXT NOT NULL, close TEXT NOT NULL, volume TEXT NOT NULL,
          buy_volume TEXT NOT NULL, sell_volume TEXT NOT NULL,
          flow_complete INTEGER NOT NULL, source TEXT NOT NULL,
          PRIMARY KEY(exchange, symbol, timeframe, start_ts)
        );
        CREATE INDEX IF NOT EXISTS ix_candles_symbol_ts ON candles(exchange, symbol, timeframe, start_ts);
        CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.db.commit()

    def close(self):
        with self.lock:
            self.db.close()

    def add_trade(self, t: Trade) -> bool:
        with self.lock:
            cur = self.db.execute("""INSERT OR IGNORE INTO trades
              (exchange,symbol,trade_id,ts,price,size,taker_side,notional)
              VALUES(?,?,?,?,?,?,?,?)""",
              (t.exchange, t.symbol, t.id, t.ts, str(t.price), str(t.size), t.takerSide, str(t.notional)))
            self.db.commit()
            return cur.rowcount == 1

    def get_trades(self, exchange: str, symbol: str, start: int | None = None,
                   end: int | None = None, limit: int = 5000) -> list[Trade]:
        clauses = ["exchange=?", "symbol=?"]
        args: list = [exchange, symbol]
        if start is not None:
            clauses.append("ts>=?"); args.append(start)
        if end is not None:
            clauses.append("ts<=?"); args.append(end)
        args.append(max(1, min(limit, 20000)))
        with self.lock:
            rows = self.db.execute(f"SELECT * FROM trades WHERE {' AND '.join(clauses)} ORDER BY ts DESC LIMIT ?", args).fetchall()
        return [Trade(r["exchange"], r["symbol"], r["trade_id"], r["ts"], Decimal(r["price"]),
                      Decimal(r["size"]), r["taker_side"]) for r in reversed(rows)]

    def get_trade_rows(self, exchange: str, symbol: str, limit: int = 200) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM trades WHERE exchange=? AND symbol=? ORDER BY ts DESC LIMIT ?",
                                   (exchange, symbol, min(2000, max(1, limit)))).fetchall()
        return [dict(r) for r in rows]

    def add_book_sample(self, exchange: str, symbol: str, ts: int,
                        bids: list, asks: list) -> bool:
        with self.lock:
            cur = self.db.execute("INSERT OR IGNORE INTO book_samples(exchange,symbol,ts,bids_json,asks_json) VALUES(?,?,?,?,?)",
                                  (exchange, symbol, ts, json.dumps(bids), json.dumps(asks)))
            self.db.commit()
            return cur.rowcount == 1

    def get_book_samples(self, exchange: str, symbol: str, since: int, limit: int = 10000) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM book_samples WHERE exchange=? AND symbol=? AND ts>=? ORDER BY ts ASC LIMIT ?",
                                   (exchange, symbol, since, min(50000, max(1, limit)))).fetchall()
        return [{"ts": r["ts"], "bids": json.loads(r["bids_json"]), "asks": json.loads(r["asks_json"])} for r in rows]

    def upsert_candle(self, c: dict):
        with self.lock:
            self.db.execute("""INSERT INTO candles(exchange,symbol,timeframe,start_ts,open,high,low,close,volume,
              buy_volume,sell_volume,flow_complete,source) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
              ON CONFLICT(exchange,symbol,timeframe,start_ts) DO UPDATE SET
              open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,volume=excluded.volume,
              buy_volume=excluded.buy_volume,sell_volume=excluded.sell_volume,
              flow_complete=excluded.flow_complete,source=excluded.source""",
              (c["exchange"], c["symbol"], c["timeframe"], c["start_ts"], str(c["open"]), str(c["high"]),
               str(c["low"]), str(c["close"]), str(c["volume"]), str(c.get("buy_volume", 0)),
               str(c.get("sell_volume", 0)), 1 if c.get("flow_complete") else 0, c.get("source", "trades")))
            self.db.commit()

    def get_candles(self, exchange: str, symbol: str, timeframe: str, limit: int = 500) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM candles WHERE exchange=? AND symbol=? AND timeframe=? ORDER BY start_ts DESC LIMIT ?",
                                   (exchange, symbol, timeframe, min(2000, max(1, limit)))).fetchall()
        return [dict(r) for r in reversed(rows)]

    def get_first_seen(self, exchange: str, symbol: str) -> int | None:
        with self.lock:
            row = self.db.execute("SELECT MIN(ts) AS v FROM trades WHERE exchange=? AND symbol=?",
                                  (exchange, symbol)).fetchone()
            book = self.db.execute("SELECT MIN(ts) AS v FROM book_samples WHERE exchange=? AND symbol=?",
                                   (exchange, symbol)).fetchone()
            candle = self.db.execute("SELECT MIN(start_ts) AS v FROM candles WHERE exchange=? AND symbol=?",
                                     (exchange, symbol)).fetchone()
        values = [r["v"] for r in (row, book, candle) if r and r["v"] is not None]
        return min(values) if values else None

    def set_metadata(self, key: str, value: dict):
        with self.lock:
            self.db.execute("INSERT INTO metadata(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, json.dumps(value)))
            self.db.commit()

    def get_metadata(self, key: str, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM metadata WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def retention(self, now_ms: int | None = None) -> dict:
        cutoff = (now_ms or int(time.time() * 1000)) - self.retention_days * 86400 * 1000
        with self.lock:
            trades = self.db.execute("DELETE FROM trades WHERE ts<?", (cutoff,)).rowcount
            books = self.db.execute("DELETE FROM book_samples WHERE ts<?", (cutoff,)).rowcount
            candles = self.db.execute("DELETE FROM candles WHERE start_ts<?", (cutoff,)).rowcount
            self.db.commit()
        return {"trades_deleted": trades, "book_samples_deleted": books, "candles_deleted": candles,
                "cutoff_ts": cutoff}

    def counts(self) -> dict:
        with self.lock:
            return {name: self.db.execute(f"SELECT COUNT(*) AS n FROM {name}").fetchone()["n"]
                    for name in ("trades", "book_samples", "candles")}
