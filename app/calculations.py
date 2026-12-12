from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, ROUND_FLOOR
from math import ceil
from typing import Iterable

from app.models import Trade

D0 = Decimal("0")


def notional(price: Decimal, size: Decimal) -> Decimal:
    return price * size


def delta_summary(buy: Decimal, sell: Decimal, previous_cvd: Decimal = D0) -> dict:
    total = buy + sell
    delta = buy - sell
    pct = (delta / total * Decimal("100")) if total else D0
    ratio = (buy / sell) if sell else (Decimal("Infinity") if buy else D0)
    return {
        "buy": buy,
        "sell": sell,
        "total": total,
        "delta": delta,
        "delta_pct": pct,
        "buy_sell_ratio": ratio,
        "cvd": previous_cvd + delta,
    }


def aggregate_profile(
    trades: Iterable[Trade], tick_size: Decimal, row_ticks: int = 1,
    value_area_pct: Decimal = Decimal("70"),
) -> dict:
    if tick_size <= 0 or row_ticks < 1:
        raise ValueError("tick_size and row_ticks must be positive")
    step = tick_size * row_ticks
    rows: dict[Decimal, dict[str, Decimal]] = defaultdict(lambda: {"buy": D0, "sell": D0})
    for trade in trades:
        price_key = (trade.price / step).to_integral_value(rounding=ROUND_FLOOR) * step
        key = "buy" if trade.takerSide == "Buy" else "sell"
        rows[price_key][key] += trade.size
    if not rows:
        return {"rows": [], "poc": None, "vah": None, "val": None, "value_area_pct": str(value_area_pct)}

    ordered = sorted(rows)
    volumes = {p: rows[p]["buy"] + rows[p]["sell"] for p in ordered}
    total_volume = sum(volumes.values(), D0)
    poc = max(ordered, key=lambda p: (volumes[p], -ordered.index(p)))
    poc_i = ordered.index(poc)
    selected = {poc}
    accumulated = volumes[poc]
    left, right = poc_i - 1, poc_i + 1
    target = total_volume * value_area_pct / Decimal("100")
    while accumulated < target and (left >= 0 or right < len(ordered)):
        lv = volumes[ordered[left]] if left >= 0 else Decimal("-1")
        rv = volumes[ordered[right]] if right < len(ordered) else Decimal("-1")
        if rv > lv:
            selected.add(ordered[right]); accumulated += rv; right += 1
        else:
            selected.add(ordered[left]); accumulated += lv; left -= 1
    vah, val = max(selected), min(selected)

    sorted_vols = sorted(volumes.values())
    # Interpolated quantile values avoid hard-coded volume cutoffs.
    def quantile(q: Decimal) -> Decimal:
        if len(sorted_vols) == 1:
            return sorted_vols[0]
        pos = (Decimal(len(sorted_vols) - 1) * q)
        lo = int(pos)
        hi = min(lo + 1, len(sorted_vols) - 1)
        frac = pos - Decimal(lo)
        return sorted_vols[lo] * (1 - frac) + sorted_vols[hi] * frac
    hvn_cut = quantile(Decimal("0.70"))
    lvn_cut = quantile(Decimal("0.30"))
    out_rows = []
    for p in ordered:
        buy, sell = rows[p]["buy"], rows[p]["sell"]
        vol = buy + sell
        out_rows.append({
            "price": str(p), "buy": str(buy), "sell": str(sell),
            "volume": str(vol), "delta": str(buy - sell),
            "node": "hvn" if vol >= hvn_cut and vol > 0 else ("lvn" if vol <= lvn_cut else "normal"),
        })
    return {
        "rows": out_rows, "poc": str(poc), "vah": str(vah), "val": str(val),
        "value_area_pct": str(value_area_pct), "total_volume": str(total_volume),
        "step": str(step), "method": "POC-centred adjacent volume expansion",
    }


def aggregate_footprint(
    trades: Iterable[Trade], tick_size: Decimal, timeframe_ms: int,
    imbalance_ratio: Decimal = Decimal("3"), row_ticks: int = 1,
) -> list[dict]:
    step = tick_size * row_ticks
    grouped: dict[int, dict[Decimal, dict[str, Decimal]]] = defaultdict(
        lambda: defaultdict(lambda: {"bid": D0, "ask": D0})
    )
    for trade in trades:
        start = (trade.ts // timeframe_ms) * timeframe_ms
        price = (trade.price / step).to_integral_value(rounding=ROUND_FLOOR) * step
        # Footprint convention: bid = seller-initiated volume; ask = buyer-initiated volume.
        side = "ask" if trade.takerSide == "Buy" else "bid"
        grouped[start][price][side] += trade.size
    result = []
    for start in sorted(grouped):
        rows = grouped[start]
        prices = sorted(rows)
        max_total = D0
        poc = None
        candle_delta = D0
        for p in prices:
            total = rows[p]["bid"] + rows[p]["ask"]
            if total > max_total:
                max_total, poc = total, p
            candle_delta += rows[p]["ask"] - rows[p]["bid"]
        formatted = []
        for i, p in enumerate(prices):
            bid, ask = rows[p]["bid"], rows[p]["ask"]
            lower_bid = rows[prices[i - 1]]["bid"] if i > 0 else D0
            upper_ask = rows[prices[i + 1]]["ask"] if i + 1 < len(prices) else D0
            buy_imb = ask > 0 and (lower_bid == 0 or ask >= lower_bid * imbalance_ratio)
            sell_imb = bid > 0 and (upper_ask == 0 or bid >= upper_ask * imbalance_ratio)
            formatted.append({
                "price": str(p), "bid": str(bid), "ask": str(ask),
                "total": str(bid + ask), "delta": str(ask - bid),
                "buy_imbalance": bool(buy_imb), "sell_imbalance": bool(sell_imb),
            })
        result.append({"start_ts": start, "poc": str(poc) if poc is not None else None,
                       "delta": str(candle_delta), "rows": formatted})
    return result


def heatmap_group(samples: list[dict], group_ticks: int, tick_size: Decimal, percentile: Decimal = Decimal("97")) -> dict:
    if group_ticks < 1 or tick_size <= 0:
        raise ValueError("group_ticks and tick_size must be positive")
    step = tick_size * group_ticks
    grouped: dict[tuple[int, str, Decimal], Decimal] = defaultdict(lambda: D0)
    all_values: list[Decimal] = []
    for sample in samples:
        ts = int(sample["ts"])
        for side in ("bids", "asks"):
            for price_raw, qty_raw in sample.get(side, []):
                price, qty = Decimal(str(price_raw)), Decimal(str(qty_raw))
                key_price = (price / step).to_integral_value(rounding=ROUND_FLOOR) * step
                grouped[(ts, side, key_price)] += qty
                all_values.append(qty)
    if all_values:
        vals = sorted(all_values)
        idx = min(len(vals) - 1, max(0, ceil(float(percentile / Decimal("100") * len(vals))) - 1))
        normalizer = vals[idx]
    else:
        normalizer = D0
    cells = [{"ts": ts, "side": side, "price": str(price), "qty": str(qty),
              "intensity": str(min(Decimal("1"), qty / normalizer) if normalizer else D0)}
             for (ts, side, price), qty in sorted(grouped.items())]
    return {"cells": cells, "normalizer_97": str(normalizer), "group_step": str(step),
            "sample_count": len(samples)}


def classify_big_trade(trade: Trade, thresholds: dict[str, str]) -> str | None:
    n = trade.notional
    # Thresholds are server configuration, quoted in USDT.
    if n >= Decimal(thresholds["institutional"]):
        return "institutional"
    if n >= Decimal(thresholds["very_large"]):
        return "very_large"
    if n >= Decimal(thresholds["large"]):
        return "large"
    return None
