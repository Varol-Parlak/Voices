"""Token-based USD estimates. Storage, tools and other fees are separate."""

import json
import math
import os


def parse_prices(value):
    try:
        prices = json.loads(value)
        if isinstance(prices, dict) and all(
            "/" in key and all(key.partition("/")[::2])
            and isinstance(rates, list) and len(rates) in (2, 3)
            and all(type(n) in (float, int) and math.isfinite(n) and 0 <= n <= 1e100 for n in rates)
            for key, rates in prices.items()
        ):
            return prices
    except (ValueError, OverflowError, RecursionError):
        pass
    raise ValueError("Prices must map provider/model to two or three nonnegative USD rates.")


def rates_for(provider, model, tokens):
    try:
        custom = parse_prices(os.getenv("VOICES_PRICES") or "{}").get(f"{provider}/{model}")
    except ValueError:
        custom = None
    if custom:
        return custom
    if provider == "ollama":
        return (0, 0)
    if provider != "gemini":
        return None
    name = model.casefold()
    # Text family estimates from https://ai.google.dev/gemini-api/docs/pricing
    if "helium" in name:
        return (1.50, 7.50, 0.075)
    if "flash-lite" in name:
        return (0.10, 0.40, 0.01) if "2.5" in name else (0.25, 1.50, 0.025)
    if "flash" in name:
        return (0.30, 2.50, 0.03) if "2.5" in name else (0.50, 3, 0.05)
    if "pro" in name:
        if "2.5" in name:
            return (2.50, 15, 0.25) if tokens > 200000 else (1.25, 10, 0.125)
        return (4, 18, 0.40) if tokens > 200000 else (2, 12, 0.20)


def cost_usd(provider, model, usage, flex=False):
    tokens = usage.get("input", 0)
    rates = rates_for(provider, model, tokens)
    if not rates:
        return None
    cached = usage.get("cached", 0)
    cached_rate = rates[2] if len(rates) == 3 else rates[0] * 0.25
    output = usage.get("output", 0) + usage.get("thoughts", 0)
    multiplier = 0.5 if provider == "gemini" and flex else 1
    return (max(0, tokens - cached) * rates[0] + cached * cached_rate + output * rates[1]) * multiplier / 1e6


def add_cost(usage, provider, model, observed, flex):
    amount = cost_usd(provider, model, observed or {}, flex)
    previous = usage.get("cost_usd", 0)
    usage["cost_usd"] = previous + amount if previous is not None and amount is not None else None
    tokens = usage.get("input", 0)
    usage["cache_hit_ratio"] = usage.get("cached", 0) / tokens if tokens else 0
