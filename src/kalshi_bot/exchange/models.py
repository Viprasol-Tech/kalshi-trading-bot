"""Typed data models for Kalshi API objects.

These cover the subset used by the framework. Strategies work in integer
**cents** (1-99); Kalshi Trade API v2 speaks fixed-point strings (``*_dollars``
prices, ``*_fp`` counts), which are parsed exactly with ``Decimal`` here and
converted at the boundary. Orders go out via :meth:`OrderRequest.to_v2_payload`
(``POST /portfolio/events/orders``).

Part of the Kalshi Trading Bot by Viprasol Tech Private Limited.
"""

from __future__ import annotations

from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, model_validator

from kalshi_bot.exchange.fixed_point import (
    PriceRange,
    dollars_to_cents,
    format_count,
    format_price,
    snap_price,
    to_decimal,
)


class Side(str, Enum):
    """Contract side."""

    YES = "yes"
    NO = "no"


class Action(str, Enum):
    """Order action."""

    BUY = "buy"
    SELL = "sell"


class OrderType(str, Enum):
    """Supported order types."""

    LIMIT = "limit"
    MARKET = "market"


class TimeInForce(str, Enum):
    """Order time-in-force."""

    GOOD_TILL_CANCELED = "good_till_canceled"
    IMMEDIATE_OR_CANCEL = "immediate_or_cancel"
    FILL_OR_KILL = "fill_or_kill"


class BookSide(str, Enum):
    """V2 single-book side, always quoted on the YES leg."""

    BID = "bid"  # buy YES (or sell NO)
    ASK = "ask"  # sell YES (or buy NO)


class SelfTradePrevention(str, Enum):
    """V2 self-trade prevention mode (required on every order)."""

    TAKER_AT_CROSS = "taker_at_cross"
    MAKER = "maker"


class Market(BaseModel):
    """A tradable Kalshi market."""

    ticker: str
    event_ticker: str | None = None
    title: str | None = None
    status: str | None = None
    # Exact v2 fixed-point fields (the source of truth).
    yes_bid_dollars: Decimal | None = None
    yes_ask_dollars: Decimal | None = None
    no_bid_dollars: Decimal | None = None
    no_ask_dollars: Decimal | None = None
    last_price_dollars: Decimal | None = None
    volume_fp: Decimal | None = None
    open_interest_fp: Decimal | None = None
    price_ranges: list[PriceRange] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _derive_cents(cls, data: Any) -> Any:
        """Fill the integer-cent fields strategies use from the v2 fields.

        Sub-cent quotes are rounded outward (bids down, asks up) so a derived
        quote is never better than the real one; whole cents are on every grid.
        """
        if not isinstance(data, dict):
            return data
        data = dict(data)
        for name, round_up in (
            ("yes_bid", False),
            ("yes_ask", True),
            ("no_bid", False),
            ("no_ask", True),
            ("last_price", False),
        ):
            src = data.get(f"{name}_dollars")
            if data.get(name) is None and src is not None:
                data[name] = dollars_to_cents(to_decimal(src), round_up=round_up)
        for name in ("volume", "open_interest"):
            src = data.get(f"{name}_fp")
            if data.get(name) is None and src is not None:
                data[name] = int(to_decimal(src))
        return data

    # Integer-cent views used by strategies (derived from the fields above).
    yes_bid: int | None = None
    yes_ask: int | None = None
    no_bid: int | None = None
    no_ask: int | None = None
    last_price: int | None = None
    volume: int | None = None
    open_interest: int | None = None


class OrderRequest(BaseModel):
    """Payload for creating an order (``POST /portfolio/orders``)."""

    ticker: str
    action: Action
    side: Side
    count: int = Field(gt=0, description="Number of contracts.")
    type: OrderType = OrderType.LIMIT
    yes_price: int | None = Field(default=None, ge=1, le=99)
    no_price: int | None = Field(default=None, ge=1, le=99)
    time_in_force: TimeInForce | None = None
    self_trade_prevention_type: SelfTradePrevention = SelfTradePrevention.TAKER_AT_CROSS
    reduce_only: bool | None = None
    order_group_id: str | None = None
    client_order_id: str | None = None
    post_only: bool | None = None

    def to_payload(self) -> dict[str, object]:
        """Serialise the order intent (integer cents), omitting unset fields.

        This is the framework's internal shape, used for logs and simulation.
        The exchange body is :meth:`to_v2_payload`.
        """
        return self.model_dump(exclude_none=True, mode="json")

    def to_v2_payload(self, price_ranges: list[PriceRange] | None = None) -> dict[str, object]:
        """Build the ``POST /portfolio/events/orders`` (create-order-v2) body.

        V2 quotes everything on the YES leg: buy YES at ``p`` is ``bid`` at
        ``p``; sell YES is ``ask``; buy NO at ``q`` is ``ask`` at ``1 - q``;
        sell NO at ``q`` is ``bid`` at ``1 - q``. Kalshi has no market orders.
        Pass the market's ``price_ranges`` to reject off-grid prices locally.
        """
        if self.type is not OrderType.LIMIT:
            raise ValueError(
                "Kalshi has no market orders; send a limit price with immediate_or_cancel."
            )
        cents = self.yes_price if self.side is Side.YES else self.no_price
        if cents is None:
            raise ValueError(f"A {self.side.value} order needs {self.side.value}_price.")
        leg_price = Decimal(cents) / 100
        yes_price = leg_price if self.side is Side.YES else 1 - leg_price
        if price_ranges and snap_price(yes_price, price_ranges) != yes_price:
            raise ValueError(f"Price {yes_price} is off the market's tick grid.")
        tif = self.time_in_force or TimeInForce.GOOD_TILL_CANCELED
        if self.reduce_only and tif is not TimeInForce.IMMEDIATE_OR_CANCEL:
            raise ValueError("reduce_only requires time_in_force=immediate_or_cancel.")
        buys_yes = (self.action is Action.BUY) == (self.side is Side.YES)
        payload: dict[str, object] = {
            "ticker": self.ticker,
            "side": (BookSide.BID if buys_yes else BookSide.ASK).value,
            "count": format_count(Decimal(self.count)),
            "price": format_price(yes_price),
            "time_in_force": tif.value,
            "self_trade_prevention_type": self.self_trade_prevention_type.value,
        }
        optional = {
            "client_order_id": self.client_order_id,
            "post_only": self.post_only,
            "reduce_only": self.reduce_only,
            "order_group_id": self.order_group_id,
        }
        payload.update({k: v for k, v in optional.items() if v is not None})
        return payload


class Order(BaseModel):
    """An order as returned by Kalshi (v2 fixed-point fields)."""

    order_id: str
    ticker: str
    client_order_id: str | None = None
    status: str | None = None
    outcome_side: Side | None = None
    book_side: BookSide | None = None
    yes_price_dollars: Decimal | None = None
    initial_count_fp: Decimal | None = None
    fill_count_fp: Decimal | None = None
    remaining_count_fp: Decimal | None = None


class Position(BaseModel):
    """A market position.

    ``position`` is signed: positive means net-long YES contracts, negative
    means net-short (equivalently long NO). ``avg_price`` is the average entry
    in YES-price cents, used for mark-to-market PnL.

    Kalshi v2 responses (``position_fp``, ``market_exposure_dollars``,
    ``realized_pnl_dollars``) are converted on load. ``position_fp`` keeps the
    exact, possibly fractional count; ``position`` truncates it toward zero so
    the integer view never overstates what you hold.
    """

    ticker: str
    position_fp: Decimal | None = None
    position: int = 0
    market_exposure: int = 0
    realized_pnl: int = 0
    avg_price: float = 0.0

    @model_validator(mode="before")
    @classmethod
    def _from_v2(cls, data: Any) -> Any:
        if not isinstance(data, dict) or data.get("position_fp") is None:
            return data
        data = dict(data)
        qty = to_decimal(data["position_fp"])
        data["position"] = int(qty)  # truncates toward zero
        exposure = to_decimal(data.get("market_exposure_dollars") or "0")
        # Cents views: cost rounds up, P&L rounds down; avg_price uses exact values.
        data.setdefault("market_exposure", dollars_to_cents(exposure, round_up=True))
        realized = data.get("realized_pnl_dollars")
        if realized is not None:
            data.setdefault("realized_pnl", dollars_to_cents(to_decimal(realized)))
        if qty and "avg_price" not in data:
            # Exposure is the cost of the held leg; express it as a YES price.
            leg_cents = exposure * 100 / abs(qty)
            data["avg_price"] = float(leg_cents if qty > 0 else 100 - leg_cents)
        return data

    @property
    def is_flat(self) -> bool:
        """True when there is no open position."""
        return self.position == 0

    def unrealized_pnl(self, mark_price: int) -> int:
        """Mark-to-market unrealized PnL in cents at ``mark_price``."""
        return round((mark_price - self.avg_price) * self.position)


class Fill(BaseModel):
    """A trade execution (one order may produce several fills)."""

    ticker: str
    side: Side
    action: Action
    count: int = Field(gt=0)
    price: int = Field(ge=1, le=99, description="Execution price in cents.")
    order_id: str | None = None
    trade_id: str | None = None

    @property
    def notional_cents(self) -> int:
        """Cash value of the fill in cents."""
        return self.price * self.count

    @property
    def signed_count(self) -> int:
        """Position delta: positive for buys, negative for sells."""
        return self.count if self.action is Action.BUY else -self.count


class OrderBookLevel(BaseModel):
    """A single price level in an order book."""

    price: int = Field(ge=1, le=99)
    count: int = Field(ge=0)


class OrderBook(BaseModel):
    """A two-sided order book snapshot for a market.

    Kalshi quotes YES and NO books separately; both are expressed in YES-price
    terms here for convenience (a NO bid at ``p`` is a YES ask at ``100 - p``).
    """

    ticker: str
    yes: list[OrderBookLevel] = Field(default_factory=list)
    no: list[OrderBookLevel] = Field(default_factory=list)

    @property
    def best_yes_bid(self) -> int | None:
        """Highest YES bid price, or None if the YES book is empty."""
        return max((lvl.price for lvl in self.yes), default=None)

    @property
    def best_yes_ask(self) -> int | None:
        """Lowest YES ask, derived from the best NO bid (``100 - no_bid``)."""
        best_no = max((lvl.price for lvl in self.no), default=None)
        return None if best_no is None else 100 - best_no

    @property
    def mid_price(self) -> float | None:
        """Mid-price between best YES bid and ask, or None if either is absent."""
        bid, ask = self.best_yes_bid, self.best_yes_ask
        if bid is None or ask is None:
            return None
        return (bid + ask) / 2.0

    @property
    def spread(self) -> int | None:
        """Bid-ask spread in cents, or None if either side is absent."""
        bid, ask = self.best_yes_bid, self.best_yes_ask
        if bid is None or ask is None:
            return None
        return ask - bid


class Balance(BaseModel):
    """Portfolio cash balance (in cents)."""

    balance: int = 0

    @property
    def balance_dollars(self) -> float:
        """Cash balance converted to dollars."""
        return self.balance / 100.0


class Portfolio(BaseModel):
    """Aggregate view of cash plus open positions."""

    balance_cents: int = 0
    positions: list[Position] = Field(default_factory=list)

    def position_for(self, ticker: str) -> Position | None:
        """Return the position for ``ticker``, or None if flat."""
        for pos in self.positions:
            if pos.ticker == ticker:
                return pos
        return None

    def market_value_cents(self, marks: dict[str, int]) -> int:
        """Total mark-to-market equity in cents given ``{ticker: price}`` marks."""
        equity = self.balance_cents
        for pos in self.positions:
            mark = marks.get(pos.ticker)
            if mark is not None:
                equity += pos.position * mark
        return equity
