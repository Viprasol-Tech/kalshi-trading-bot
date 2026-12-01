"""Tests for the Kalshi Trade API v2 order path and fixed-point parsing.

All HTTP is mocked with respx; no network, no real credentials. Mocked
responses follow the documented schemas and examples on docs.kalshi.com
(OpenAPI 3.38.0); they were not captured from the live demo exchange.
"""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from kalshi_bot.exchange.auth import build_auth_headers, load_private_key, signature_message
from kalshi_bot.exchange.client import KalshiClient
from kalshi_bot.exchange.fixed_point import (
    PriceRange,
    dollars_to_cents,
    format_count,
    format_price,
    snap_price,
    to_decimal,
)
from kalshi_bot.exchange.models import (
    Action,
    BookSide,
    Market,
    Order,
    OrderRequest,
    OrderType,
    Position,
    SelfTradePrevention,
    Side,
    TimeInForce,
)

DEMO = "https://external-api.demo.kalshi.co/trade-api/v2"

# A tapered grid: 0.001 ticks in the tails, whole cents in the middle.
TAPERED = [
    PriceRange(start=Decimal("0"), end=Decimal("0.10"), step=Decimal("0.001")),
    PriceRange(start=Decimal("0.10"), end=Decimal("0.90"), step=Decimal("0.01")),
    PriceRange(start=Decimal("0.90"), end=Decimal("1"), step=Decimal("0.001")),
]


def _order(action: Action, side: Side, cents: int, **kw: object) -> OrderRequest:
    price = {"yes_price": cents} if side is Side.YES else {"no_price": cents}
    return OrderRequest(ticker="T", action=action, side=side, count=10, **price, **kw)  # type: ignore[arg-type]


# --- Order payload ---------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "side", "cents", "book_side", "price"),
    [
        (Action.BUY, Side.YES, 56, "bid", "0.5600"),
        (Action.SELL, Side.YES, 56, "ask", "0.5600"),
        (Action.BUY, Side.NO, 44, "ask", "0.5600"),  # buy NO at x = ask at 1 - x
        (Action.SELL, Side.NO, 44, "bid", "0.5600"),
    ],
)
def test_v2_payload_maps_direction_to_yes_book(
    action: Action, side: Side, cents: int, book_side: str, price: str
) -> None:
    payload = _order(action, side, cents).to_v2_payload()
    assert payload == {
        "ticker": "T",
        "side": book_side,
        "count": "10.00",
        "price": price,
        "time_in_force": "good_till_canceled",
        "self_trade_prevention_type": "taker_at_cross",
    }


def test_v2_payload_has_no_legacy_fields() -> None:
    payload = _order(Action.BUY, Side.YES, 40).to_v2_payload()
    for legacy in ("action", "type", "yes_price", "no_price"):
        assert legacy not in payload


def test_v2_payload_optional_fields() -> None:
    payload = _order(
        Action.SELL,
        Side.YES,
        60,
        time_in_force=TimeInForce.IMMEDIATE_OR_CANCEL,
        self_trade_prevention_type=SelfTradePrevention.MAKER,
        client_order_id="abc-1",
        post_only=False,
        reduce_only=True,
        order_group_id="grp-9",
    ).to_v2_payload()
    assert payload["time_in_force"] == "immediate_or_cancel"
    assert payload["self_trade_prevention_type"] == "maker"
    assert payload["client_order_id"] == "abc-1"
    assert payload["post_only"] is False
    assert payload["reduce_only"] is True
    assert payload["order_group_id"] == "grp-9"


def test_v2_payload_rejects_market_orders() -> None:
    order = _order(Action.BUY, Side.YES, 40, type=OrderType.MARKET)
    with pytest.raises(ValueError, match="no market orders"):
        order.to_v2_payload()


def test_v2_payload_requires_price_for_its_side() -> None:
    order = OrderRequest(ticker="T", action=Action.BUY, side=Side.NO, count=1, yes_price=40)
    with pytest.raises(ValueError, match="no_price"):
        order.to_v2_payload()


def test_reduce_only_requires_ioc() -> None:
    with pytest.raises(ValueError, match="immediate_or_cancel"):
        _order(Action.SELL, Side.YES, 60, reduce_only=True).to_v2_payload()


def test_v2_payload_checks_tick_grid() -> None:
    assert _order(Action.BUY, Side.YES, 56).to_v2_payload(TAPERED)["price"] == "0.5600"
    coarse = [PriceRange(start=Decimal("0"), end=Decimal("1"), step=Decimal("0.02"))]
    with pytest.raises(ValueError, match="tick grid"):
        _order(Action.BUY, Side.YES, 55).to_v2_payload(coarse)


# --- Fixed-point helpers ---------------------------------------------------


def test_format_count_and_price() -> None:
    assert format_count(Decimal("2.5")) == "2.50"
    assert format_count(Decimal("0.01")) == "0.01"
    assert format_price(Decimal("0.056")) == "0.0560"
    for bad in ("0", "0.001", "-1"):
        with pytest.raises(ValueError):
            format_count(Decimal(bad))
    with pytest.raises(ValueError):
        format_price(Decimal("0.12345"))


def test_to_decimal_is_exact_and_refuses_floats() -> None:
    assert to_decimal("0.1") + to_decimal("0.2") == Decimal("0.3")
    with pytest.raises(TypeError):
        to_decimal(0.1)


def test_dollars_to_cents_rounding() -> None:
    assert dollars_to_cents(Decimal("0.0550")) == 5
    assert dollars_to_cents(Decimal("0.0550"), round_up=True) == 6
    assert dollars_to_cents(Decimal("0.5600"), round_up=True) == 56


def test_snap_price_to_tapered_grid() -> None:
    assert snap_price(Decimal("0.0555"), TAPERED) == Decimal("0.055")
    assert snap_price(Decimal("0.0555"), TAPERED, round_up=True) == Decimal("0.056")
    assert snap_price(Decimal("0.555"), TAPERED) == Decimal("0.55")
    assert snap_price(Decimal("0.9555"), TAPERED, round_up=True) == Decimal("0.956")
    with pytest.raises(ValueError):
        snap_price(Decimal("1.5"), TAPERED)


# --- Response parsing ------------------------------------------------------

V2_MARKET = {
    "ticker": "KXBTC-26DEC31-T100000",
    "event_ticker": "KXBTC-26DEC31",
    "status": "active",
    "yes_bid_dollars": "0.0550",
    "yes_ask_dollars": "0.0560",
    "no_bid_dollars": "0.9440",
    "no_ask_dollars": "0.9450",
    "last_price_dollars": "0.0550",
    "volume_fp": "1234.50",
    "open_interest_fp": "99.99",
    "price_level_structure": "tapered_deci_cent",
    "price_ranges": [
        {"start": "0.0000", "end": "0.1000", "step": "0.0010"},
        {"start": "0.1000", "end": "0.9000", "step": "0.0100"},
        {"start": "0.9000", "end": "1.0000", "step": "0.0010"},
    ],
}


def test_market_parses_fixed_point_and_derives_cents() -> None:
    m = Market.model_validate(V2_MARKET)
    assert m.yes_bid_dollars == Decimal("0.0550")
    assert m.yes_ask_dollars == Decimal("0.0560")
    assert m.volume_fp == Decimal("1234.50")
    # Sub-cent quotes round outward: bids down, asks up.
    assert (m.yes_bid, m.yes_ask, m.no_bid, m.no_ask) == (5, 6, 94, 95)
    assert m.last_price == 5
    assert (m.volume, m.open_interest) == (1234, 99)
    assert m.price_ranges[0].step == Decimal("0.001")
    assert snap_price(m.yes_bid_dollars, m.price_ranges) == m.yes_bid_dollars


def test_market_keeps_explicit_cents() -> None:
    assert Market(ticker="T", yes_bid=40, yes_ask=44).yes_ask == 44


def test_position_from_v2_fractional_no_position() -> None:
    pos = Position.model_validate(
        {
            "ticker": "T",
            "position_fp": "-2.50",
            "market_exposure_dollars": "1.0050",
            "realized_pnl_dollars": "-0.1250",
        }
    )
    assert pos.position_fp == Decimal("-2.50")
    assert pos.position == -2  # truncated toward zero
    assert pos.market_exposure == 101  # cost rounds up
    assert pos.realized_pnl == -13  # P&L rounds down
    # NO bought at 40.2c each -> YES-equivalent entry of 59.8c.
    assert pos.avg_price == pytest.approx(59.8)


def test_position_from_v2_long_yes() -> None:
    pos = Position.model_validate(
        {"ticker": "T", "position_fp": "10.00", "market_exposure_dollars": "4.0000"}
    )
    assert pos.position == 10
    assert pos.avg_price == pytest.approx(40.0)
    assert pos.unrealized_pnl(mark_price=45) == 50


def test_order_parses_v2_fields() -> None:
    order = Order.model_validate(
        {
            "order_id": "o1",
            "ticker": "T",
            "outcome_side": "no",
            "book_side": "ask",
            "status": "resting",
            "yes_price_dollars": "0.5600",
            "initial_count_fp": "10.00",
            "fill_count_fp": "2.50",
            "remaining_count_fp": "7.50",
        }
    )
    assert order.book_side is BookSide.ASK
    assert order.outcome_side is Side.NO
    assert order.fill_count_fp + order.remaining_count_fp == order.initial_count_fp  # type: ignore[operator]


# --- Client (mocked HTTP) --------------------------------------------------


def _verify(key: ed25519.Ed25519PrivateKey, request: httpx.Request) -> None:
    """Assert the request carries a valid Ed25519 signature over its path."""
    ts = int(request.headers["KALSHI-ACCESS-TIMESTAMP"])
    message = signature_message(ts, request.method, request.url.path)
    sig = base64.b64decode(request.headers["KALSHI-ACCESS-SIGNATURE"])
    key.public_key().verify(sig, message.encode())  # raises if invalid


@respx.mock
async def test_create_order_posts_v2_body_and_parses_ack() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    route = respx.post(f"{DEMO}/portfolio/events/orders").mock(
        return_value=httpx.Response(
            201,
            json={
                "order_id": "o-1",
                "client_order_id": "c-1",
                "fill_count": "0.00",
                "remaining_count": "10.00",
                "ts_ms": 1715793600123,
            },
        )
    )
    legacy = respx.post(f"{DEMO}/portfolio/orders").mock(return_value=httpx.Response(410))
    order = _order(Action.BUY, Side.NO, 44, client_order_id="c-1")
    async with KalshiClient(DEMO, api_key_id="test-key-id", private_key=key) as client:
        result = await client.create_order(order, price_ranges=TAPERED)

    assert route.called and not legacy.called
    sent = route.calls.last.request
    assert json.loads(sent.content) == {
        "ticker": "T",
        "side": "ask",
        "count": "10.00",
        "price": "0.5600",
        "time_in_force": "good_till_canceled",
        "self_trade_prevention_type": "taker_at_cross",
        "client_order_id": "c-1",
    }
    assert sent.headers["KALSHI-ACCESS-KEY"] == "test-key-id"
    _verify(key, sent)
    assert result.order_id == "o-1"
    assert result.book_side is BookSide.ASK
    assert result.yes_price_dollars == Decimal("0.56")
    assert result.remaining_count_fp == Decimal("10")


@respx.mock
async def test_cancel_order_uses_v2_route_and_signs_path_without_query() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    route = respx.delete(f"{DEMO}/portfolio/events/orders/o-1").mock(
        return_value=httpx.Response(200, json={"order_id": "o-1", "reduced_by": "7.50", "ts_ms": 1})
    )
    async with KalshiClient(DEMO, api_key_id="test-key-id", private_key=key) as client:
        reduced = await client.cancel_order("o-1", ticker="T")

    assert reduced == Decimal("7.50")
    sent = route.calls.last.request
    assert sent.url.params["market_ticker"] == "T"
    _verify(key, sent)  # signed path excludes ?market_ticker=...


@respx.mock
async def test_reads_parse_fixed_point_responses() -> None:
    respx.get(f"{DEMO}/markets/T").mock(
        return_value=httpx.Response(200, json={"market": V2_MARKET})
    )
    respx.get(f"{DEMO}/markets/T/orderbook").mock(
        return_value=httpx.Response(
            200,
            json={"orderbook_fp": {"yes_dollars": [["0.0550", "3.00"]], "no_dollars": []}},
        )
    )
    respx.get(f"{DEMO}/portfolio/positions").mock(
        return_value=httpx.Response(
            200,
            json={
                "market_positions": [
                    {"ticker": "T", "position_fp": "3.00", "market_exposure_dollars": "0.1650"}
                ],
                "event_positions": [],
            },
        )
    )
    async with KalshiClient(DEMO) as client:
        market = await client.get_market("T")
        book = await client.get_orderbook("T")
        positions = await client.get_positions()

    assert market.yes_ask_dollars == Decimal("0.0560")
    assert book["yes_dollars"] == [["0.0550", "3.00"]]
    assert positions[0].position == 3
    assert positions[0].avg_price == pytest.approx(5.5)


# --- Key loading -----------------------------------------------------------


def test_load_ed25519_key_and_sign(tmp_path: Path) -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    pem = tmp_path / "k.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    loaded = load_private_key(pem)
    assert isinstance(loaded, ed25519.Ed25519PrivateKey)
    headers = build_auth_headers("id", loaded, 1700000000000, "POST", "/trade-api/v2/x")
    message = signature_message(1700000000000, "POST", "/trade-api/v2/x")
    key.public_key().verify(base64.b64decode(headers["KALSHI-ACCESS-SIGNATURE"]), message.encode())


def test_load_rejects_unsupported_key_type(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    pem = tmp_path / "ec.pem"
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    with pytest.raises(TypeError, match="Ed25519 or RSA"):
        load_private_key(pem)
