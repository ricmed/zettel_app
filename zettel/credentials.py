"""Which env vars hold each provider's key -- shared by the web UI and `zettel doctor`.

Readiness only: a credential being present says nothing about it being valid.
Providers absent from these tables (ollama, sentence-transformers) need none.
"""

from __future__ import annotations

import os
from typing import Any

LLM_PROVIDER_ENV: dict[str, tuple[str, ...]] = {
    "openai": ("OPENAI_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY", "OPENAI_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "deepseek": ("DEEPSEEK_API_KEY",),
}

EMBEDDING_PROVIDER_ENV: dict[str, tuple[str, ...]] = {
    "openai": ("CHROMA_OPENAI_API_KEY", "OPENAI_API_KEY"),
    "gemini": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
}


DECISION_PROVIDER_ENV: dict[str, tuple[str, ...]] = {
    "typesafe": ("TYPESAFE_API_KEY",),
}


# The web login compares SESSION_SECRET online only, behind a throttle; nothing
# derived from it is ever sent to a browser (#305). Length is the one property
# the server can check: a generated secret is the recommendation.
SESSION_SECRET_MIN_CHARS = 32


MCP_TOKEN_MIN_CHARS = 32
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def mcp_host_is_loopback(entry: str) -> bool:
    """True for a loopback allowlist entry, with or without a port pattern."""
    base = entry[:-2] if entry.endswith(":*") else entry
    if base.startswith("[") and "]" in base:
        base = base[: base.index("]") + 1]
    elif ":" in base and base.rsplit(":", 1)[-1].isdigit():
        base = base.rsplit(":", 1)[0]
    return base.lower() in _LOOPBACK_HOSTS


def mcp_checks(cfg: Any) -> list[tuple[str, bool, str]]:
    """Token, allowlist and the two bot switches, for ``zettel doctor``.

    A missing or short token is a failure. A public host is the expected VPS
    case: the row stays ok and the detail says the bearer needs the proxy TLS.
    """
    token = os.getenv("ZETTEL_MCP_TOKEN", "")
    if not token:
        token_row = ("MCP token", False, "ZETTEL_MCP_TOKEN ausente: /mcp responde 503")
    elif len(token) < MCP_TOKEN_MIN_CHARS:
        hint = 'python -c "import secrets; print(secrets.token_urlsafe(32))"'
        token_row = (
            "MCP token",
            False,
            (
                f"ZETTEL_MCP_TOKEN curto ({len(token)} caracteres, minimo recomendado "
                f"{MCP_TOKEN_MIN_CHARS}). Gere um com: {hint}"
            ),
        )
    else:
        token_row = ("MCP token", True, "ok")

    hosts = [str(host) for host in cfg.web.mcp_allowed_hosts]
    if not hosts:
        host_row = ("MCP allowlist", False, "vazia: todo host recebe 421")
    elif all(mcp_host_is_loopback(host) for host in hosts):
        host_row = ("MCP allowlist", True, "loopback")
    else:
        public = ", ".join(host for host in hosts if not mcp_host_is_loopback(host))
        host_row = (
            "MCP allowlist",
            True,
            f"fora do loopback ({public}): o bearer precisa do TLS do proxy",
        )
    write = "ligada" if cfg.web.mcp_allow_write else "desligada"
    paid = "ligada" if cfg.web.mcp_allow_paid else "desligada"
    return [
        token_row,
        host_row,
        ("MCP escrita", True, write),
        ("MCP tools pagas", True, paid),
    ]


def session_secret_warning() -> str | None:
    """A warning when ``SESSION_SECRET`` is set but short; None when absent or long enough."""
    value = os.getenv("SESSION_SECRET", "")
    if not value or len(value) >= SESSION_SECRET_MIN_CHARS:
        return None
    return (
        f"SESSION_SECRET curto ({len(value)} caracteres, minimo recomendado "
        f"{SESSION_SECRET_MIN_CHARS}). Gere um com: "
        'python -c "import secrets; print(secrets.token_urlsafe(32))"'
    )


def has_credential(required: tuple[str, ...] | None) -> bool:
    """True when no credential is required or any of ``required`` is set."""
    return required is None or any(os.getenv(name) for name in required)


def llm_phase_credential_env(cfg: Any, phase: str) -> tuple[str, ...] | None:
    """Env vars that can hold ``phase``'s LLM key, or None when its provider needs none."""
    from zettel.config import llm_phase
    from zettel.llm import normalize_llm_provider

    return LLM_PROVIDER_ENV.get(normalize_llm_provider(llm_phase(cfg, phase).provider))


def llm_phase_ready(cfg: Any, phase: str) -> bool:
    """True when the configured provider for ``phase`` has a credential (or needs none)."""
    return has_credential(llm_phase_credential_env(cfg, phase))


def embedding_credential_env(cfg: Any) -> tuple[str, ...] | None:
    """Env vars that can hold the embedding provider's key, or None when it needs none."""
    return EMBEDDING_PROVIDER_ENV.get(cfg.embedding.provider)


def embedding_ready(cfg: Any) -> bool:
    """True when the configured embedding provider has a credential (or needs none)."""
    return has_credential(embedding_credential_env(cfg))
