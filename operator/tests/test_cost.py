import pytest

from agentic_operator.operator import cost


def test_usd_cost_with_cache_read():
    # haiku: 1M input @ $1 + 1M cache-read @ 0.1x + 1M output @ $5 = 1.0 + 0.1 + 5.0
    c = cost.usd_cost(
        "claude-haiku-4-5",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        cache_read_tokens=1_000_000,
    )
    assert round(c, 6) == 6.1


def test_convert():
    assert cost.convert(10.0, 0.9) == 9.0



def test_unknown_model_raises():
    """An unpriced model must raise, never silently price at zero or substitute a default."""
    with pytest.raises(cost.UnknownModelError):
        cost.usd_cost("no-such-model", input_tokens=1, output_tokens=1)


@pytest.mark.parametrize("value, shown", [
    (0.0044, "0.0044"), (0.002, "0.0020"), (0.0099, "0.0099"), (0.00012345, "0.00012"),
    (0.01, "0.01"), (5.11, "5.11"), (5.0, "5.00"), (0.0, "0.00"),
])
def test_an_amount_below_a_cent_keeps_two_significant_digits(value, shown):
    """0.17.0: a cap of 0.002 and a spend of 0.0044 both read 0.00 -- nothing spent of no
    budget, the opposite of what happened. Below a cent, two significant digits."""
    assert cost.shown_amount(value) == shown


# --- the gateway's catalog (release 3) -------------------------------------------------------
#
# Anthropic's published list prices, read 2026-12-15 from
# https://platform.claude.com/docs/en/about-claude/pricing: what the model gateway charges each
# issue's budget with. Written out here, not computed the way the code computes them, so a typo
# in the table or a wrong multiplier fails.


def _rates(input_: str, output: str, read: str, write: str, write_1h: str) -> dict:
    return {"input": input_, "output": output, "cacheRead": read, "cacheWrite": write,
            "cacheWriteDetails": {"1h": write_1h}}


PUBLISHED = {
    "claude-fable-5-2": _rates("8", "40", "0.2", "10", "16"),
    "claude-opus-5-5": _rates("4", "20", "0.2", "5", "8"),
    "claude-sonnet-5-5": _rates("2", "10", "0.1", "2.5", "4"),
    "claude-haiku-5-5": _rates("0.1", "0.5", "0.01", "0.125", "0.2"),
    "claude-fable-5-1": _rates("10", "50", "0.25", "12.5", "20"),
    "claude-fable-5": _rates("10", "50", "1", "12.5", "20"),
    "claude-opus-5": _rates("5", "25", "0.5", "6.25", "10"),
    "claude-sonnet-5": _rates("2", "10", "0.2", "2.5", "4"),
    "claude-sonnet-4-6": _rates("3", "15", "0.3", "3.75", "6"),
    "claude-haiku-4-5": _rates("1", "5", "0.1", "1.25", "2"),
}


def _models() -> dict:
    return cost.gateway_catalog()["providers"]["anthropic"]["models"]


@pytest.mark.parametrize("model", sorted(PUBLISHED))
def test_every_catalog_rate_is_the_published_price(model):
    """What the gateway charges an issue's budget is Anthropic's list price for the model, cache
    reads at the model's own multiplier (0.025x for Fable 5.2 and 5.1, 0.05x for Opus 5.5 and
    Sonnet 5.5, 0.1x for the rest), 5-minute cache writes at 1.25x, 1-hour writes at 2x. A wrong
    rate is a wrong cap: the gateway stops the work early, or lets it spend past the cap."""
    assert _models()[model]["rates"] == PUBLISHED[model]


def test_a_tier_is_rendered_as_the_gateway_reads_it():
    """Haiku 5.5 costs five times as much for a prompt over 100,000 tokens, cache reads and
    writes counted in the prompt -- which the gateway prices per request from the tier."""
    assert _models()["claude-haiku-5-5"]["tiers"] == [{
        "contextOver": 100000,
        "rates": _rates("0.5", "2.5", "0.05", "0.625", "1"),
    }]


def test_a_model_without_tiers_renders_none():
    assert "tiers" not in _models()["claude-opus-5-5"]


def test_every_rate_is_a_decimal_string_the_gateway_takes():
    """The gateway refuses the whole catalog -- and keeps the built-in one, whose prices are not
    ours -- for a rate that is not a decimal string of at most six decimals."""
    def strings(value):
        if isinstance(value, dict):
            for item in value.values():
                yield from strings(item)
        elif isinstance(value, list):
            for item in value:
                yield from strings(item)
        else:
            yield value

    for model, entry in _models().items():
        for rate in strings(entry["rates"]):
            assert isinstance(rate, str), (model, rate)
            whole, _, decimals = rate.partition(".")
            assert whole.isdigit() and (decimals == "" or decimals.isdigit()), (model, rate)
            assert len(decimals) <= 6, (model, rate)


def test_the_catalog_names_only_priced_models():
    """And says nothing else: a catalog carrying metadata competes to replace the gateway's
    built-in one instead of overlaying it."""
    catalog = cost.gateway_catalog()
    assert set(catalog) == {"providers"}
    assert set(catalog["providers"]) == {"anthropic"}
    assert set(_models()) == set(cost.PRICES)


@pytest.mark.parametrize("model", [
    "claude-haiku-4-5", "claude-haiku-4-5-20251001", "claude-opus-4-5", "claude-opus-4-5-20251101",
    "claude-fable-5-2", "claude-mythos-5-2", "claude-opus-4-6", "claude-opus-4-7",
])
def test_priced_knows_dated_and_undated_ids(model):
    assert cost.priced(model)


@pytest.mark.parametrize("model", [
    "claude-mythos-preview",  # no published price
    "claude-sonnet-4-5-20250929",  # retired 2026-11-30
    "claude-opus-4-1-20250805",  # retired 2026-08-05
    "no-such-model", "",
])
def test_a_model_anthropic_has_not_priced_is_unpriced(model):
    """A turn on such a model starts nothing: the gateway would serve it uncounted."""
    assert not cost.priced(model)


def test_a_web_search_costs_a_hundredth_of_a_dollar():
    """Anthropic's price: USD 10 per 1,000 searches, on top of the tokens their results add
    (platform.claude.com/docs/en/about-claude/pricing, read 2026-12-15). The gateway's catalog
    has no field for it, so the operator adds it for the searches a turn reports."""
    assert cost.WEB_SEARCH_USD == 0.01
