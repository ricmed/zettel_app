"""Capa do livro: upload, Open Library pelo ISBN ou a capa do candidato da pesquisa.

A imagem vai para ``90_Assets/`` com o mesmo endereçamento por conteúdo das
figuras, mas **não** entra na tabela ``assets``: lá a visão a descreveria no
``extract`` como figura da fonte.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

OPEN_LIBRARY_URL = "https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg?default=false"
OPEN_LIBRARY_HOME = "https://openlibrary.org"
MAX_COVER_BYTES = 8 * 1024 * 1024
RASTER_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif"})
_CONTENT_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
}

# (url) -> (content-type, bytes); trocado nos testes, que não têm rede.
Fetcher = Callable[[str], tuple[str, bytes]]


class CoverError(ValueError):
    pass


def _urlopen(url: str) -> tuple[str, bytes]:
    # URL montada aqui a partir de OPEN_LIBRARY_URL (https fixo), nunca do usuário.
    request = urllib.request.Request(url, headers={"User-Agent": "zettel-estante"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310
        content_type = response.headers.get_content_type()
        return content_type, response.read(MAX_COVER_BYTES + 1)


def _download_image(url: str, fetch: Fetcher | None, service: str) -> tuple[bytes, str]:
    try:
        content_type, data = (fetch or _urlopen)(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise CoverError(f"{service} não tem capa para este livro.") from exc
        raise CoverError(f"{service} respondeu {exc.code}.") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise CoverError(f"Não foi possível falar com {service}: {exc}") from exc
    suffix = _CONTENT_TYPES.get(content_type)
    if suffix is None:
        raise CoverError(f"{service} não devolveu uma imagem.")
    if not data:
        raise CoverError(f"{service} devolveu uma imagem vazia.")
    if len(data) > MAX_COVER_BYTES:
        raise CoverError("A capa passa de 8 MB.")
    return data, suffix


def fetch_open_library_cover(isbn: str, fetch: Fetcher | None = None) -> tuple[bytes, str]:
    """``(bytes, sufixo)`` da capa grande do ISBN; ``CoverError`` se não houver."""
    from zettel.harvester.biblio_dedupe import normalize_isbn

    clean = normalize_isbn(isbn)
    if not clean:
        raise CoverError("ISBN ausente ou inválido.")
    return _download_image(OPEN_LIBRARY_URL.format(isbn=clean), fetch, "A Open Library")


def fetch_cover_ref(ref: str, *, large: bool = True, fetch: Fetcher | None = None):
    """``(bytes, sufixo)`` da capa de um candidato da pesquisa (``ol:<id>``/``gb:<id>``)."""
    from zettel.library.lookup import cover_url

    try:
        url = cover_url(ref, large=large)
    except ValueError as exc:
        raise CoverError(str(exc)) from exc
    service = "A Open Library" if ref.startswith("ol:") else "O Google Books"
    return _download_image(url, fetch, service)


def store_cover(vault_path: Path, data: bytes, suffix: str, db=None) -> str:
    """Grava a capa em ``90_Assets/`` e devolve o caminho relativo ao vault.

    Com ``db``, os bytes também entram em ``asset_blobs``. A capa não vira linha
    de ``assets`` (a visão do extract não a descreve). Sem essa cópia, o sync
    apaga o arquivo na rodada seguinte, porque ele não está na tabela.
    """
    from zettel.assets import _save_image, sha256_hex_bytes

    suffix = suffix.lower()
    if suffix not in RASTER_SUFFIXES:
        raise CoverError("Use uma imagem PNG, JPG, GIF, WEBP ou AVIF.")
    relpath = _save_image(vault_path, data, suffix)
    if db is not None:
        db.conn.execute(
            """INSERT OR IGNORE INTO asset_blobs (image_checksum, content, ext)
               VALUES (?, ?, ?)""",
            (sha256_hex_bytes(data), data, suffix),
        )
        db.conn.commit()
    return relpath
