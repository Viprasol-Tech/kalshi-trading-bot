"""Async Kalshi REST client (Trade API v2) with signed requests.

Wraps the public market-data endpoints and the authenticated portfolio/trading
endpoints under ``/trade-api/v2``. Auth headers are attached automatically to
every request via an httpx event hook. Orders use the v2 write endpoints
(``/portfolio/events/orders``); the legacy ``/portfolio/orders`` writes return
``410 Gone`` since June 2026.

Example:
    ```python
    from kalshi_bot.config import load_settings
    from kalshi_bot.exchange.client import KalshiClient

    settings = load_settings()
    async with KalshiClient.from_settings(settings) as client:
        balance = await client.get_balance()
        markets = await client.get_markets(status="open", limit=10)
    ```

Part of the Kalshi Trading Bot by Viprasol Tech Private Limited.
"""

from __future__ import annotations

import time
from decimal import Decimal
from types import TracebackType
from typing import Any
from urllib.parse import urlsplit

import httpx

from kalshi_bot.config import Settings
from kalshi_bot.exchange.auth import KalshiPrivateKey, build_auth_headers, load_private_key
from kalshi_bot.exchange.fixed_point import PriceRange, to_decimal
from kalshi_bot.exchange.models import (
    Balance,
    Market,
    Order,
    OrderRequest,
    Position,
)

API_PREFIX = "/trade-api/v2"


class KalshiError(RuntimeError):
    """Raised when the Kalshi API returns an error response."""

    def __init__(self, status_code: int, body: str) -> None:
        super().__init__(f"Kalshi API error {status_code}: {body}")
        self.status_code = status_code
        self.body = body


class KalshiClient:
    """Async REST client for the Kalshi trading API."""

    def __init__(
        self,
        base_url: str,
        api_key_id: str | None = None,
        private_key: KalshiPrivateKey | None = None,
        timeout: float = 10.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key_id = api_key_id
        self._private_key = private_key
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=timeout,
            event_hooks={"request": [self._sign_request]},
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> KalshiClient:
        """Build a client from :class:`~kalshi_bot.config.Settings`.

        Loads the private key only when an API key ID is configured, so the
        client can still be used for public market data without credentials.
        """
        private_key = None
        if settings.api_key_id:
            private_key = load_private_key(settings.private_key_path)
        return cls(
            base_url=settings.rest_base_url,
            api_key_id=settings.api_key_id or None,
            private_key=private_key,
            timeout=settings.request_timeout,
        )

    @property
    def authenticated(self) -> bool:
        """Whether credentials are present for signed requests."""
        return self._api_key_id is not None and self._private_key is not None

    async def _sign_request(self, request: httpx.Request) -> None:
        """httpx event hook: attach Kalshi auth headers to every request.

        The signed path includes the ``/trade-api/v2`` prefix and excludes the
        query string.
        """
        if not self.authenticated:
            return
        assert self._api_key_id is not None and self._private_key is not None
        path = urlsplit(str(request.url)).path
        timestamp_ms = int(time.time() * 1000)
        headers = build_auth_headers(
            self._api_key_id, self._private_key, timestamp_ms, request.method, path
        )
        request.headers.update(headers)

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        # httpx joins relative paths to base_url; do not append the API prefix twice.
        suffix = path if self._base_url.endswith(API_PREFIX) else API_PREFIX + path
        response = await self._client.request(method, suffix, **kwargs)
        if response.is_error:
            raise KalshiError(response.status_code, response.text)
        return response.json()  # type: ignore[no-any-return]

    # --- Market data (public) -------------------------------------------

    async def get_markets(self, **params: Any) -> list[Market]:
        """List markets. Filter by ``status``, ``event_ticker``, ``series_ticker``, ``limit``."""
        data = await self._request("GET", "/markets", params=params)
        return [Market.model_validate(m) for m in data.get("markets", [])]

    async def get_market(self, ticker: str) -> Market:
        """Fetch a single market by ticker."""
        data = await self._request("GET", f"/markets/{ticker}")
        return Market.model_validate(data["market"])

    async def get_orderbook(self, ticker: str, depth: int | None = None) -> dict[str, Any]:
        """Fetch the order book for a market.

        Returns Kalshi's ``orderbook_fp``: ``yes_dollars`` / ``no_dollars`` lists
        of ``[price_dollars, count_fp]`` string pairs (bids on each leg).
        """
        params = {"depth": depth} if depth is not None else {}
        data = await self._request("GET", f"/markets/{ticker}/orderbook", params=params)
        return data.get("orderbook_fp", {})  # type: ignore[no-any-return]

    # --- Portfolio / trading (authenticated) ----------------------------

    async def get_balance(self) -> Balance:
        """Get the portfolio cash balance (in cents)."""
        data = await self._request("GET", "/portfolio/balance")
        return Balance.model_validate(data)

    async def get_positions(self, **params: Any) -> list[Position]:
        """List open positions."""
        data = await self._request("GET", "/portfolio/positions", params=params)
        return [Position.model_validate(p) for p in data.get("market_positions", [])]

    async def create_order(
        self, order: OrderRequest, price_ranges: list[PriceRange] | None = None
    ) -> Order:
        """Create an order (``POST /portfolio/events/orders``, create-order-v2).

        A returned order was *accepted*, not necessarily resting: check
        ``remaining_count_fp`` (IOC/FOK leftovers are already cancelled).
        """
        payload = order.to_v2_payload(price_ranges)
        ack = await self._request("POST", "/portfolio/events/orders", json=payload)
        return Order.model_validate(
            {
                "order_id": ack["order_id"],
                "ticker": order.ticker,
                "client_order_id": ack.get("client_order_id"),
                "book_side": payload["side"],
                "yes_price_dollars": payload["price"],
                "initial_count_fp": payload["count"],
                "fill_count_fp": ack["fill_count"],
                "remaining_count_fp": ack["remaining_count"],
            }
        )

    async def cancel_order(self, order_id: str, ticker: str | None = None) -> Decimal:
        """Cancel an order (``DELETE /portfolio/events/orders/{id}``).

        Pass the market ``ticker`` so Kalshi routes to the right exchange shard.
        Returns the number of contracts cancelled.
        """
        params = {"market_ticker": ticker} if ticker else {}
        data = await self._request("DELETE", f"/portfolio/events/orders/{order_id}", params=params)
        return to_decimal(data["reduced_by"])

    async def get_orders(self, **params: Any) -> list[Order]:
        """List orders, optionally filtered by ``ticker``/``status``."""
        data = await self._request("GET", "/portfolio/orders", params=params)
        return [Order.model_validate(o) for o in data.get("orders", [])]

    # --- Lifecycle ------------------------------------------------------

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    async def __aenter__(self) -> KalshiClient:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()
