"""LLM/embedding cost estimation from the LiteLLM package's bundled price map.

The map is the JSON file shipped inside the ``litellm`` wheel. This module
reads that file through ``importlib.metadata`` and does not import ``litellm``:
importing the package loads its whole catalog into the process. Prices move
when ``uv`` upgrades the package. One load extracts every base-rate card (and
its aliases), then drops the raw JSON so only the slim cards stay resident.
"""

from __future__ import annotations

import json
import logging
from importlib.metadata import distribution
from typing import Any

logger = logging.getLogger(__name__)

_PRICE_MAP = "model_prices_and_context_window_backup.json"
_warned_models: set[str] = set()
# Requested name -> slim card. Filled once from the backup; missing names are
# looked up as absent without caching a None sentinel.
_cards: dict[str, dict[str, float]] = {}
_cards_loaded = False


def estimate_embed_tokens(text: str) -> int:
    """Rough token estimate for embedding billing (chars/4, min 1)."""
    if not text:
        return 0
    return max(1, len(text) // 4)


def _is_local_model(model: str) -> bool:
    m = (model or "").strip().lower()
    if not m:
        return True
    return (
        m.startswith(("ollama/", "ollama:"))
        or ("/" not in m and ":" in m)
        or m in {"sentence-transformers", "default"}
    )


def _normalize_model(model: str) -> str:
    """Strip provider prefixes LiteLLM sometimes needs inverted."""
    m = (model or "").strip()
    if m.startswith("openai/"):
        return m[len("openai/") :]
    if m.startswith("anthropic/"):
        return m
    return m


def _map_text() -> str:
    """The bundled backup, read without importing the ``litellm`` package."""
    dist = distribution("litellm")
    for path in dist.files or []:
        if path.name == _PRICE_MAP:
            return path.read_text(encoding="utf-8")
    raise FileNotFoundError(_PRICE_MAP)


def _as_rate(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _slim(card: dict[str, Any]) -> dict[str, float] | None:
    """Base token rates. Flex, priority and batch tiers are ignored."""
    incoming = _as_rate(card.get("input_cost_per_token"))
    if incoming is None:
        return None
    outgoing = _as_rate(card.get("output_cost_per_token"))
    if outgoing is None:
        outgoing = 0.0
    cache_read = _as_rate(card.get("cache_read_input_token_cost"))
    cache_write = _as_rate(card.get("cache_creation_input_token_cost"))
    return {
        "input": incoming,
        "output": outgoing,
        "cache_read": incoming if cache_read is None else cache_read,
        "cache_write": incoming if cache_write is None else cache_write,
    }


def _load_cards() -> None:
    """Parse the backup once, keep slim cards, drop the raw dict."""
    global _cards_loaded
    if _cards_loaded:
        return
    raw = json.loads(_map_text())
    for name, info in raw.items():
        if not isinstance(info, dict):
            continue
        card = _slim(info)
        if card is None:
            continue
        _cards[name] = card
        aliases = info.get("aliases")
        if not isinstance(aliases, list):
            continue
        for alias in aliases:
            if isinstance(alias, str) and alias not in _cards:
                _cards[alias] = card
    # ``raw`` falls out of scope; only slim cards remain.
    _cards_loaded = True


def _rate_card(name: str) -> dict[str, float] | None:
    """The model's base rates. None when the backup has no base price."""
    _load_cards()
    return _cards.get(name)


def _price(
    name: str,
    prompt_tokens: int,
    completion_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> float:
    card = _rate_card(name)
    if card is None:
        raise KeyError(name)
    regular = max(prompt_tokens - cache_read_tokens - cache_write_tokens, 0)
    incoming = (
        regular * card["input"]
        + cache_read_tokens * card["cache_read"]
        + cache_write_tokens * card["cache_write"]
    )
    return incoming + completion_tokens * card["output"]


def estimate_llm_cost(
    model: str,
    prompt_tokens: int,
    completion_tokens: int,
    *,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    provider: str | None = None,
) -> float:
    """USD cost for a chat completion from the bundled map; 0 if unknown/local.

    ``prompt_tokens`` includes the cached part, as LangChain reports it for
    Anthropic and Gemini. ``cache_read_tokens`` are billed at the provider's
    cache-read price and ``cache_write_tokens`` at its cache-creation price;
    pricing them as plain input overstated a cached run (connect: +29%).
    """
    if provider in ("ollama",) or _is_local_model(model):
        return 0.0
    prompt_tokens = max(0, int(prompt_tokens or 0))
    completion_tokens = max(0, int(completion_tokens or 0))
    if prompt_tokens == 0 and completion_tokens == 0:
        return 0.0
    cache_read_tokens = min(prompt_tokens, max(0, int(cache_read_tokens or 0)))
    cache_write_tokens = min(
        prompt_tokens - cache_read_tokens, max(0, int(cache_write_tokens or 0))
    )

    name = _normalize_model(model)
    try:
        return _price(name, prompt_tokens, completion_tokens, cache_read_tokens, cache_write_tokens)
    except Exception as exc:
        _warn_once(name, exc)
        return 0.0


def estimate_embed_cost(
    model: str,
    tokens: int,
    *,
    provider: str | None = None,
) -> float:
    """USD cost for embedding ``tokens`` of ``model``; 0 if unknown/local."""
    if provider in ("ollama", "sentence-transformers") or _is_local_model(model):
        return 0.0
    if tokens <= 0:
        return 0.0
    name = _normalize_model(model)
    try:
        return _price(name, int(tokens), 0, 0, 0)
    except Exception as exc:
        _warn_once(name, exc)
        return 0.0


def _warn_once(model: str, exc: Any) -> None:
    if model in _warned_models:
        return
    _warned_models.add(model)
    logger.warning(
        "Preco indisponivel para modelo %r (%s) — custo registrado como 0",
        model,
        exc,
    )


def reset_price_warnings() -> None:
    """Clear one-shot warning set and price caches (tests)."""
    global _cards_loaded
    _warned_models.clear()
    _cards.clear()
    _cards_loaded = False
