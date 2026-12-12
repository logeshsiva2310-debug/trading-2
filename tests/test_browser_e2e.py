import asyncio
import os
import socket
import time
from dataclasses import replace
from pathlib import Path

import pytest
import uvicorn
from playwright.async_api import async_playwright

from app.adapters.bybit import BybitAdapter
from app.api import create_app
from app.config import settings as default_settings
from tests.fake_exchange import FakeExchangeServer


async def start_uvicorn(app):
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(('127.0.0.1', 0)); sock.listen(128); sock.setblocking(False)
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error', access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    for _ in range(300):
        if server.started:
            return server, task, port
        await asyncio.sleep(0.01)
    raise RuntimeError('platform server failed to start')


@pytest.mark.asyncio
async def test_real_served_dashboard_in_headless_chromium(tmp_path):
    fake = await FakeExchangeServer().start()
    cfg = replace(default_settings,
                  database_path=str(tmp_path / 'browser.sqlite3'),
                  symbols=('BTCUSDT',), default_symbol='BTCUSDT',
                  bybit_rest_url=fake.rest_url, bybit_ws_url=fake.ws_url,
                  heartbeat_seconds=20, orderbook_depth=50,
                  reconnect_min_seconds=0.05, reconnect_max_seconds=0.1,
                  stale_after_seconds=8, client_queue_size=100)
    adapter = BybitAdapter(cfg.bybit_rest_url, cfg.bybit_ws_url, cfg.heartbeat_seconds, cfg.orderbook_depth)
    app = create_app(cfg, adapter=adapter)
    server = task = None
    try:
        server, task, port = await start_uvicorn(app)
        deadline = asyncio.get_running_loop().time() + 8
        while asyncio.get_running_loop().time() < deadline:
            if fake.connections >= 3 and app.state.store.counts()['trades'] >= 8 and app.state.service.books['BTCUSDT'].synced:
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.2)

        chromium_path = os.getenv('CHROMIUM_PATH')
        async with async_playwright() as p:
            launch_options = {'headless': True, 'args': ['--no-sandbox', '--disable-dev-shm-usage']}
            if chromium_path:
                launch_options['executable_path'] = chromium_path
            elif Path('/usr/bin/chromium').exists():
                launch_options['executable_path'] = '/usr/bin/chromium'
            try:
                browser = await p.chromium.launch(**launch_options)
            except Exception as exc:
                pytest.skip(f"Headless Chromium unavailable ({chromium_path or 'Playwright default'}): {exc}")
            page = await browser.new_page(viewport={"width": 1480, "height": 1200}, device_scale_factor=1)
            errors = []
            page.on('pageerror', lambda exc: errors.append(f'pageerror: {exc}'))
            page.on('console', lambda msg: errors.append(f'console: {msg.text}') if msg.type == 'error' else None)
            try:
                await page.goto(f'http://127.0.0.1:{port}/', wait_until='networkidle')
            except Exception as exc:
                if 'ERR_BLOCKED_BY_ADMINISTRATOR' in str(exc):
                    pytest.skip(f'Chromium enterprise policy blocks local HTTP navigation: {exc}')
                raise
            await page.wait_for_function("document.querySelector('#recordedSince').textContent !== '—'", timeout=10000)
            await page.wait_for_function("document.querySelector('#pocValue').textContent !== '—'", timeout=10000)
            await page.wait_for_function("document.querySelector('#tapeRows .tier-mark') !== null", timeout=10000)
            await page.wait_for_function("document.querySelectorAll('#footprintGrid .foot-row').length > 1", timeout=10000)
            await page.wait_for_function("document.querySelector('#heatSampleCount').textContent !== '0 SAMPLES'", timeout=10000)

            assert await page.locator('#vahValue').inner_text() != '—'
            assert await page.locator('#valValue').inner_text() != '—'
            assert await page.locator('#pocValue').inner_text() != '—'
            assert await page.locator('#tapeRows tr').count() > 0
            assert await page.locator('#footprintGrid .foot-row').count() > 1

            canvas_pixels = await page.locator('#heatCanvas').evaluate("""(canvas) => {
              const ctx = canvas.getContext('2d');
              const w = Math.min(canvas.width, 500), h = Math.min(canvas.height, 300);
              const pixels = ctx.getImageData(0, 0, w, h).data;
              let drawn = 0;
              for (let i = 3; i < pixels.length; i += 4) if (pixels[i] > 0) drawn++;
              return drawn;
            }""")
            assert canvas_pixels > 0, 'heatmap canvas should contain drawn pixels'

            delta_check = await page.evaluate("""async () => {
              const [deltaRes, tradesRes] = await Promise.all([
                fetch('/api/history/delta?symbol=BTCUSDT&timeframe=1m&limit=300').then(r => r.json()),
                fetch('/api/history/trades?symbol=BTCUSDT&limit=100').then(r => r.json())
              ]);
              const latest = [...deltaRes.candles].reverse().find(x => x.flow_complete && x.delta !== null);
              if (!latest) return {ok:false, reason:'No complete candle'};
              const start = latest.start_ts, end = start + 60000;
              const independent = tradesRes.trades.filter(t => t.ts >= start && t.ts < end)
                .reduce((acc, t) => acc + (t.takerSide === 'Buy' ? Number(t.size) : -Number(t.size)), 0);
              const onScreen = Number(document.querySelector('#deltaValue').textContent.replace(/,/g, ''));
              return {ok: Math.abs(independent - Number(latest.delta)) < 1e-8 && Math.abs(onScreen - independent) < 1e-8,
                      independent, api: Number(latest.delta), onScreen, start};
            }""")
            assert delta_check['ok'], delta_check

            recorded_since_before = await page.locator('#recordedSince').inner_text()
            poc_before = await page.locator('#pocValue').inner_text()
            await page.screenshot(path=str(Path(__file__).resolve().parents[1] / 'artifacts' / 'dashboard.png'), full_page=True)
            await page.reload(wait_until='networkidle')
            await page.wait_for_function("document.querySelector('#recordedSince').textContent !== '—'", timeout=10000)
            assert await page.locator('#recordedSince').inner_text() == recorded_since_before
            assert await page.locator('#pocValue').inner_text() == poc_before
            assert await page.locator('#tapeRows tr').count() > 0
            assert not errors, '\n'.join(errors)
            await browser.close()
    finally:
        if server:
            server.should_exit = True
        if task:
            await asyncio.wait_for(task, timeout=5)
        await fake.stop()
