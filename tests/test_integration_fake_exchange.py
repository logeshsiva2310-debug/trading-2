import asyncio
from dataclasses import replace

import httpx
import pytest

from app.adapters.bybit import BybitAdapter
from app.api import create_app
from app.config import settings as default_settings
from tests.fake_exchange import FakeExchangeServer


@pytest.mark.asyncio
async def test_real_backend_against_local_fake_rest_and_websocket(tmp_path):
    fake = await FakeExchangeServer().start()
    cfg = replace(default_settings,
                  database_path=str(tmp_path / 'integration.sqlite3'),
                  symbols=('BTCUSDT',), default_symbol='BTCUSDT',
                  bybit_rest_url=fake.rest_url, bybit_ws_url=fake.ws_url,
                  heartbeat_seconds=20, orderbook_depth=50,
                  reconnect_min_seconds=0.05, reconnect_max_seconds=0.1,
                  stale_after_seconds=8, client_queue_size=50)
    adapter = BybitAdapter(cfg.bybit_rest_url, cfg.bybit_ws_url, cfg.heartbeat_seconds, cfg.orderbook_depth)
    app = create_app(cfg, adapter=adapter)
    try:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url='http://test') as client:
                deadline = asyncio.get_running_loop().time() + 6
                while asyncio.get_running_loop().time() < deadline:
                    if fake.connections >= 3 and app.state.store.counts()['trades'] >= 8:
                        break
                    await asyncio.sleep(0.05)
                await asyncio.sleep(1.1)  # allow the one-second book sampler to persist samples

                assert fake.connections >= 3, 'gap and disconnect should trigger reconnects'
                assert adapter.malformed_messages >= 1, 'malformed WebSocket frame should be ignored and counted'
                assert app.state.service.books['BTCUSDT'].synced is True
                assert app.state.service.books['BTCUSDT'].update_id == 30

                trades = app.state.store.get_trades('bybit', 'BTCUSDT', limit=100)
                ids = [t.id for t in trades]
                assert ids.count('gap-first') == 1, 'duplicate execution ID must be stored once'
                assert ids.count('t3') == 1, 'duplicate live trade must be stored once'
                assert 'rest-seed' in ids
                assert app.state.store.counts()['book_samples'] >= 1

                candles = app.state.store.get_candles('bybit', 'BTCUSDT', '1m', 100)
                assert sum(bool(c['flow_complete']) for c in candles) >= 3

                health = (await client.get('/api/health')).json()
                assert health['ok'] is True
                assert health['symbols']['BTCUSDT']['book'] == 'SYNCED'
                profile = (await client.get('/api/history/profile?symbol=BTCUSDT&range=session&row_ticks=1')).json()
                assert profile['trade_count'] >= 5
                assert profile['poc'] is not None and profile['vah'] is not None and profile['val'] is not None
                footprint = (await client.get('/api/history/footprint?symbol=BTCUSDT&timeframe=1m&limit=30')).json()
                assert footprint['footprints']
                heat = (await client.get('/api/history/heatmap?symbol=BTCUSDT&lookback_minutes=30')).json()
                assert heat['sample_count'] >= 1
                delta = (await client.get('/api/history/delta?symbol=BTCUSDT&timeframe=1m&limit=100')).json()
                assert any(row['flow_complete'] for row in delta['candles'])
    finally:
        await fake.stop()
