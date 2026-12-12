from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _csv(value: str) -> tuple[str, ...]:
    return tuple(x.strip().upper() for x in value.split(",") if x.strip())


@dataclass(frozen=True)
class Settings:
    app_host: str = os.getenv("APP_HOST", "127.0.0.1")
    app_port: int = int(os.getenv("APP_PORT", "8000"))
    database_path: str = os.getenv("DATABASE_PATH", str(ROOT / "data" / "orderflow.sqlite3"))
    symbols: tuple[str, ...] = _csv(os.getenv("SYMBOLS", "XAUUSDT,BTCUSDT,ETHUSDT"))
    default_symbol: str = os.getenv("DEFAULT_SYMBOL", "XAUUSDT").upper()
    bybit_rest_url: str = os.getenv("BYBIT_REST_URL", "https://api.bybit.com")
    bybit_ws_url: str = os.getenv("BYBIT_WS_URL", "wss://stream.bybit.com/v5/public/linear")
    orderbook_depth: int = int(os.getenv("ORDERBOOK_DEPTH", "50"))
    heartbeat_seconds: int = int(os.getenv("HEARTBEAT_SECONDS", "20"))
    stale_after_seconds: int = int(os.getenv("STALE_AFTER_SECONDS", "8"))
    reconnect_min_seconds: float = float(os.getenv("RECONNECT_MIN_SECONDS", "1"))
    reconnect_max_seconds: float = float(os.getenv("RECONNECT_MAX_SECONDS", "30"))
    retention_days: int = int(os.getenv("RETENTION_DAYS", "14"))
    recent_trade_limit: int = int(os.getenv("RECENT_TRADE_LIMIT", "1000"))
    candle_seed_limit: int = int(os.getenv("CANDLE_SEED_LIMIT", "500"))
    client_queue_size: int = int(os.getenv("CLIENT_QUEUE_SIZE", "500"))
    big_trade_large: str = os.getenv("BIG_TRADE_LARGE_USDT", "50000")
    big_trade_very_large: str = os.getenv("BIG_TRADE_VERY_LARGE_USDT", "250000")
    big_trade_institutional: str = os.getenv("BIG_TRADE_INSTITUTIONAL_USDT", "1000000")
    log_level: str = os.getenv("LOG_LEVEL", "INFO")

    @property
    def tier_defaults(self) -> dict[str, str]:
        return {
            "large": self.big_trade_large,
            "very_large": self.big_trade_very_large,
            "institutional": self.big_trade_institutional,
        }


settings = Settings()
