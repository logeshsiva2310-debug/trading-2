# Read-only Order-Flow Analysis Platform

A local Python 3.11+ / FastAPI application for **Bybit V5 USDT linear perpetuals**. It has exactly five analysis modules: big-trade indication, enhanced volume profile, delta volume, liquidity heatmap, and footprint. It does not place orders, connect to user accounts, require API keys, or include iceberg, spoofing, absorption, sweep, reversal, or alert detection.

> **Important live-market limitation:** The default symbol is `XAUUSDT`, but the application verifies instrument status and metadata from Bybit at startup. If a symbol is absent, is not `Trading`, or is not a USDT linear perpetual, that symbol remains **NOT LIVE**. The application will not substitute another market or fabricate data. The build environment used to prepare this ZIP could not resolve/reach Bybit's public API, so the exact live `Trading` status, `tickSize`, and `qtyStep` for XAUUSDT/BTCUSDT/ETHUSDT have not been independently verified here. Run `scripts/verify_exchange.py` from your machine before relying on a live feed.

## 1. Exchange-documentation verification checklist

Documentation was reviewed before implementation. Documentation support is not the same as a successful live-market test.

| Item | What the official documentation says / what was verified | Build-environment result |
|---|---|---|
| `XAUUSDT` symbol | Bybit's Dec 1, 2026 USDT perpetual contract-size announcement includes `XAUUSDT`. | Listing evidence found; current `status == Trading` not live-checked. |
| `BTCUSDT`, `ETHUSDT` | Linear instruments are discoverable through `/v5/market/instruments-info`. | Current status not live-checked. |
| Trading status | Instrument metadata exposes `status`; this app requires `Trading`, `LinearPerpetual`, `quoteCoin=USDT`, and `settleCoin=USDT`. | Runtime check implemented; live values unavailable here. |
| Tick size / quantity step | Instrument metadata exposes `priceFilter.tickSize` and `lotSizeFilter.qtyStep`. | Parsing implemented; exact live values unavailable here. |
| Public trade topic | `publicTrade.{symbol}`. | Confirmed from docs; live subscription not reachable here. |
| Order-book topic | `orderbook.{depth}.{symbol}`. App default is depth `50`. | Confirmed from docs; live subscription not reachable here. |
| Available public order-book depths | WebSocket linear supports `1`, `50`, `200`, and `1000` levels. Push intervals: 1 (10 ms), 50 (20 ms), 200 (100 ms), 1000 (200 ms). REST `/v5/market/orderbook` supports linear/inverse contract snapshots up to 1000 levels. | `ORDERBOOK_DEPTH` is configurable; this app uses the WebSocket feed, not REST polling. |
| Trade fields | `T` timestamp in ms, `s` symbol, `S` taker side, `v` size, `p` price, `i` trade ID. | Parser uses these exact fields. |
| Side meaning | `S=Buy` means buyer-initiated/taker buy; `S=Sell` means seller-initiated/taker sell. | No side is guessed from candle direction or price movement. |
| Book fields / semantics | Snapshot and delta messages carry price/quantity levels and update ID `u`; delta quantities are absolute values, `0` removes a level, snapshot replaces the book. | Implemented; stale IDs ignored; detected gaps or crossed books invalidate the book and force a fresh subscription/snapshot. |
| Heartbeat | Public V5 WebSocket application heartbeat uses `{"op":"ping"}`; Bybit recommends a 20-second interval. | Implemented with configurable `HEARTBEAT_SECONDS` (default 20). |
| REST rate limits | Bybit documents a default IP limit of 600 requests in a 5-second window. Per-endpoint/UID limits are also returned in `X-Bapi-Limit*` headers. | Calls are limited to startup instrument metadata, recent trades and Klines; the app does not poll REST for every tick. |
| WebSocket connection limits | Bybit documents no more than 500 connection attempts in 5 minutes and market-data connection limits per IP/product category. | One market-data connection is used per configured symbol; reconnects use exponential backoff. |
| Maximum connection age | No explicit maximum age for this public JSON market-data connection was established in the reviewed docs. | No invented timed-rotation value is used; the app reconnects after disconnects/errors or invalid-book resync. |
| Trade size unit | Bybit's V5 Kline documentation specifies base-coin volume for USDT/USDC contracts; instrument info provides base/quote/settle coins and quantity step. | UI labels the size as base-coin units (for example `XAU`), not ounces or lots. No unverified contract multiplier is applied. Notional is exact `price × size` and labelled USDT for a USDT-quoted linear contract. |
| “Biqute” | No identifiable official exchange public API documentation for an exchange named “Biqute” was found. | Not implemented. No guessed endpoints and no silent substitution with a similarly named exchange. Bybit only. |

Official references:

- [Bybit V5 public trades](https://bybit-exchange.github.io/docs/v5/websocket/public/trade)
- [Bybit V5 public order book](https://bybit-exchange.github.io/docs/v5/websocket/public/orderbook)
- [Bybit V5 instrument information](https://bybit-exchange.github.io/docs/v5/market/instrument)
- [Bybit V5 WebSocket connection and heartbeat](https://bybit-exchange.github.io/docs/v5/ws/connect)
- [Bybit V5 REST order book](https://bybit-exchange.github.io/docs/v5/market/orderbook)
- [Bybit V5 Kline](https://bybit-exchange.github.io/docs/v5/market/kline)
- [Bybit rate limits](https://bybit-exchange.github.io/docs/v5/rate-limit)
- [Bybit Dec 1, 2026 USDT perpetual contract-size notice](https://announcements.bybit.com/en/article/changes-of-max-order-size-for-usdt-perpetual-contracts-dec-2-2026--artdef70cff1b01/?category=latest_bybit_news)

### What could not be verified from the build environment

The build container had no working DNS/network route to `api.bybit.com` (`Temporary failure in name resolution`). Running `python scripts/verify_exchange.py --symbol XAUUSDT --timeout 3` here printed `[FAIL] REST reachability / instrument info` with that DNS error and `OVERALL: FAIL / INCOMPLETE`. Therefore it could not fetch the live instrument-info payload or connect to the real WebSocket. In particular, it did **not** verify current `Trading` status, exact tick size/quantity step, actual current live trade messages, or the real order-book sequence. That is why the separate real-exchange verifier is included below.

## 2. Exactly five features

1. **Big trade indication** — aggressive-buy bubbles in green and aggressive-sell bubbles in red, sized by USDT notional, with notional labels and a live tape. Large / very large / institutional tier defaults are server-side settings and persist in SQLite.
2. **Enhanced volume profile** — per-price buy/sell volume and delta, POC, 70% value area (VAH/VAL), HVN/LVN marking, visible/session/custom time range, and configurable price-row size in ticks.
3. **Delta volume** — buy volume, sell volume, candle delta, delta %, buy/sell ratio, and cumulative delta (CVD) reset by UTC session day.
4. **Liquidity heatmap** — recorded bid/ask book depth by time, configurable palette and bid/ask colours, intensity, contrast, opacity, minimum quantity, price grouping and lookback. Intensity is normalised against the approximately 97th percentile. The database retains 1-second book samples; the REST/render payload may downsample to 800 samples for browser performance.
5. **Order-flow footprint** — per-candle price rows with bid × ask trade volume, configurable diagonal imbalance (default 3:1), per-candle POC and delta, candle/footprint display toggle, and 1m/5m/15m/1h timeframes. A zoom hint is shown when the footprint density is too high.

The frontend is static HTML/CSS/JavaScript served by FastAPI. `static/charting.js` is a self-contained local Canvas charting module with candle, bubble, delta, heatmap and footprint renderers. There are no CDN references, Node.js, npm, or build step.

## 3. Data-integrity rules and limitations

- The backend is authoritative for market data, order-book state, calculations and persistence. The frontend renders API/WebSocket results only.
- All prices, sizes, notionals, volume-profile rows and order-book quantities are calculated with Python `Decimal`.
- Taker side is taken only from Bybit's documented `S` field. Unknown/malformed sides are rejected.
- A book snapshot replaces the full in-memory book. A delta sets absolute level quantities; zero deletes a level. Stale update IDs are ignored. Update gaps, crossed books or invalid snapshots clear the book and cause a reconnect/resnapshot. Invalid book levels are not sent to the browser or heatmap store.
- `notional = price × size`. The unit is shown as USDT quote notional; trade size is labelled using the instrument's base coin. This code does not assume a gold ounce, futures lot, or contract multiplier.
- No exchange histories are invented. The app seeds genuine recent public trades and OHLCV candles. Bybit Klines do **not** include maker/taker buy/sell volume; seeded OHLCV candles therefore have `flow_complete=false` and are excluded from delta/footprint math. Delta and footprint become available only for complete, continuously recorded WebSocket trade-side coverage.
- Historical public order-book snapshots are not supplied by the Kline endpoint. The heatmap starts recording only after a valid live WebSocket book snapshot is received.
- Each exchange is labelled explicitly. Since only Bybit is implemented, no combined exchange view exists.
- `recorded since` is derived from the earliest retained candle/trade/book sample in SQLite. Retention cleanup can move this timestamp forward.
- A silent public trade stream and a silent/stale book are surfaced separately. Region/IP blocks, HTTP/API errors, disconnects and unsynchronised books are shown as NOT LIVE/STALE with a reason. Latency is displayed when exchange timestamps are available.

## 4. Run with one command

Requires Python **3.11 or later**. No API key or account is required. The machine must be able to reach Bybit's public market-data endpoints in its region.

### Windows (PowerShell)

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python run.py
```

Then open <http://localhost:8000> in your browser. If PowerShell blocks venv activation, use Command Prompt instead:

```bat
py -3.11 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
copy .env.example .env
python run.py
```

### macOS

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
python run.py
```

Open <http://localhost:8000> (or run `open http://localhost:8000` in another terminal).

### Linux

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
python run.py
```

Open <http://localhost:8000> (or run `xdg-open http://localhost:8000` in another terminal).

To stop the server, press `Ctrl+C` in the terminal. The default SQLite database is `data/orderflow.sqlite3` (WAL mode). It is created automatically. The `.env` file is optional; environment variables override its values.

## 5. Verify the real exchange from your own machine

After installing dependencies and activating the virtual environment, run:

```bash
python scripts/verify_exchange.py
```

To check just the default gold symbol:

```bash
python scripts/verify_exchange.py --symbol XAUUSDT
```

To check multiple explicit symbols and wait up to 30 seconds for each WebSocket feed:

```bash
python scripts/verify_exchange.py --symbol XAUUSDT --symbol BTCUSDT --symbol ETHUSDT --timeout 30
```

The script prints `PASS` / `FAIL` and a reason for REST reachability, symbol existence, tradable USDT linear status, `tickSize`, `qtyStep`, documented size-unit interpretation, public trade WebSocket receipt (including returned taker side), and a valid uncrossed order-book snapshot/delta state. Exit code `0` means every required check passed; exit code `1` means at least one failed or could not be verified. It uses no credentials and no order endpoints.

The script sends the documented application ping every `HEARTBEAT_SECONDS` (default 20). To use a Bybit regional public endpoint, set `BYBIT_REST_URL` and `BYBIT_WS_URL` in `.env` to the official endpoint for your region. Do not use an undocumented proxy or endpoint.

## 6. Tests

Run the full test suite:

```bash
python -m pytest -q
```

Backend unit tests cover:

- Book snapshots, absolute deltas, zero-size removals, stale IDs, update gaps, crossed books and invalidation before reconnect.
- Strict exchange-side parsing and exact decimal notional.
- Buy-minus-sell delta, CVD, ratio and delta percentage.
- Volume-profile POC / VAH / VAL against hand-calculated expected values and price grouping.
- Footprint bid/ask aggregation, candle POC, candle delta and diagonal imbalance.
- Heatmap price grouping and percentile intensity normalisation.
- SQLite WAL persistence, duplicate handling and retention.

The fake-exchange integration test starts a local REST + WebSocket exchange emulator and exercises the real adapter/backend path with a gap, snapshot resync, disconnect/reconnect, malformed JSON, duplicate trades, and persistence/history endpoints. Fake data exists **only** inside tests and is never used as a production fallback.

### Browser test

The Playwright browser test starts the real FastAPI-served page with the local fake exchange. It checks console/page errors, a non-empty heatmap canvas, footprint numbers, POC/VAH/VAL, big-trade bubbles/tape, an independent buy-minus-sell calculation against the UI delta, history surviving page reload, and writes `artifacts/dashboard.png` on success.

Install Playwright Chromium once:

```bash
python -m playwright install chromium
```

On Linux, missing OS packages can be installed by:

```bash
python -m playwright install --with-deps chromium
```

When using a system-installed Chromium instead of Playwright's browser, set `CHROMIUM_PATH` to its full path before running tests. For example, PowerShell: `$env:CHROMIUM_PATH='C:\path\to\chrome.exe'`; macOS/Linux: `export CHROMIUM_PATH=/path/to/chromium`.

## 7. Configuration

Copy `.env.example` to `.env` and edit values as needed. The key settings are:

| Variable | Default | Purpose |
|---|---|---|
| `SYMBOLS` | `XAUUSDT,BTCUSDT,ETHUSDT` | Allowed symbols, each checked against live instrument metadata. |
| `DEFAULT_SYMBOL` | `XAUUSDT` | Initial selected market. |
| `ORDERBOOK_DEPTH` | `50` | Public order-book depth; Bybit documented linear depths: 1, 50, 200, 1000. |
| `HEARTBEAT_SECONDS` | `20` | Bybit app ping interval. |
| `STALE_AFTER_SECONDS` | `8` | Age after which a silent trade/book feed is flagged. |
| `RETENTION_DAYS` | `14` | Retention window for trades, book samples and candles. |
| `CLIENT_QUEUE_SIZE` | `500` | Max pending live messages per browser client; oldest item is dropped when full and drop count is reported. |
| `BIG_TRADE_LARGE_USDT` | `50000` | Lower notional boundary for large trades. |
| `BIG_TRADE_VERY_LARGE_USDT` | `250000` | Lower boundary for very large trades. |
| `BIG_TRADE_INSTITUTIONAL_USDT` | `1000000` | Lower boundary for institutional trades. |
| `DATABASE_PATH` | `data/orderflow.sqlite3` | SQLite storage path. |

Tier thresholds must be positive and strictly increasing. They can be adjusted in the dashboard and are persisted server-side in the SQLite metadata table.

## 8. REST and WebSocket API

- `GET /api/health` — feed status, database counts, retention and client queue details.
- `GET /api/symbols` — instrument metadata and live status.
- `GET /api/config` — configured symbols, depth, retention and thresholds.
- `PUT /api/config/tiers` — update the three USDT big-trade thresholds.
- `GET /api/history/candles?symbol=XAUUSDT&timeframe=1m&limit=300`
- `GET /api/history/trades?symbol=XAUUSDT&limit=200`
- `GET /api/history/profile?symbol=XAUUSDT&range=visible&row_ticks=1`
- `GET /api/history/delta?symbol=XAUUSDT&timeframe=1m&limit=300`
- `GET /api/history/footprint?symbol=XAUUSDT&timeframe=1m&imbalance_ratio=3`
- `GET /api/history/heatmap?symbol=XAUUSDT&lookback_minutes=60&group_ticks=1`
- `WS /ws?symbol=XAUUSDT` — live status, trades, valid book, and update events. Each connected client has a bounded queue and receives its cumulative dropped-message count.

All endpoints are read-only except the local dashboard's `PUT /api/config/tiers`, which changes display thresholds only. It never sends exchange instructions.

## 9. Troubleshooting

- **`NOT LIVE` / `region/IP blocked`:** Bybit may restrict access by geography/network. Check the exchange's official regional access guidance and use only its official regional public REST/WebSocket base URLs in `.env`.
- **`Temporary failure in name resolution` / connection timeout:** Verify DNS, internet access, firewall and proxy settings. The app deliberately does not fall back to sample or simulated market data.
- **`symbol absent` or `status != Trading`:** The requested instrument is not currently eligible on the selected Bybit linear category. The app will keep it NOT LIVE; choose another supported symbol yourself.
- **`book NOT SYNCED` / update gap:** The current in-memory book has been invalidated. Wait for a new subscription snapshot; no old/invalid levels are drawn as live liquidity.
- **No historical delta or footprint on initial startup:** REST Klines do not contain taker-side split. Wait for complete trade-side recording; the platform will not estimate buyer/seller volume from candle direction.
- **Heatmap starts empty:** Historical order books are not backfilled by this app. The heatmap starts after the first valid live book snapshot and accumulates 1-second samples.
- **Port 8000 already in use:** Set `APP_PORT=8001` in `.env`, restart and visit `http://localhost:8001`.
- **Browser test is skipped:** Install Playwright Chromium or set `CHROMIUM_PATH` to a usable executable. On managed devices, browser policy can block loopback navigation; do not disable an organisation's browser security policy merely to run this test.

## 10. Milestone and test report for this build

| Milestone | Result |
|---|---|
| 1. Official docs verification | Documentation checklist completed. “Biqute” unresolved; Bybit only. Build environment could not reach real Bybit. |
| 2. Backend data layer + tests | Implemented. Order-book, parser, exact arithmetic, calculations, heatmap, footprint, and retention unit tests passed. |
| 3. Storage + API | Implemented. SQLite WAL, persistence, REST history, bounded WebSocket queues and fake-exchange REST/WS integration passed. |
| 4. Chart + heatmap | Implemented. Canvas layers and rendering assertions are in the Playwright test; browser test could not complete in the build environment because enterprise policy blocks local HTTP navigation. |
| 5. Profile + delta + big trades | Implemented. Calculation tests passed; API/UI assertions are in the browser test. |
| 6. Footprint | Implemented. Aggregation/imbalance tests passed; UI assertions are in the browser test. |
| 7. Full test run + packaging | `python -m compileall -q app scripts tests run.py` passed; `node --check static/app.js` and `node --check static/charting.js` passed; full `python -m pytest -q`: **20 passed, 1 skipped**. One browser test was skipped due to the managed Chromium local-URL block. One-command Uvicorn startup passed. Real exchange verification remains for the user's machine. |

The build machine's Chromium returned `ERR_BLOCKED_BY_ADMINISTRATOR` for `http://127.0.0.1`; its managed policy has a wildcard URL blocklist. The browser test therefore skips rather than attempting to bypass that policy. No successful browser screenshot is claimed from this environment. The test will write the screenshot on a machine where Chromium can open the local server.
