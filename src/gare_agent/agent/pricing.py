from __future__ import annotations

from dataclasses import dataclass

from gare_agent.agent.types import Usage

PRICE_LIST_DATE = "2026-11-03"


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float | None = None

    def cache_write(self) -> float:
        return self.input * 1.25


ANTHROPIC_PRICES: dict[str, Price] = {
    "claude-opus-5-5": Price(input=4.00, output=20.00, cache_read=0.20),
    "claude-sonnet-5-5": Price(input=2.00, output=10.00, cache_read=0.10),
    "claude-haiku-5-5": Price(input=0.10, output=0.50),
}


def estimate_cost_usd(model_label: str, usage: Usage) -> float | None:
    provider, _, model = model_label.partition(":")
    if provider in ("ollama", "scripted"):
        return 0.0
    price = ANTHROPIC_PRICES.get(model) if provider == "anthropic" else None
    if price is None:
        return None
    cache_read = price.cache_read if price.cache_read is not None else price.input
    total = (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_read_tokens * cache_read
        + usage.cache_write_tokens * price.cache_write()
    )
    return round(total / 1_000_000, 6)
