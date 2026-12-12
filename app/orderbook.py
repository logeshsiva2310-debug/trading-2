from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from app.models import BookDelta, BookSnapshot


class BookResyncRequired(RuntimeError):
    """The local book cannot be trusted; the transport must reconnect for a snapshot."""


@dataclass
class OrderBook:
    symbol: str
    exchange: str = "bybit"
    bids: dict[Decimal, Decimal] = field(default_factory=dict)
    asks: dict[Decimal, Decimal] = field(default_factory=dict)
    update_id: int | None = None
    ts: int | None = None
    synced: bool = False
    reason: str = "awaiting snapshot"

    @staticmethod
    def _levels(raw: tuple[tuple[Decimal, Decimal], ...]) -> dict[Decimal, Decimal]:
        levels: dict[Decimal, Decimal] = {}
        for price, qty in raw:
            if price <= 0 or qty < 0:
                raise BookResyncRequired("invalid non-positive price or negative quantity")
            if qty > 0:
                levels[price] = qty
        return levels

    @staticmethod
    def _validate(bids: dict[Decimal, Decimal], asks: dict[Decimal, Decimal]) -> None:
        if not bids or not asks:
            raise BookResyncRequired("empty bid or ask side")
        best_bid = max(bids)
        best_ask = min(asks)
        if best_bid >= best_ask:
            raise BookResyncRequired(f"crossed/inconsistent book: bid {best_bid} >= ask {best_ask}")

    def apply_snapshot(self, event: BookSnapshot) -> bool:
        if event.symbol != self.symbol:
            raise ValueError("snapshot symbol mismatch")
        try:
            bids = self._levels(event.bids)
            asks = self._levels(event.asks)
            self._validate(bids, asks)
        except BookResyncRequired as exc:
            self.synced = False
            self.reason = str(exc)
            raise
        self.bids, self.asks = bids, asks
        self.update_id = event.update_id
        self.ts = event.ts
        self.synced = True
        self.reason = "synchronised"
        return True

    def apply_delta(self, event: BookDelta) -> bool:
        if event.symbol != self.symbol:
            raise ValueError("delta symbol mismatch")
        if not self.synced or self.update_id is None:
            self.reason = "delta received before snapshot"
            raise BookResyncRequired(self.reason)
        if event.update_id <= self.update_id:
            return False  # duplicate or stale update
        if event.update_id != self.update_id + 1:
            self.synced = False
            self.reason = f"order-book update gap: expected {self.update_id + 1}, received {event.update_id}"
            raise BookResyncRequired(self.reason)

        bids, asks = self.bids.copy(), self.asks.copy()
        for price, qty in event.bids:
            if price <= 0 or qty < 0:
                self.synced = False
                self.reason = "invalid bid delta"
                raise BookResyncRequired(self.reason)
            if qty == 0:
                bids.pop(price, None)
            else:
                bids[price] = qty  # exchange delta quantity is absolute, not additive
        for price, qty in event.asks:
            if price <= 0 or qty < 0:
                self.synced = False
                self.reason = "invalid ask delta"
                raise BookResyncRequired(self.reason)
            if qty == 0:
                asks.pop(price, None)
            else:
                asks[price] = qty
        try:
            self._validate(bids, asks)
        except BookResyncRequired as exc:
            self.synced = False
            self.reason = str(exc)
            raise
        self.bids, self.asks = bids, asks
        self.update_id = event.update_id
        self.ts = event.ts
        return True

    def invalidate(self, reason: str) -> None:
        self.synced = False
        self.reason = reason

    def top(self, depth: int = 50) -> dict:
        if not self.synced:
            return {"synced": False, "reason": self.reason, "bids": [], "asks": []}
        return {
            "synced": True,
            "update_id": self.update_id,
            "ts": self.ts,
            "bids": [[str(p), str(q)] for p, q in sorted(self.bids.items(), reverse=True)[:depth]],
            "asks": [[str(p), str(q)] for p, q in sorted(self.asks.items())[:depth]],
            "best_bid": str(max(self.bids)),
            "best_ask": str(min(self.asks)),
        }
