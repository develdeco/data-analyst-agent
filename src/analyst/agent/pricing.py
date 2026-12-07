"""USD prices per million tokens, keyed by model ID (pricing data, not model choice)."""

from __future__ import annotations

from anthropic.types import Message, Usage

from analyst.domain import LLMUsage

# (input, output, cache write 5m, cache write 1h, cache read)
PRICES_PER_MTOK: dict[str, tuple[float, float, float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 5.00, 8.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 2.50, 4.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.20, 0.01),
}
# Haiku 5.5 switches to a higher rate card for prompts above 100K tokens.
HAIKU_LONG_PROMPT = (0.50, 2.50, 0.625, 1.00, 0.05)


def price_key(model: str) -> str | None:
    """Exact ID, or the longest known ID that `model` extends (dated snapshots)."""
    if model in PRICES_PER_MTOK:
        return model
    known = [k for k in PRICES_PER_MTOK if model.startswith(k)]
    return max(known, key=len) if known else None


def usage_to_llm_usage(model: str, usage: Usage, *, purpose: str = "") -> LLMUsage:
    inp = usage.input_tokens or 0
    out = usage.output_tokens or 0
    write_all = usage.cache_creation_input_tokens or 0
    read = usage.cache_read_input_tokens or 0
    cc = usage.cache_creation
    write_1h = (cc.ephemeral_1h_input_tokens if cc else 0) or 0
    write_5m = write_all - write_1h
    key = price_key(model)
    prices = PRICES_PER_MTOK[key] if key else None
    if key == "claude-haiku-5-5" and inp + write_all + read > 100_000:
        prices = HAIKU_LONG_PROMPT
    cost = 0.0
    if prices:
        p_in, p_out, p_w5, p_w1, p_rd = prices
        cost = (inp * p_in + out * p_out + write_5m * p_w5 + write_1h * p_w1 + read * p_rd) / 1e6
    return LLMUsage(
        model=model,
        purpose=purpose,
        input_tokens=inp,
        output_tokens=out,
        cache_read_tokens=read,
        cache_write_tokens=write_all,
        cost_usd=round(cost, 6),
    )


def message_usage(msg: Message, purpose: str, *, requested_model: str) -> LLMUsage:
    """Usage of one model call. Price by the model that served it; fall back to the one we
    asked for when the API reports an ID the price table does not know."""
    model = msg.model if price_key(msg.model) else requested_model
    return usage_to_llm_usage(model, msg.usage, purpose=purpose)
