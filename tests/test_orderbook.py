from decimal import Decimal as D
import pytest

from app.models import BookDelta, BookSnapshot
from app.orderbook import BookResyncRequired, OrderBook


def snapshot(u=10, bids=((D('100'), D('5')), (D('99'), D('3'))), asks=((D('101'), D('4')), (D('102'), D('2')))):
    return BookSnapshot('bybit', 'BTCUSDT', 1000, u, tuple(bids), tuple(asks))


def delta(u, bids=(), asks=()):
    return BookDelta('bybit', 'BTCUSDT', 2000, u, tuple(bids), tuple(asks))


def test_snapshot_resets_book_and_sets_sync_state():
    book = OrderBook('BTCUSDT')
    book.apply_snapshot(snapshot())
    assert book.synced and book.update_id == 10
    book.apply_snapshot(snapshot(20, bids=((D('98'), D('7')),), asks=((D('103'), D('8')) ,)))
    assert book.update_id == 20
    assert book.bids == {D('98'): D('7')}
    assert book.asks == {D('103'): D('8')}


def test_delta_is_absolute_and_zero_deletes():
    book = OrderBook('BTCUSDT'); book.apply_snapshot(snapshot())
    book.apply_delta(delta(11, bids=((D('100'), D('2')),), asks=((D('102'), D('0')),)))
    assert book.bids[D('100')] == D('2')
    assert D('102') not in book.asks
    assert D('101') in book.asks


def test_stale_update_id_is_ignored():
    book = OrderBook('BTCUSDT'); book.apply_snapshot(snapshot())
    changed = book.apply_delta(delta(10, bids=((D('100'), D('999')),)))
    assert changed is False
    assert book.bids[D('100')] == D('5')
    assert book.update_id == 10


def test_update_gap_invalidates_book_for_resubscription():
    book = OrderBook('BTCUSDT'); book.apply_snapshot(snapshot())
    with pytest.raises(BookResyncRequired, match='update gap'):
        book.apply_delta(delta(12, bids=((D('100'), D('2')),)))
    assert not book.synced
    assert 'expected 11' in book.reason


def test_crossed_snapshot_is_rejected():
    book = OrderBook('BTCUSDT')
    with pytest.raises(BookResyncRequired, match='crossed'):
        book.apply_snapshot(snapshot(10, bids=((D('102'), D('2')),), asks=((D('101'), D('3')),)))
    assert not book.synced


def test_crossed_delta_is_rejected_without_committing_invalid_levels():
    book = OrderBook('BTCUSDT'); book.apply_snapshot(snapshot())
    old_bids = book.bids.copy()
    with pytest.raises(BookResyncRequired, match='crossed'):
        book.apply_delta(delta(11, bids=((D('101'), D('4')),)))
    assert book.bids == old_bids
    assert not book.synced


def test_reconnect_invalidates_book():
    book = OrderBook('BTCUSDT'); book.apply_snapshot(snapshot())
    book.invalidate('socket closed')
    assert not book.synced
    assert book.top()['reason'] == 'socket closed'
