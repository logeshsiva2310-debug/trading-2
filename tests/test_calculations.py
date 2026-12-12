from decimal import Decimal as D

import pytest

from app.adapters.bybit import BybitAdapter
from app.calculations import (aggregate_footprint, aggregate_profile, classify_big_trade,
                              delta_summary, heatmap_group, notional)
from app.models import Trade


def tr(trade_id, price, size, side, ts=60000):
    return Trade('bybit', 'BTCUSDT', trade_id, ts, D(str(price)), D(str(size)), side)


def test_exchange_taker_side_is_used_and_never_inferred():
    buy = BybitAdapter.parse_trade({'i': '1', 's': 'BTCUSDT', 'T': '123', 'p': '10', 'v': '2', 'S': 'Buy'}, 'BTCUSDT')
    sell = BybitAdapter.parse_trade({'i': '2', 's': 'BTCUSDT', 'T': '124', 'p': '10', 'v': '2', 'S': 'Sell'}, 'BTCUSDT')
    assert buy.takerSide == 'Buy' and sell.takerSide == 'Sell'
    with pytest.raises(ValueError, match='invalid exchange taker side'):
        BybitAdapter.parse_trade({'i': '3', 's': 'BTCUSDT', 'T': '125', 'p': '10', 'v': '2', 'S': ''}, 'BTCUSDT')


def test_notional_uses_exact_decimal_arithmetic():
    assert notional(D('123.45'), D('0.12')) == D('14.8140')
    t = tr('n1', '123.45', '0.12', 'Buy')
    assert t.notional == D('14.8140')


def test_delta_and_cvd_calculation():
    stats = delta_summary(D('12.5'), D('7.5'), D('100'))
    assert stats['delta'] == D('5.0')
    assert stats['delta_pct'] == D('25.0')
    assert stats['cvd'] == D('105.0')
    assert stats['buy_sell_ratio'] == D('12.5') / D('7.5')


def test_volume_profile_poc_vah_val_hand_computed():
    trades = [
        tr('a', '100', '5', 'Buy'), tr('b', '100', '1', 'Sell'),
        tr('c', '101', '1', 'Buy'), tr('d', '101', '1', 'Sell'),
        tr('e', '102', '2', 'Buy'), tr('f', '102', '8', 'Sell'),
        tr('g', '103', '7', 'Buy'), tr('h', '103', '3', 'Sell'),
    ]
    profile = aggregate_profile(trades, D('1'), 1, D('70'))
    assert profile['poc'] == '102'
    assert profile['vah'] == '103'
    assert profile['val'] == '102'
    row_102 = next(x for x in profile['rows'] if x['price'] == '102')
    assert row_102['buy'] == '2' and row_102['sell'] == '8' and row_102['delta'] == '-6'


def test_profile_rows_respect_tick_grouping():
    profile = aggregate_profile([tr('a', '100.1', '2', 'Buy'), tr('b', '100.8', '3', 'Sell')], D('0.1'), 5)
    assert len(profile['rows']) == 2
    assert all(D(x['price']) % D('0.5') == 0 for x in profile['rows'])


def test_footprint_bid_ask_and_diagonal_imbalance():
    trades = [tr('a', '100', '3', 'Sell'), tr('b', '101', '9', 'Buy'), tr('c', '101', '2', 'Sell')]
    result = aggregate_footprint(trades, D('1'), 60000, D('3'))
    assert len(result) == 1
    assert result[0]['poc'] == '101'
    assert result[0]['delta'] == '4'
    row101 = next(x for x in result[0]['rows'] if x['price'] == '101')
    assert row101['bid'] == '2' and row101['ask'] == '9'
    assert row101['buy_imbalance'] is True


def test_heatmap_grouping_and_percentile_normalisation():
    samples = [
        {'ts': 1000, 'bids': [['100.1', '10'], ['100.15', '20']], 'asks': [['101.1', '1000']]},
        {'ts': 2000, 'bids': [['100.3', '30']], 'asks': [['101.2', '40']]},
    ]
    result = heatmap_group(samples, 2, D('0.1'), D('97'))
    bid_cells = [x for x in result['cells'] if x['side'] == 'bids' and x['ts'] == 1000]
    assert len(bid_cells) == 1
    assert bid_cells[0]['qty'] == '30'
    assert D(result['normalizer_97']) == D('1000')
    assert all(D(x['intensity']) <= 1 for x in result['cells'])


def test_big_trade_tiers_use_configured_usdt_thresholds():
    t = tr('large', '1000', '100', 'Buy')
    assert classify_big_trade(t, {'large': '50000', 'very_large': '250000', 'institutional': '1000000'}) == 'large'
    bigger = tr('institutional', '10000', '200', 'Sell')
    assert classify_big_trade(bigger, {'large': '50000', 'very_large': '250000', 'institutional': '1000000'}) == 'institutional'
