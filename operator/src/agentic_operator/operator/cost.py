"""Model pricing and cost math.

Prices are Anthropic's list prices in USD per million tokens, as published at
https://platform.claude.com/docs/en/about-claude/pricing (read 2026-12-15), for every model that
is not retired (https://platform.claude.com/docs/en/about-claude/model-deprecations). They are
what the model gateway charges each issue's budget with (``gateway_catalog``), so a model missing
here is one no turn may run on: the gateway would serve it uncounted. Update ``PRICES`` when
Anthropic's pricing changes.

Raw cost is in USD; a per-workspace fx rate (target-currency units per 1 USD) converts it to the
workspace's reporting currency.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

_MTOK = 1_000_000
# The gateway reads a rate as a decimal string of at most six decimals.
_SIX = Decimal("0.000001")


class UnknownModelError(KeyError):
    """Raised when a model id has no entry in the price table."""


@dataclass(frozen=True)
class PriceTier:
    """The rates a request pays once its prompt -- input, cache reads and cache writes -- is over
    ``context_over`` tokens. The cache multipliers stay the model's."""

    context_over: int
    input_per_mtok_usd: float
    output_per_mtok_usd: float


@dataclass(frozen=True)
class ModelPrice:
    """USD list price per million tokens, plus prompt-caching multipliers on the input rate."""

    input_per_mtok_usd: float
    output_per_mtok_usd: float
    cache_write_multiplier: float = 1.25  # 5-minute TTL write premium
    cache_read_multiplier: float = 0.10
    cache_write_1h_multiplier: float = 2.0  # 1-hour TTL write premium
    tiers: tuple[PriceTier, ...] = ()


# Keyed by model id: from the 4.6 generation on, the dateless id is the model; before it, both
# the dated id and its alias.
PRICES: dict[str, ModelPrice] = {
    "claude-fable-5-2": ModelPrice(8.0, 40.0, cache_read_multiplier=0.025),
    "claude-mythos-5-2": ModelPrice(8.0, 40.0, cache_read_multiplier=0.025),
    "claude-fable-5-1": ModelPrice(10.0, 50.0, cache_read_multiplier=0.025),
    "claude-mythos-5-1": ModelPrice(10.0, 50.0, cache_read_multiplier=0.025),
    "claude-fable-5": ModelPrice(10.0, 50.0),
    "claude-mythos-5": ModelPrice(10.0, 50.0),
    "claude-opus-5-5": ModelPrice(4.0, 20.0, cache_read_multiplier=0.05),
    "claude-opus-5": ModelPrice(5.0, 25.0),
    "claude-opus-4-8": ModelPrice(5.0, 25.0),
    "claude-opus-4-7": ModelPrice(5.0, 25.0),
    "claude-opus-4-6": ModelPrice(5.0, 25.0),
    "claude-opus-4-5": ModelPrice(5.0, 25.0),
    "claude-opus-4-5-20251101": ModelPrice(5.0, 25.0),
    "claude-sonnet-5-5": ModelPrice(2.0, 10.0, cache_read_multiplier=0.05),
    "claude-sonnet-5": ModelPrice(2.0, 10.0),
    "claude-sonnet-4-6": ModelPrice(3.0, 15.0),
    "claude-haiku-5-5": ModelPrice(0.10, 0.50, tiers=(PriceTier(100_000, 0.50, 2.50),)),
    "claude-haiku-4-5": ModelPrice(1.0, 5.0),
    "claude-haiku-4-5-20251001": ModelPrice(1.0, 5.0),
}

# A web search, charged on top of the tokens its results add: USD 10 per 1,000 searches (the
# pricing page, read 2026-12-15). The gateway's catalog has no field for it; the operator adds
# it for the searches a turn reports (docs/DESIGN.md#the-model-gateway).
WEB_SEARCH_USD = 0.01


def priced(model: str) -> bool:
    """Whether the table prices ``model``: only a priced model's calls are counted."""
    return model in PRICES


def _rate(usd: float) -> str:
    """A rate as the gateway reads it: a decimal string, at most six decimals, no exponent."""
    return format(Decimal(repr(usd)).quantize(_SIX).normalize(), "f")


def _rates(price: ModelPrice, input_usd: float, output_usd: float) -> dict[str, Any]:
    return {
        "input": _rate(input_usd),
        "output": _rate(output_usd),
        "cacheRead": _rate(input_usd * price.cache_read_multiplier),
        "cacheWrite": _rate(input_usd * price.cache_write_multiplier),
        "cacheWriteDetails": {"1h": _rate(input_usd * price.cache_write_1h_multiplier)},
    }


def gateway_catalog() -> dict[str, Any]:
    """The table as the model gateway's catalog (agentgateway's ``modelCatalog`` inline source):
    each model's rates, and its tiers. No ``metadata``: a catalog carrying it competes to replace
    the gateway's built-in one instead of overlaying it."""
    models: dict[str, Any] = {}
    for model, price in PRICES.items():
        entry: dict[str, Any] = {
            "rates": _rates(price, price.input_per_mtok_usd, price.output_per_mtok_usd)}
        if price.tiers:
            entry["tiers"] = [
                {"contextOver": tier.context_over,
                 "rates": _rates(price, tier.input_per_mtok_usd, tier.output_per_mtok_usd)}
                for tier in price.tiers]
        models[model] = entry
    return {"providers": {"anthropic": {"models": models}}}


def price_for(model: str) -> ModelPrice:
    try:
        return PRICES[model]
    except KeyError as exc:
        raise UnknownModelError(model) from exc


def usd_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """Actual USD cost for one turn's reported token usage."""
    p = price_for(model)
    return (
        input_tokens * p.input_per_mtok_usd
        + cache_read_tokens * p.input_per_mtok_usd * p.cache_read_multiplier
        + cache_write_tokens * p.input_per_mtok_usd * p.cache_write_multiplier
        + output_tokens * p.output_per_mtok_usd
    ) / _MTOK



def convert(usd: float, fx_rate: float) -> float:
    """Convert a USD amount to the target currency (fx_rate = target units per 1 USD)."""
    return usd * fx_rate


def shown_amount(value: float) -> str:
    """An amount as the issue shows it: two decimals or, below a cent, two significant digits --
    a spend of 0.0044 against a cap of 0.002 must not read "0.00 of 0.00"."""
    if value == 0 or abs(value) >= 0.01:
        return f"{value:.2f}"
    return f"{value:.{1 - math.floor(math.log10(abs(value)))}f}"

