from decimal import Decimal as D

from app.models import Trade
from app.storage import Store


def test_persistence_wal_and_retention(tmp_path):
    path = str(tmp_path / 'flow.sqlite3')
    now = 2_000_000_000_000
    store = Store(path, retention_days=1)
    old = Trade('bybit', 'BTCUSDT', 'old', now - 3 * 86400 * 1000, D('100'), D('1'), 'Buy')
    recent = Trade('bybit', 'BTCUSDT', 'recent', now - 1000, D('101'), D('2'), 'Sell')
    assert store.add_trade(old) is True
    assert store.add_trade(recent) is True
    assert store.add_trade(recent) is False
    store.add_book_sample('bybit', 'BTCUSDT', now - 1000, [['100', '2']], [['101', '3']])
    store.upsert_candle({'exchange': 'bybit', 'symbol': 'BTCUSDT', 'timeframe': '1m', 'start_ts': now - 60000,
                         'open': '100', 'high': '102', 'low': '99', 'close': '101', 'volume': '5',
                         'buy_volume': '2', 'sell_volume': '3', 'flow_complete': True, 'source': 'test'})
    assert store.counts() == {'trades': 2, 'book_samples': 1, 'candles': 1}
    store.close()

    reopened = Store(path, retention_days=1)
    assert reopened.counts() == {'trades': 2, 'book_samples': 1, 'candles': 1}
    result = reopened.retention(now)
    assert result['trades_deleted'] == 1
    assert reopened.counts()['trades'] == 1
    assert reopened.get_trade_rows('bybit', 'BTCUSDT')[0]['trade_id'] == 'recent'
    reopened.close()
