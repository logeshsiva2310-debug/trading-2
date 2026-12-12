(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const state = {
    symbol: 'XAUUSDT', timeframe: '1m', view: 'candles', heatEnabled: true, bubblesEnabled: true,
    candles: [], profile: null, heat: null, trades: [], footprints: [], symbols: [], config: {},
    ws: null, wsRetry: null, refreshTimer: null, drawQueued: false,
    latestBook: null, lastTrade: null, customStart: null, customEnd: null,
    bidColor: '#16b8a6', askColor: '#d95f77', opacity: 0.45, intensity: 1, contrast: 1.4,
    minQuantity: 0, palette: 'classic', groupTicks: 1,
  };
  const chart = new window.FlowChart($('priceCanvas'), $('heatCanvas'), $('deltaCanvas'));
  const timeframeMs = { '1m': 60000, '5m': 300000, '15m': 900000, '1h': 3600000 };
  const number = (value, decimals = 2) => {
    const n = Number(value);
    return Number.isFinite(n) ? n.toLocaleString(undefined, { maximumFractionDigits: decimals }) : '—';
  };
  const shortNumber = (value) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return '—';
    if (Math.abs(n) >= 1e9) return `${(n / 1e9).toFixed(2)}b`;
    if (Math.abs(n) >= 1e6) return `${(n / 1e6).toFixed(2)}m`;
    if (Math.abs(n) >= 1e3) return `${(n / 1e3).toFixed(2)}k`;
    return n.toLocaleString(undefined, { maximumFractionDigits: 4 });
  };
  const timeText = (ts) => ts ? new Date(Number(ts)).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '—';
  const sinceText = (ts) => ts ? new Date(Number(ts)).toLocaleString([], { month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : 'Not recorded';
  const escapeHtml = (value) => String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  async function api(path, options) {
    const response = await fetch(path, options || {});
    if (!response.ok) {
      const txt = await response.text();
      throw new Error(`${response.status}: ${txt.slice(0, 240)}`);
    }
    return response.json();
  }
  function scheduleDraw() {
    if (state.drawQueued) return;
    state.drawQueued = true;
    requestAnimationFrame(() => { state.drawQueued = false; drawCharts(); drawTape(); });
  }
  function setFeedStatus(status) {
    const feed = String(status && status.feed || 'NOT LIVE').toUpperCase();
    const book = String(status && status.book || 'NOT SYNCED').toUpperCase();
    $('feedStatus').textContent = feed;
    $('bookStatus').textContent = `BOOK ${book}`;
    $('reasonText').textContent = status && status.reason ? status.reason : (feed === 'LIVE' ? 'Public market feed connected' : 'Waiting for feed');
    const dot = $('feedDot');
    dot.className = 'status-dot';
    if (feed === 'LIVE' && book === 'SYNCED') dot.classList.add('');
    else if (feed === 'STALE' || feed === 'RESYNCING') dot.classList.add('stale');
    else dot.classList.add('off');
    const latency = status && status.feed_latency_ms != null ? `${number(status.feed_latency_ms, 0)} ms` : '—';
    $('latencyText').textContent = `FEED LATENCY ${latency}`;
  }
  function updateStatus(symbolPayload) {
    const status = symbolPayload && symbolPayload.status || {};
    setFeedStatus(status);
    const inst = symbolPayload && symbolPayload.instrument;
    $('sizeUnitLabel').textContent = inst ? `Trade size: ${inst.size_unit} · tick ${inst.tick_size} · qty step ${inst.qty_step}` : 'Size unit pending live instrument metadata';
  }
  function fillSymbolOptions(symbols) {
    const select = $('symbolSelect');
    select.innerHTML = '';
    symbols.forEach((entry) => {
      const opt = document.createElement('option');
      opt.value = entry.symbol; opt.textContent = entry.symbol;
      select.appendChild(opt);
    });
    const chosen = symbols.some((x) => x.symbol === state.symbol) ? state.symbol : 'XAUUSDT';
    select.value = chosen;
    state.symbol = chosen;
  }
  async function loadConfig() {
    const [cfg, sym] = await Promise.all([api('/api/config'), api('/api/symbols')]);
    state.config = cfg; state.symbols = sym.symbols;
    state.symbol = sym.default_symbol || 'XAUUSDT';
    fillSymbolOptions(sym.symbols);
    $('tierLarge').value = cfg.thresholds.large;
    $('tierVeryLarge').value = cfg.thresholds.very_large;
    $('tierInstitutional').value = cfg.thresholds.institutional;
    return sym;
  }
  function visibleRange() {
    if (state.candles.length) {
      return { start: Number(state.candles[0].start_ts), end: Number(state.candles[state.candles.length - 1].start_ts) + timeframeMs[state.timeframe] };
    }
    const now = Date.now();
    return { start: now - timeframeMs[state.timeframe] * 100, end: now };
  }
  async function refreshAll() {
    const symbol = encodeURIComponent(state.symbol);
    const [candles, trades, heat, footprint, delta] = await Promise.all([
      api(`/api/history/candles?symbol=${symbol}&timeframe=${state.timeframe}&limit=300`),
      api(`/api/history/trades?symbol=${symbol}&limit=160&big_only=true`),
      api(`/api/history/heatmap?symbol=${symbol}&lookback_minutes=${$('lookback').value}&group_ticks=${$('groupTicks').value || 1}&percentile=97`),
      api(`/api/history/footprint?symbol=${symbol}&timeframe=${state.timeframe}&limit=35&imbalance_ratio=${$('imbalanceRatio').value || 3}&row_ticks=${$('rowTicks').value || 1}`),
      api(`/api/history/delta?symbol=${symbol}&timeframe=${state.timeframe}&limit=300`),
    ]);
    state.candles = candles.candles || [];
    state.trades = trades.trades || [];
    state.heat = heat;
    state.footprints = footprint.footprints || [];
    state.delta = delta.candles || [];
    state.recordedSince = candles.recorded_since || trades.recorded_since || heat.recorded_since;
    $('recordedSince').textContent = sinceText(state.recordedSince);
    $('instrumentTitle').textContent = state.symbol;
    $('chartWindowLabel').textContent = state.candles.length ? `${state.candles.length} candles · ${state.timeframe} · ${sinceText(state.candles[0].start_ts)} → ${timeText(state.candles[state.candles.length - 1].start_ts)}` : 'No candles recorded';
    $('chartEmpty').style.display = state.candles.length ? 'none' : 'grid';
    $('profileCount').textContent = `${number(state.profile && state.profile.trade_count || 0, 0)} TRADES`;
    $('tapeCount').textContent = `${state.trades.length} PRINTS`;
    $('heatSampleCount').textContent = `${heat.sample_count || 0} SAMPLES`;
    $('heatFootnote').textContent = heat.sample_count ? `97th percentile normalizer: ${number(heat.normalizer_97, 4)} base units · grouped price step ${heat.group_step}. Heat is from recorded book states, not inferred liquidity.` : 'No book samples recorded yet. Heatmap will remain empty until a valid snapshot and deltas are recorded.';
    const latest = [...state.candles].reverse().find((c) => c.close != null);
    if (latest) $('lastPrice').textContent = number(latest.close, 4);
    drawProfile(); drawTape(); drawDeltaStats(); drawFootprints(); scheduleDraw();
    try {
      const symbolData = state.symbols.find((x) => x.symbol === state.symbol) || (await api('/api/symbols')).symbols.find((x) => x.symbol === state.symbol);
      if (symbolData) updateStatus(symbolData);
    } catch (_) { /* status remains whatever the live socket last supplied */ }
  }
  async function loadProfile() {
    const mode = $('profileRange').value;
    const range = visibleRange();
    let params = `symbol=${encodeURIComponent(state.symbol)}&range=${mode}&row_ticks=${$('rowTicks').value || 1}&timeframe=${state.timeframe}`;
    if (mode === 'visible') params += `&start=${range.start}&end=${range.end}`;
    if (mode === 'custom') {
      const start = $('customStart').value ? Date.parse($('customStart').value) : NaN;
      const end = $('customEnd').value ? Date.parse($('customEnd').value) : NaN;
      if (Number.isFinite(start) && Number.isFinite(end)) params += `&start=${start}&end=${end}`;
    }
    try { state.profile = await api(`/api/history/profile?${params}`); drawProfile(); } catch (err) { $('profileRows').innerHTML = `<tr><td colspan="4" class="empty-cell">${escapeHtml(err.message)}</td></tr>`; }
  }
  function drawProfile() {
    const p = state.profile;
    $('pocValue').textContent = p && p.poc != null ? number(p.poc, 5) : '—';
    $('vahValue').textContent = p && p.vah != null ? number(p.vah, 5) : '—';
    $('valValue').textContent = p && p.val != null ? number(p.val, 5) : '—';
    $('profileCount').textContent = `${p && p.trade_count || 0} TRADES`;
    const rows = (p && p.rows || []).slice().reverse();
    if (!rows.length) { $('profileRows').innerHTML = '<tr><td colspan="4" class="empty-cell">No recorded trades in selected range</td></tr>'; return; }
    $('profileRows').innerHTML = rows.map((r) => {
      const classes = [String(r.price) === String(p.poc) ? 'poc-row' : '', r.node === 'hvn' ? 'hvn-row' : (r.node === 'lvn' ? 'lvn-row' : '')].filter(Boolean).join(' ');
      const deltaClass = Number(r.delta) >= 0 ? 'buy-text' : 'sell-text';
      return `<tr class="${classes}"><td>${number(r.price, 5)}</td><td class="buy-text">${number(r.buy, 4)}</td><td class="sell-text">${number(r.sell, 4)}</td><td class="${deltaClass}">${number(r.delta, 4)}</td></tr>`;
    }).join('');
  }
  function drawTape() {
    const rows = state.trades || [];
    if (!rows.length) { $('tapeRows').innerHTML = '<tr><td colspan="5" class="empty-cell">No qualifying big trades recorded</td></tr>'; return; }
    $('tapeRows').innerHTML = rows.slice(0, 35).map((t) => {
      const side = t.takerSide === 'Buy' ? 'buy' : 'sell';
      const tier = t.tier ? `<span class="tier-mark">${escapeHtml(t.tier.replace('_', ' '))}</span>` : '';
      return `<tr><td>${timeText(t.ts)}</td><td><span class="side-badge ${side}">${t.takerSide.toUpperCase()}</span></td><td>${number(t.size, 5)}</td><td>${number(t.price, 5)}</td><td>${shortNumber(t.notional)} ${tier}</td></tr>`;
    }).join('');
  }
  function drawDeltaStats() {
    const latest = [...(state.delta || [])].reverse().find((x) => x.flow_complete && x.delta != null);
    if (!latest) {
      ['buyVolume', 'sellVolume', 'deltaValue', 'deltaPct', 'buySellRatio', 'cvdValue', 'sessionDelta'].forEach((id) => $(id).textContent = '—');
      $('deltaNote').textContent = 'No complete trade-side candle has been closed since recording began. OHLCV-only history is intentionally excluded from delta and CVD.';
      return;
    }
    $('buyVolume').textContent = shortNumber(latest.buy);
    $('sellVolume').textContent = shortNumber(latest.sell);
    $('deltaValue').textContent = shortNumber(latest.delta);
    $('deltaPct').textContent = `${number(latest.delta_pct, 2)}%`;
    $('buySellRatio').textContent = latest.buy_sell_ratio === 'Infinity' ? '∞' : number(latest.buy_sell_ratio, 2);
    $('cvdValue').textContent = shortNumber(latest.cvd);
    $('sessionDelta').textContent = shortNumber(latest.delta);
    $('sessionDelta').className = Number(latest.delta) >= 0 ? 'buy-text' : 'sell-text';
    $('deltaNote').textContent = 'Delta = aggressive buy volume − aggressive sell volume. CVD resets at 00:00 UTC and is only calculated from complete recorded trade-side candles.';
  }
  function drawFootprints() {
    const items = state.footprints || [];
    if (!items.length) {
      $('footprintGrid').innerHTML = '<div class="empty-cell">No recorded trade-side footprint data yet.</div>';
      $('footprintHint').textContent = 'Footprint values require recorded public trades with exchange-supplied taker side.';
      return;
    }
    $('footprintGrid').innerHTML = items.map((c) => {
      const rows = (c.rows || []).slice().reverse();
      const body = rows.map((r) => {
        const im = r.buy_imbalance ? 'buy-imb' : (r.sell_imbalance ? 'sell-imb' : '');
        const poc = String(r.price) === String(c.poc) ? 'poc' : '';
        return `<div class="foot-row ${im} ${poc}"><span class="bid">${number(r.bid, 4)}</span><span class="price">${number(r.price, 5)}</span><span class="ask">${number(r.ask, 4)}</span></div>`;
      }).join('');
      return `<div class="foot-candle"><div class="foot-candle-head"><span>${timeText(c.start_ts)}</span><strong>Δ ${shortNumber(c.delta)}</strong></div><div class="foot-row"><span class="bid">BID</span><span class="price">PRICE</span><span class="ask">ASK</span></div>${body || '<div class="foot-row">No rows</div>'}<div class="foot-candle-head"><span>POC</span><strong>${number(c.poc, 5)}</strong></div></div>`;
    }).join('');
    const container = $('footprintGrid');
    const card = container.querySelector('.foot-candle');
    if (card && items.length * card.offsetWidth > container.clientWidth * 2) $('footprintHint').textContent = 'Zoom in or horizontally scroll: the selected range is wider than the readable footprint layout.';
    else $('footprintHint').textContent = `Diagonal imbalance ratio: ${$('imbalanceRatio').value}:1 · POC outlined in amber · buy/sell imbalance highlighted.`;
  }
  function drawCharts() {
    const heatCells = state.heat && state.heat.cells || [];
    chart.update({
      candles: state.candles, bubbles: state.trades, heatCells, footprints: state.footprints,
      view: state.view, heatEnabled: state.heatEnabled, bubblesEnabled: state.bubblesEnabled,
      timeframeMs: timeframeMs[state.timeframe], normalizer: state.heat && state.heat.normalizer_97,
      groupStep: state.heat && state.heat.group_step, opacity: state.opacity, contrast: state.contrast,
      minQuantity: state.minQuantity, palette: state.palette, bidColor: state.bidColor, askColor: state.askColor,
      intensity: state.intensity, largeThreshold: state.config.thresholds && state.config.thresholds.large,
    });
  }
  function closeSocket() {
    if (state.wsRetry) { clearTimeout(state.wsRetry); state.wsRetry = null; }
    if (state.ws) { const ws = state.ws; state.ws = null; try { ws.close(); } catch (_) {} }
  }
  function connectSocket() {
    closeSocket();
    const scheme = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(`${scheme}//${location.host}/ws?symbol=${encodeURIComponent(state.symbol)}`);
    state.ws = socket;
    socket.onopen = () => { $('reasonText').textContent = 'WebSocket connected; waiting for exchange events'; };
    socket.onmessage = (event) => {
      let message;
      try { message = JSON.parse(event.data); } catch (_) { return; }
      if (message.type === 'status') setFeedStatus(message.status);
      else if (message.type === 'trade') {
        state.lastTrade = message.trade;
        $('lastPrice').textContent = number(message.trade.price, 5);
        const current = state.trades || [];
        if (message.trade.tier) state.trades = [message.trade, ...current.filter((x) => x.id !== message.trade.id)].slice(0, 100);
        scheduleDraw();
      } else if (message.type === 'book') {
        state.latestBook = message.book;
      }
    };
    socket.onerror = () => { setFeedStatus({ feed: 'NOT LIVE', book: 'NOT SYNCED', reason: 'Browser WebSocket connection error' }); };
    socket.onclose = () => {
      if (state.ws === socket) {
        setFeedStatus({ feed: 'NOT LIVE', book: 'NOT SYNCED', reason: 'Browser WebSocket disconnected; reconnecting' });
        state.wsRetry = setTimeout(connectSocket, 2000);
      }
    };
  }
  function applyProfileRangeVisibility() { $('customRange').classList.toggle('hidden', $('profileRange').value !== 'custom'); }
  async function applyHeatControls() {
    state.bidColor = $('bidColor').value; state.askColor = $('askColor').value;
    state.opacity = Number($('heatOpacity').value); state.contrast = Number($('heatContrast').value);
    state.intensity = Number($('heatIntensity').value);
    state.minQuantity = Number($('minQuantity').value || 0); state.palette = $('heatPalette').value;
    state.groupTicks = Number($('groupTicks').value || 1);
    try {
      state.heat = await api(`/api/history/heatmap?symbol=${encodeURIComponent(state.symbol)}&lookback_minutes=${$('lookback').value}&group_ticks=${state.groupTicks}&percentile=97`);
      $('heatSampleCount').textContent = `${state.heat.sample_count || 0} SAMPLES`;
      scheduleDraw();
    } catch (err) { $('heatFootnote').textContent = err.message; }
  }
  async function saveThresholds() {
    const body = { large: $('tierLarge').value, very_large: $('tierVeryLarge').value, institutional: $('tierInstitutional').value };
    try {
      const saved = await api('/api/config/tiers', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      state.config.thresholds = saved.thresholds;
      $('reasonText').textContent = 'Big-trade thresholds saved on the server';
      await refreshAll();
    } catch (err) { $('reasonText').textContent = `Could not save thresholds: ${err.message}`; }
  }
  async function changeSymbol() {
    state.symbol = $('symbolSelect').value;
    $('instrumentTitle').textContent = state.symbol;
    state.profile = null; state.candles = []; state.trades = []; state.heat = null;
    connectSocket();
    await refreshAll(); await loadProfile();
  }
  function bindEvents() {
    $('symbolSelect').addEventListener('change', changeSymbol);
    $('timeframeGroup').addEventListener('click', (event) => {
      const button = event.target.closest('button[data-timeframe]');
      if (!button) return;
      state.timeframe = button.dataset.timeframe;
      $('timeframeGroup').querySelectorAll('button').forEach((x) => x.classList.toggle('active', x === button));
      refreshAll().then(loadProfile).catch((err) => { $('reasonText').textContent = err.message; });
    });
    $('viewGroup').addEventListener('click', (event) => {
      const button = event.target.closest('button[data-view]'); if (!button) return;
      state.view = button.dataset.view;
      $('viewGroup').querySelectorAll('button').forEach((x) => x.classList.toggle('active', x === button));
      $('footprintPanel').style.display = state.view === 'footprint' ? 'block' : 'block';
      scheduleDraw();
    });
    $('heatToggle').addEventListener('click', () => { state.heatEnabled = !state.heatEnabled; $('heatToggle').classList.toggle('active', state.heatEnabled); scheduleDraw(); });
    $('bubbleToggle').addEventListener('click', () => { state.bubblesEnabled = !state.bubblesEnabled; $('bubbleToggle').classList.toggle('active', state.bubblesEnabled); scheduleDraw(); });
    $('refreshButton').addEventListener('click', () => { refreshAll().then(loadProfile).catch((err) => { $('reasonText').textContent = err.message; }); });
    $('profileRange').addEventListener('change', () => { applyProfileRangeVisibility(); loadProfile(); });
    $('rowTicks').addEventListener('change', loadProfile);
    $('customStart').addEventListener('change', loadProfile); $('customEnd').addEventListener('change', loadProfile);
    $('applyHeat').addEventListener('click', applyHeatControls);
    $('saveTiers').addEventListener('click', saveThresholds);
    $('imbalanceRatio').addEventListener('change', () => { refreshAll().catch((err) => { $('reasonText').textContent = err.message; }); });
    window.addEventListener('resize', scheduleDraw);
  }
  async function init() {
    bindEvents(); applyProfileRangeVisibility();
    try {
      const symbols = await loadConfig();
      const selected = symbols.symbols.find((x) => x.symbol === state.symbol);
      if (selected) updateStatus(selected);
      connectSocket();
      await refreshAll(); await loadProfile(); await applyHeatControls();
      state.refreshTimer = setInterval(() => { refreshAll().then(loadProfile).catch((err) => { $('reasonText').textContent = err.message; }); }, 7000);
    } catch (err) {
      setFeedStatus({ feed: 'NOT LIVE', book: 'NOT SYNCED', reason: `Backend unavailable: ${err.message}` });
    }
  }
  init();
})();
