"""Pricing utilities for estimating LLM API costs."""

from __future__ import annotations

import copy

from loopbuster.pricing.models import PRICING as _DEFAULT_PRICING

_UNKNOWN_MODEL_COST = {"input": 3.00, "output": 15.00}


def estimate_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    pricing: dict | None = None,
) -> float:
    """Estimate the USD cost of a token usage event.

    Falls back to a conservative default for unknown models.
    """
    if isinstance(input_tokens, bool) or isinstance(output_tokens, bool):
        raise TypeError("token counts must be integers")
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("token counts must be non-negative")
    table = pricing if pricing is not None else _DEFAULT_PRICING
    rates = table.get(model, _UNKNOWN_MODEL_COST)
    try:
        input_rate = float(rates["input"])
        output_rate = float(rates["output"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            f"pricing for model {model!r} must include numeric 'input' and 'output' rates"
        ) from exc
    input_cost = (input_tokens / 1_000_000) * input_rate
    output_cost = (output_tokens / 1_000_000) * output_rate
    return input_cost + output_cost


def load_default_pricing() -> dict:
    """Return a deep copy of the default pricing table."""
    return copy.deepcopy(_DEFAULT_PRICING)
