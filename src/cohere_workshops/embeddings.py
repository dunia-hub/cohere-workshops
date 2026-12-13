"""Create Cohere embeddings for repository retrieval."""

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Protocol

from cohere_workshops.chunks import RepositoryChunk

EMBED_MODEL = "embed-v4.0"
DEFAULT_BATCH_SIZE = 96
_DOCUMENT_INPUT = "search_document"


class EmbedClient(Protocol):
    """Minimal client interface required by the embedding layer."""

    def embed(self, **kwargs: object) -> object:
        """Return an embedding response."""


@dataclass(frozen=True)
class EmbeddedChunk:
    """A repository chunk paired with its Cohere embedding."""

    chunk: RepositoryChunk
    vector: tuple[float, ...]
    model: str


def format_chunk_for_embedding(chunk: RepositoryChunk) -> str:
    """Add traceable repository context to chunk content."""
    symbol = chunk.symbol or "not_applicable"
    return (
        f"path: {chunk.path}\n"
        f"language: {chunk.language}\n"
        f"kind: {chunk.kind}\n"
        f"symbol: {symbol}\n"
        f"lines: {chunk.start_line}-{chunk.end_line}\n"
        f"part: {chunk.part_index}/{chunk.part_count}\n\n"
        f"{chunk.content}"
    )


def _extract_float_vectors(
    response: object,
    expected_count: int,
) -> tuple[tuple[float, ...], ...]:
    embeddings = getattr(response, "embeddings", None)
    # The Cohere SDK exposes float vectors as `float_` because `float` is a
    # Python built-in. `float` is kept for simple test doubles.
    vectors = getattr(embeddings, "float_", None)
    if vectors is None:
        vectors = getattr(embeddings, "float", None)

    if vectors is None:
        raise ValueError("Cohere response did not contain float embeddings")

    normalized = tuple(
        tuple(float(value) for value in vector)
        for vector in vectors
    )

    if len(normalized) != expected_count:
        raise ValueError(
            "Cohere returned a different number of embeddings than requested"
        )

    if any(not vector for vector in normalized):
        raise ValueError("Cohere returned an empty embedding vector")

    return normalized


def document_cache_dir(repository: Path, *, enabled: bool, offline: bool) -> Path | None:
    """Use a user-local cache outside the repository; never mix offline vectors."""
    if not enabled:
        return None
    if offline:
        raise ValueError("--cache cannot be used with --offline")
    directory = (Path.home() / ".cache" / "cohere-workshops" / "embeddings").resolve()
    if directory.is_relative_to(repository.resolve()):
        raise ValueError("the embedding cache must be outside the repository being searched")
    return directory


def _cache_entry(directory: Path, model: str, chunk: RepositoryChunk, text: str) -> Path:
    # The formatted text includes path, symbol and line metadata, not just content.
    encoded = json.dumps([1, model, _DOCUMENT_INPUT, chunk.content_hash, text]).encode()
    return directory / f"{hashlib.sha256(encoded).hexdigest()}.json"


def _read_vector(path: Path) -> tuple[float, ...] | None:
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(values, list) and values and all(
            type(value) in (int, float) and math.isfinite(value) for value in values
        ):
            return tuple(float(value) for value in values)
    except (OSError, ValueError, OverflowError):
        pass
    return None


def _save_vector(path: Path, vector: tuple[float, ...]) -> None:
    temporary = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as file:
            temporary = Path(file.name)
            json.dump(vector, file, allow_nan=False)
        temporary.replace(path)
    except (OSError, ValueError):
        # A local cache failure must not prevent returning the live result.
        pass
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _embed_texts(
    client: EmbedClient, texts: Sequence[str], model: str
) -> tuple[tuple[float, ...], ...]:
    response = client.embed(
        model=model,
        texts=list(texts),
        input_type=_DOCUMENT_INPUT,
        embedding_types=["float"],
    )
    return _extract_float_vectors(response, len(texts))


def embed_chunks(
    client: EmbedClient,
    chunks: Sequence[RepositoryChunk],
    *,
    model: str = EMBED_MODEL,
    batch_size: int = DEFAULT_BATCH_SIZE,
    cache_dir: Path | None = None,
) -> tuple[EmbeddedChunk, ...]:
    """Embed repository chunks, optionally reusing a local document vector cache."""
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    results: list[EmbeddedChunk] = []
    resolved: dict[Path, tuple[float, ...]] = {}

    for start in range(0, len(chunks), batch_size):
        batch = chunks[start : start + batch_size]
        texts = [format_chunk_for_embedding(chunk) for chunk in batch]
        if cache_dir is None:
            vectors = _embed_texts(client, texts, model)
        else:
            keys = [_cache_entry(cache_dir, model, chunk, text)
                    for chunk, text in zip(batch, texts, strict=True)]
            missing: dict[Path, str] = {}
            for key, text in zip(keys, texts, strict=True):
                if key not in resolved and key not in missing:
                    cached = _read_vector(key)
                    if cached is None:
                        missing[key] = text
                    else:
                        resolved[key] = cached
            if missing:
                fresh = _embed_texts(client, list(missing.values()), model)
                for key, vector in zip(missing, fresh, strict=True):
                    resolved[key] = vector
                    _save_vector(key, vector)
            vectors = tuple(resolved[key] for key in keys)
        results.extend(
            EmbeddedChunk(chunk=chunk, vector=vector, model=model)
            for chunk, vector in zip(batch, vectors, strict=True)
        )

    return tuple(results)


def embed_query(
    client: EmbedClient,
    query: str,
    *,
    model: str = EMBED_MODEL,
) -> tuple[float, ...]:
    """Embed one change request using Cohere's search-query mode."""
    if not query.strip():
        raise ValueError("query must not be empty")

    response = client.embed(
        model=model,
        texts=[query],
        input_type="search_query",
        embedding_types=["float"],
    )
    return _extract_float_vectors(response, 1)[0]