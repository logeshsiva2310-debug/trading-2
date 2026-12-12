from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, Protocol, TypeAlias

Side = Literal["Buy", "Sell"]


@dataclass(frozen=True, slots=True)
class Trade:
    exchange: str
    symbol: str
    id: str
    ts: int
    price: Decimal
    size: Decimal
    takerSide: Side

    @property
    def notional(self) -> Decimal:
        return self.price * self.size


@dataclass(frozen=True, slots=True)
class BookSnapshot:
    exchange: str
    symbol: str
    ts: int
    update_id: int
    bids: tuple[tuple[Decimal, Decimal], ...]
    asks: tuple[tuple[Decimal, Decimal], ...]


@dataclass(frozen=True, slots=True)
class BookDelta:
    exchange: str
    symbol: str
    ts: int
    update_id: int
    bids: tuple[tuple[Decimal, Decimal], ...]
    asks: tuple[tuple[Decimal, Decimal], ...]


@dataclass(frozen=True, slots=True)
class Candle:
    exchange: str
    symbol: str
    timeframe: str
    start_ts: int
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    buy_volume: Decimal
    sell_volume: Decimal
    flow_complete: bool


@dataclass(frozen=True, slots=True)
class Instrument:
    symbol: str
    status: str
    contract_type: str
    base_coin: str
    quote_coin: str
    settle_coin: str
    tick_size: Decimal
    qty_step: Decimal
    size_unit: str


class ExchangeAdapter(Protocol):
    name: str

    async def get_instrument(self, symbol: str) -> Instrument: ...
    async def stream(self, symbol: str): ...
    async def fetch_recent_trades(self, symbol: str, limit: int) -> list[Trade]: ...
    async def fetch_klines(self, symbol: str, interval: str, limit: int) -> list[dict]: ...


MarketEvent: TypeAlias = Trade | BookSnapshot | BookDelta
