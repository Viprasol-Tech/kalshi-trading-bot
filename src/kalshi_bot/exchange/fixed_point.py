"""Fixed-point helpers for Kalshi Trade API v2.

Kalshi sends prices as dollar strings (``*_dollars``, up to 4 decimals on
requests, up to 6 on responses) and contract counts as strings (``*_fp``,
2 decimals, minimum 0.01). Everything here uses :class:`~decimal.Decimal` so no
value ever passes through a float.

References:
    https://docs.kalshi.com/getting_started/fixed_point_migration

Part of the Kalshi Trading Bot by Viprasol Tech Private Limited.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from pydantic import BaseModel

CENT = Decimal("0.01")
PRICE_PLACES = Decimal("0.0001")
COUNT_PLACES = Decimal("0.01")


def to_decimal(value: object) -> Decimal:
    """Parse a fixed-point string (or int) exactly. Floats are rejected."""
    if isinstance(value, float):
        raise TypeError("Refusing to parse a float as fixed-point; pass a string.")
    return Decimal(str(value))


def format_price(price: Decimal) -> str:
    """Format a dollar price for a request body, e.g. ``"0.5600"``."""
    if price != price.quantize(PRICE_PLACES):
        raise ValueError(f"Price {price} has more than 4 decimal places.")
    return str(price.quantize(PRICE_PLACES))


def format_count(count: Decimal) -> str:
    """Format a contract count for a request body, e.g. ``"10.00"``."""
    if count < COUNT_PLACES or count != count.quantize(COUNT_PLACES):
        raise ValueError(f"Count {count} must be >= 0.01 in steps of 0.01.")
    return str(count.quantize(COUNT_PLACES))


def dollars_to_cents(dollars: Decimal, *, round_up: bool = False) -> int:
    """Convert dollars to whole cents, rounding sub-cent values down (or up)."""
    return int((dollars * 100).to_integral_value(ROUND_CEILING if round_up else ROUND_FLOOR))


class PriceRange(BaseModel):
    """One ``{start, end, step}`` band of a market's ``price_ranges`` tick grid."""

    start: Decimal
    end: Decimal
    step: Decimal


def snap_price(price: Decimal, ranges: list[PriceRange], *, round_up: bool = False) -> Decimal:
    """Snap ``price`` onto the market's tick grid (down by default, or up).

    Raises ``ValueError`` if the price is outside every band.
    """
    for band in ranges:
        if band.start <= price <= band.end:
            rounding = ROUND_CEILING if round_up else ROUND_FLOOR
            ticks = ((price - band.start) / band.step).to_integral_value(rounding)
            return min(band.start + ticks * band.step, band.end)
    raise ValueError(f"Price {price} is outside the market's price_ranges.")
