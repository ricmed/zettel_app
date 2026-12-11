"""Tests for cost estimation from the bundled LiteLLM price map."""

from __future__ import annotations

from pathlib import Path

import pytest
from zettel.pricing import (
    estimate_embed_cost,
    estimate_embed_tokens,
    estimate_llm_cost,
    reset_price_warnings,
)


def setup_function() -> None:
    reset_price_warnings()


def test_estimate_embed_tokens_min_and_ratio():
    assert estimate_embed_tokens("") == 0
    assert estimate_embed_tokens("abcd") == 1
    assert estimate_embed_tokens("a" * 40) == 10


def test_estimate_llm_cost_uses_the_card(monkeypatch):
    monkeypatch.setattr(
        "zettel.pricing._rate_card",
        lambda name: (
            {
                "input": 1.5e-7,
                "output": 6e-7,
                "cache_read": 1.5e-7,
                "cache_write": 1.5e-7,
            }
            if name == "gpt-4o-mini"
            else None
        ),
    )
    assert estimate_llm_cost("gpt-4o-mini", 1000, 500) == pytest.approx(0.00045)


def test_cache_reads_are_priced_at_the_cache_read_rate():
    """Anthropic: a read costs 10% of input, a write 125% (LiteLLM's bundled map)."""
    full = estimate_llm_cost("claude-haiku-4-5", 1000, 0)
    assert estimate_llm_cost("claude-haiku-4-5", 1000, 0, cache_read_tokens=800) == pytest.approx(
        full * (0.2 + 0.8 * 0.1)
    )
    assert estimate_llm_cost("claude-haiku-4-5", 1000, 0, cache_write_tokens=1000) == pytest.approx(
        full * 1.25
    )
    gemini_full = estimate_llm_cost("gemini/gemini-3.5-flash-lite", 1000, 0)
    gemini_cached = estimate_llm_cost(
        "gemini/gemini-3.5-flash-lite", 1000, 0, cache_read_tokens=800
    )
    assert gemini_cached < gemini_full


def test_cache_tokens_never_exceed_the_prompt():
    over = estimate_llm_cost("claude-haiku-4-5", 100, 0, cache_read_tokens=500)
    assert over == pytest.approx(
        estimate_llm_cost("claude-haiku-4-5", 100, 0, cache_read_tokens=100)
    )


def test_estimate_llm_cost_unknown_model_returns_zero():
    assert estimate_llm_cost("totally-unknown-model-xyz", 10, 10) == 0.0
    assert estimate_llm_cost("gpt-6-luna", 10, 10) == 0.0
    assert estimate_llm_cost("claude-haiku-5-5", 10, 10) == 0.0


def test_alias_resolves_to_the_canonical_card(monkeypatch):
    import json

    from zettel import pricing

    monkeypatch.setattr(
        pricing,
        "_map_text",
        lambda: json.dumps(
            {
                "canonical": {
                    "input_cost_per_token": 2,
                    "output_cost_per_token": 4,
                    "aliases": ["apelido"],
                }
            }
        ),
    )
    card = pricing._rate_card("apelido")
    assert card is not None
    assert card["input"] == 2.0


def test_pricing_source_does_not_import_litellm():
    text = (Path(__file__).parents[1] / "zettel" / "pricing.py").read_text(encoding="utf-8")
    assert "import litellm" not in text
    assert 'files("litellm")' not in text


def test_price_map_is_parsed_once_and_raw_is_dropped(monkeypatch):
    from zettel import pricing

    calls = {"n": 0}
    real = pricing._map_text

    def counted() -> str:
        calls["n"] += 1
        return real()

    monkeypatch.setattr(pricing, "_map_text", counted)
    assert estimate_llm_cost("claude-haiku-4-5", 10, 0) > 0
    assert estimate_embed_cost("gemini-embedding-001", 1000, provider="gemini") > 0
    assert calls["n"] == 1
    assert pricing._cards_loaded
    assert "claude-haiku-4-5" in pricing._cards
    assert "gemini-embedding-001" in pricing._cards


def test_local_provider_is_zero():
    assert estimate_llm_cost("qwen3.5:4b", 100, 50, provider="ollama") == 0.0
    assert estimate_embed_cost("qwen3-embedding", 100, provider="ollama") == 0.0
    assert estimate_embed_cost("x", 100, provider="sentence-transformers") == 0.0


def test_gemini_embedding_is_priced():
    """gemini-embedding-001 resolve no mapa do LiteLLM sem prefixo de provider."""
    assert estimate_embed_cost("gemini-embedding-001", 1_000_000, provider="gemini") > 0.0
