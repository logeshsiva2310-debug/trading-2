(function (root) {
  'use strict';
  const dpr = () => Math.max(1, Math.min(2, root.devicePixelRatio || 1));
  const createCtx = (canvas) => {
    const rect = canvas.getBoundingClientRect();
    const ratio = dpr();
    canvas.width = Math.max(1, Math.floor(rect.width * ratio));
    canvas.height = Math.max(1, Math.floor(rect.height * ratio));
    const ctx = canvas.getContext('2d');
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    return { ctx, width: rect.width, height: rect.height };
  };
  const fmt = (value, digits) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return '—';
    return n.toLocaleString(undefined, { maximumFractionDigits: digits == null ? 2 : digits });
  };
  const paletteColor = (hex, alpha) => {
    const h = String(hex || '#ffffff').replace('#', '');
    const full = h.length === 3 ? h.split('').map((x) => x + x).join('') : h;
    const n = parseInt(full, 16);
    if (!Number.isFinite(n)) return `rgba(255,255,255,${alpha})`;
    return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${alpha})`;
  };

  class FlowChart {
    constructor(priceCanvas, heatCanvas, deltaCanvas) {
      this.priceCanvas = priceCanvas;
      this.heatCanvas = heatCanvas;
      this.deltaCanvas = deltaCanvas;
      this.data = {};
      this.lastViewport = null;
      this.resizeObserver = new ResizeObserver(() => this.draw());
      [priceCanvas, heatCanvas, deltaCanvas].forEach((canvas) => this.resizeObserver.observe(canvas));
    }
    update(data) { this.data = data || {}; this.draw(); }
    draw() {
      this.drawPrice();
      this.drawHeat();
      this.drawDelta();
    }
    metrics() {
      const candles = this.data.candles || [];
      const trades = this.data.bubbles || [];
      const samples = this.data.heatCells || [];
      const width = this.priceCanvas.getBoundingClientRect().width;
      const height = this.priceCanvas.getBoundingClientRect().height;
      const margin = { left: 12, right: 66, top: 17, bottom: 25 };
      const plotW = Math.max(1, width - margin.left - margin.right);
      const plotH = Math.max(1, height - margin.top - margin.bottom);
      if (!candles.length) return { candles, trades, samples, width, height, margin, plotW, plotH, empty: true };
      const duration = this.data.timeframeMs || 60000;
      const start = Number(candles[0].start_ts);
      const end = Number(candles[candles.length - 1].start_ts) + duration;
      let min = Infinity, max = -Infinity;
      candles.forEach((c) => { min = Math.min(min, Number(c.low)); max = Math.max(max, Number(c.high)); });
      if (this.data.view === 'candles' && samples.length) {
        let lo = Infinity, hi = -Infinity;
        samples.forEach((c) => { const p = Number(c.price); if (Number.isFinite(p)) { lo = Math.min(lo, p); hi = Math.max(hi, p); } });
        if (Number.isFinite(lo) && Number.isFinite(hi)) {
          const candleSpan = Math.max(max - min, Math.abs(max) * 0.0005, 0.0000001);
          const pad = candleSpan * 0.18;
          min = Math.max(min - pad, Math.max(lo, min - candleSpan * 0.75));
          max = Math.min(max + pad, Math.min(hi, max + candleSpan * 0.75));
        }
      }
      trades.forEach((t) => { const p = Number(t.price); if (p < min) min = p; if (p > max) max = p; });
      const padY = Math.max((max - min) * 0.08, Math.abs(max) * 0.0001, 0.000001);
      min -= padY; max += padY;
      const x = (ts) => margin.left + ((Number(ts) - start) / Math.max(1, end - start)) * plotW;
      const y = (price) => margin.top + ((max - Number(price)) / Math.max(0.0000001, max - min)) * plotH;
      return { candles, trades, samples, width, height, margin, plotW, plotH, start, end, min, max, x, y, duration, empty: false };
    }
    drawHeat() {
      const state = createCtx(this.heatCanvas);
      const { ctx, width, height } = state;
      ctx.clearRect(0, 0, width, height);
      if (this.data.view !== 'candles' || !this.data.heatEnabled) return;
      const m = this.metrics();
      if (m.empty) return;
      const cells = m.samples;
      if (!cells.length) return;
      const bid = this.data.bidColor || '#16b8a6';
      const ask = this.data.askColor || '#d95f77';
      const opacity = Number(this.data.opacity || 0.45);
      const intensityScale = Number(this.data.intensity || 1);
      const contrast = Number(this.data.contrast || 1.4);
      const minQty = Number(this.data.minQuantity || 0);
      const groupStep = Number(this.data.groupStep || 0.01);
      // Aggregate cells into time/price pixels so drawing remains smooth at 1-second sampling.
      const bins = new Map();
      const colStep = Math.max(1, Math.floor(m.plotW / 180));
      for (const cell of cells) {
        const qty = Number(cell.qty);
        if (!Number.isFinite(qty) || qty < minQty) continue;
        const px = m.x(cell.ts);
        if (px < m.margin.left || px > m.margin.left + m.plotW) continue;
        const py = m.y(cell.price);
        const bx = Math.floor((px - m.margin.left) / colStep);
        const by = Math.round((py - m.margin.top) / Math.max(2, Math.abs(m.y(Number(cell.price) + groupStep) - py) || 3));
        const key = `${bx}|${by}|${cell.side}`;
        const old = bins.get(key);
        if (!old || qty > old.qty) bins.set(key, { x: m.margin.left + bx * colStep, y: py, qty, side: cell.side });
      }
      for (const bin of bins.values()) {
        const intensity = Math.min(1, Math.pow(bin.qty / Math.max(0.0000001, Number(this.data.normalizer || 1)), 1 / contrast) * intensityScale);
        const color = this.data.palette === 'mono' ? '#86a1b6' : (bin.side === 'bids' ? bid : ask);
        ctx.fillStyle = paletteColor(color, Math.max(0.025, opacity * intensity));
        const barH = Math.max(2, Math.abs(m.y(Number(bin.y) + groupStep) - m.y(Number(bin.y))) || 3);
        ctx.fillRect(bin.x, bin.y - barH / 2, colStep + 1, barH);
      }
    }
    drawPrice() {
      const { ctx, width, height } = createCtx(this.priceCanvas);
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = '#0b141d'; ctx.fillRect(0, 0, width, height);
      const m = this.metrics();
      ctx.font = '9px ui-monospace, monospace';
      ctx.textBaseline = 'middle';
      if (m.empty) {
        ctx.fillStyle = '#607487'; ctx.textAlign = 'left';
        ctx.fillText('No recorded candles', 18, 22);
        return;
      }
      const { margin, plotW, plotH, x, y, candles } = m;
      ctx.strokeStyle = 'rgba(72,94,113,.22)'; ctx.lineWidth = 1;
      for (let i = 0; i <= 5; i += 1) {
        const py = margin.top + (plotH * i / 5);
        ctx.beginPath(); ctx.moveTo(margin.left, py); ctx.lineTo(margin.left + plotW, py); ctx.stroke();
        const price = m.max - (m.max - m.min) * i / 5;
        ctx.fillStyle = '#8093a5'; ctx.textAlign = 'left'; ctx.fillText(fmt(price, 4), width - 58, py);
      }
      const stepPx = plotW / Math.max(1, candles.length);
      const candleW = Math.max(2, Math.min(12, stepPx * 0.62));
      if (this.data.view === 'footprint') {
        this.drawFootprint(ctx, m);
      } else candles.forEach((c) => {
        const xx = x(Number(c.start_ts) + m.duration * 0.5);
        const o = Number(c.open), hi = Number(c.high), lo = Number(c.low), cl = Number(c.close);
        const rising = cl >= o;
        const color = rising ? '#19c69c' : '#e16c7f';
        ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(xx, y(hi)); ctx.lineTo(xx, y(lo)); ctx.stroke();
        const top = Math.min(y(o), y(cl));
        const bodyH = Math.max(1, Math.abs(y(o) - y(cl)));
        ctx.fillRect(xx - candleW / 2, top, candleW, bodyH);
      });
      // Big-trade indication bubbles. Size uses configured tier class/notional, not guessed trade direction.
      if (this.data.view === 'candles' && this.data.bubblesEnabled) {
        const baseNotional = Math.max(1, Number(this.data.largeThreshold || 50000));
        m.trades.forEach((t) => {
          const xx = x(Number(t.ts));
          if (xx < margin.left || xx > margin.left + plotW) return;
          const yy = y(Number(t.price));
          const radius = Math.max(3.5, Math.min(13, 3.5 + Math.max(0, Math.log10(Math.max(1, Number(t.notional)) / baseNotional)) * 3.2));
          ctx.beginPath(); ctx.arc(xx, yy, radius, 0, Math.PI * 2);
          ctx.fillStyle = t.takerSide === 'Buy' ? 'rgba(24,199,156,.22)' : 'rgba(225,106,125,.22)';
          ctx.fill(); ctx.strokeStyle = t.takerSide === 'Buy' ? '#24d2a8' : '#eb8092'; ctx.lineWidth = 1.3; ctx.stroke();
          if (radius >= 6) {
            ctx.fillStyle = '#d8e2eb'; ctx.font = '8px ui-monospace, monospace'; ctx.textAlign = 'center';
            const n = Number(t.notional);
            const label = n >= 1000000 ? `${(n / 1000000).toFixed(1)}m` : `${(n / 1000).toFixed(0)}k`;
            ctx.fillText(label, xx, yy - radius - 7);
          }
        });
      }
      ctx.fillStyle = '#72879a'; ctx.textAlign = 'center'; ctx.font = '8px ui-monospace, monospace';
      const tickCount = Math.min(6, candles.length);
      for (let i = 0; i < tickCount; i += 1) {
        const idx = Math.floor(i * (candles.length - 1) / Math.max(1, tickCount - 1));
        const c = candles[idx];
        const xx = x(Number(c.start_ts) + m.duration / 2);
        const dt = new Date(Number(c.start_ts));
        ctx.fillText(dt.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }), xx, height - 9);
      }
      ctx.strokeStyle = '#314253'; ctx.beginPath(); ctx.moveTo(width - 64, 0); ctx.lineTo(width - 64, height); ctx.stroke();
      this.lastViewport = { start: m.start, end: m.end, min: m.min, max: m.max, margin: m.margin, plotW: m.plotW };
    }

    drawFootprint(ctx, m) {
      const rows = this.data.footprints || [];
      if (!rows.length) {
        ctx.fillStyle = '#8194a6'; ctx.font = '10px ui-sans-serif, sans-serif';
        ctx.fillText('No recorded footprint trade-side data', 18, 22);
        return;
      }
      const start = Number(rows[0].start_ts);
      const end = Number(rows[rows.length - 1].start_ts) + m.duration;
      const xFor = (ts) => m.margin.left + ((Number(ts) - start) / Math.max(m.duration, end - start)) * m.plotW;
      const width = m.plotW / Math.max(1, rows.length);
      const cellW = Math.min(74, width * 0.92);
      rows.forEach((c) => {
        const cx = xFor(c.start_ts) + width * 0.5;
        const cells = c.rows || [];
        cells.forEach((r) => {
          const price = Number(r.price);
          if (price < m.min || price > m.max) return;
          const yy = m.y(price);
          const cellH = Math.max(10, Math.min(19, m.plotH / Math.max(10, cells.length)));
          const buy = Number(r.ask), sell = Number(r.bid);
          const buyImb = Boolean(r.buy_imbalance), sellImb = Boolean(r.sell_imbalance);
          ctx.fillStyle = buyImb ? 'rgba(24,199,156,.24)' : (sellImb ? 'rgba(225,106,125,.24)' : 'rgba(46,64,82,.55)');
          ctx.fillRect(cx - cellW / 2, yy - cellH / 2, cellW, cellH - 1);
          if (String(r.price) === String(c.poc)) {
            ctx.strokeStyle = '#d6a75d'; ctx.strokeRect(cx - cellW / 2, yy - cellH / 2, cellW, cellH - 1);
          }
          ctx.font = cellW < 46 ? '6px ui-monospace, monospace' : '8px ui-monospace, monospace';
          ctx.textBaseline = 'middle';
          ctx.textAlign = 'left'; ctx.fillStyle = '#e17d8d'; ctx.fillText(fmt(sell, 2), cx - cellW / 2 + 3, yy);
          ctx.textAlign = 'right'; ctx.fillStyle = '#59d1b0'; ctx.fillText(fmt(buy, 2), cx + cellW / 2 - 3, yy);
        });
      });
      ctx.textAlign = 'left'; ctx.fillStyle = '#d4e0e9'; ctx.font = '8px ui-monospace, monospace';
      ctx.fillText('BID (SELL)  ×  ASK (BUY)  ·  AMBER OUTLINE = CANDLE POC', m.margin.left, 11);
    }

    drawDelta() {
      const { ctx, width, height } = createCtx(this.deltaCanvas);
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = '#0c141d'; ctx.fillRect(0, 0, width, height);
      const rows = (this.data.candles || []).filter((c) => c.flow_complete && c.delta != null);
      if (!rows.length) {
        ctx.fillStyle = '#70869a'; ctx.font = '10px ui-sans-serif, sans-serif'; ctx.fillText('No complete trade-side delta candles recorded', 14, 24);
        return;
      }
      const left = 12, right = 62, top = 12, bottom = 18;
      const plotW = width - left - right, plotH = height - top - bottom;
      const maxDelta = Math.max(1, ...rows.map((r) => Math.abs(Number(r.delta))));
      const maxCvd = Math.max(1, ...rows.map((r) => Math.abs(Number(r.cvd || 0))));
      const zeroY = top + plotH * 0.55;
      ctx.strokeStyle = 'rgba(100,120,140,.35)'; ctx.beginPath(); ctx.moveTo(left, zeroY); ctx.lineTo(left + plotW, zeroY); ctx.stroke();
      const stepW = plotW / rows.length;
      const bw = Math.max(1, Math.min(9, stepW * .64));
      rows.forEach((r, i) => {
        const d = Number(r.delta);
        const h = (Math.abs(d) / maxDelta) * plotH * .42;
        ctx.fillStyle = d >= 0 ? 'rgba(24,199,156,.78)' : 'rgba(225,106,125,.78)';
        ctx.fillRect(left + i * stepW + (stepW - bw) / 2, d >= 0 ? zeroY - h : zeroY, bw, h);
      });
      ctx.beginPath(); ctx.strokeStyle = '#87a8e5'; ctx.lineWidth = 1.6;
      rows.forEach((r, i) => {
        const xx = left + i * stepW + stepW / 2;
        const yy = top + 5 + (1 - ((Number(r.cvd || 0) / maxCvd + 1) / 2)) * (plotH - 10);
        if (i === 0) ctx.moveTo(xx, yy); else ctx.lineTo(xx, yy);
      });
      ctx.stroke();
      ctx.fillStyle = '#71879b'; ctx.font = '8px ui-monospace, monospace'; ctx.fillText('CVD', width - 40, 12);
    }
  }

  root.FlowChart = FlowChart;
})(window);
