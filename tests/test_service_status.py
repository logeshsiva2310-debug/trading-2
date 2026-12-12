from dataclasses import replace
from decimal import Decimal

from app.config import settings as default_settings
from app.models import BookSnapshot
from app.orderbook import OrderBook
from app.service import LiveHub, MarketService
from app.storage import Store


def test_live_hub_drops_oldest_and_reports_drop_count():
    hub = LiveHub(queue_size=10)
    queue = hub.subscribe("BTCUSDT")
    for n in range(12):
        hub.publish("BTCUSDT", {"type": "tick", "n": n})
    assert queue.qsize() == 10
    assert queue.get_nowait()["n"] == 2
    assert hub.clients[queue]["drops"] == 2


def test_stale_trade_and_order_book_streams_have_separate_reasons(tmp_path):
    now = 1_800_000_000_000
    cfg = replace(default_settings, database_path=str(tmp_path / "status.sqlite3"),
                  symbols=("BTCUSDT",), stale_after_seconds=8)
    store = Store(cfg.database_path, cfg.retention_days)
    service = MarketService(cfg, store, adapter=object())
    book = OrderBook("BTCUSDT")
    book.apply_snapshot(BookSnapshot("bybit", "BTCUSDT", now - 1000, 1,
                                     ((Decimal("100"), Decimal("2")),),
                                     ((Decimal("101"), Decimal("3")),)))
    service.books["BTCUSDT"] = book
    service.status["BTCUSDT"] = {
        "feed": "LIVE", "book": "SYNCED", "last_trade_ts": now - 10_000,
        "last_book_ts": now - 1000, "reason": None,
    }
    # Override wall clock only for the duration of this deterministic check.
    import app.service as service_module
    old_time = service_module.time.time
    service_module.time.time = lambda: now / 1000
    try:
        status = service.stale_reason("BTCUSDT")
    finally:
        service_module.time.time = old_time
        store.close()
    assert status["feed"] == "STALE"
    assert status["book"] == "SYNCED"
    assert "public trade feed silent" in status["reason"]


def test_stale_book_is_reported_even_when_trades_are_live(tmp_path):
    now = 1_800_000_000_000
    cfg = replace(default_settings, database_path=str(tmp_path / "book-status.sqlite3"),
                  symbols=("BTCUSDT",), stale_after_seconds=8)
    store = Store(cfg.database_path, cfg.retention_days)
    service = MarketService(cfg, store, adapter=object())
    book = OrderBook("BTCUSDT")
    book.apply_snapshot(BookSnapshot("bybit", "BTCUSDT", now - 20_000, 1,
                                     ((Decimal("100"), Decimal("2")),),
                                     ((Decimal("101"), Decimal("3")),)))
    service.books["BTCUSDT"] = book
    service.status["BTCUSDT"] = {
        "feed": "LIVE", "book": "SYNCED", "last_trade_ts": now - 1000,
        "last_book_ts": now - 20_000, "reason": None,
    }
    import app.service as service_module
    old_time = service_module.time.time
    service_module.time.time = lambda: now / 1000
    try:
        status = service.stale_reason("BTCUSDT")
    finally:
        service_module.time.time = old_time
        store.close()
    assert status["feed"] == "LIVE"
    assert status["book"] == "STALE"
    assert "order book silent" in status["reason"]
