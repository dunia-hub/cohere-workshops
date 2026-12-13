from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from cohere_workshops.chunks import RepositoryChunk
from cohere_workshops.embeddings import (
    EMBED_MODEL,
    embed_chunks,
    embed_query,
)


@dataclass
class FakeEmbeddings:
    float: list[list[float]]


@dataclass
class FakeResponse:
    embeddings: FakeEmbeddings


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def embed(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        texts = kwargs["texts"]
        assert isinstance(texts, list)
        return FakeResponse(
            FakeEmbeddings(
                [[float(index), 1.0] for index, _ in enumerate(texts)]
            )
        )


def make_chunk(chunk_id: str) -> RepositoryChunk:
    return RepositoryChunk(
        chunk_id=chunk_id,
        path=f"src/{chunk_id}.py",
        language="python",
        kind="function",
        symbol="run",
        start_line=1,
        end_line=2,
        content="def run():\n    pass",
        content_hash="chunk-hash",
        source_hash="source-hash",
    )


def test_embeds_repository_chunks_in_document_mode() -> None:
    client = FakeClient()
    chunks = (make_chunk("one"), make_chunk("two"))

    results = embed_chunks(client, chunks, batch_size=1)

    assert [result.chunk.chunk_id for result in results] == ["one", "two"]
    assert all(result.model == EMBED_MODEL for result in results)
    assert len(client.calls) == 2
    assert all(
        call["input_type"] == "search_document"
        for call in client.calls
    )
    assert all(
        call["embedding_types"] == ["float"]
        for call in client.calls
    )


def test_embeds_change_request_in_query_mode() -> None:
    client = FakeClient()

    vector = embed_query(client, "Update the repository scanner")

    assert vector == (0.0, 1.0)
    assert client.calls[0]["input_type"] == "search_query"


def test_reads_cohere_sdk_float_field() -> None:
    from cohere.core.unchecked_base_model import construct_type
    from cohere.types import EmbedByTypeResponse

    class SdkClient:
        def embed(self, **kwargs: object) -> object:
            return construct_type(
                type_=EmbedByTypeResponse,
                object_={
                    "id": "test",
                    "response_type": "embeddings_by_type",
                    "texts": kwargs["texts"],
                    "embeddings": {"float": [[0.5, 0.25]]},
                },
            )

    assert embed_query(SdkClient(), "Find the scanner") == (0.5, 0.25)


def test_rejects_empty_query() -> None:
    with pytest.raises(ValueError, match="query must not be empty"):
        embed_query(FakeClient(), "   ")

def test_cache_reuses_document_vectors_across_clients_and_preserves_order(tmp_path: Path) -> None:
    one, two = make_chunk("one"), make_chunk("two")
    first = FakeClient()
    original = embed_chunks(first, (one, two, one), cache_dir=tmp_path, batch_size=2)
    assert len(first.calls) == 1
    assert [item.chunk for item in original] == [one, two, one]
    assert original[0].vector == original[2].vector
    assert original[0].vector != original[1].vector

    second = FakeClient()
    assert embed_chunks(second, (two, one), cache_dir=tmp_path) == (original[1], original[0])
    assert second.calls == []
    assert len(list(tmp_path.glob("*.json"))) == 2

    embed_query(second, "find run")
    assert second.calls[0]["input_type"] == "search_query"


def test_cache_invalidates_model_content_and_format_changes(tmp_path: Path) -> None:
    chunk = make_chunk("one")
    embed_chunks(FakeClient(), (chunk,), cache_dir=tmp_path)
    changes = [
        (chunk, "another-model"),
        (replace(chunk, content_hash="new-hash", content="def run(): return 1"), EMBED_MODEL),
        (replace(chunk, start_line=2, end_line=3), EMBED_MODEL),
    ]
    for updated, model in changes:
        client = FakeClient()
        embed_chunks(client, (updated,), model=model, cache_dir=tmp_path)
        assert len(client.calls) == 1


def test_malformed_cache_entry_is_replaced(tmp_path: Path) -> None:
    chunk = make_chunk("one")
    first = embed_chunks(FakeClient(), (chunk,), cache_dir=tmp_path)
    [entry] = tmp_path.glob("*.json")
    entry.write_text("[NaN]", encoding="utf-8")

    client = FakeClient()
    assert embed_chunks(client, (chunk,), cache_dir=tmp_path) == first
    assert len(client.calls) == 1
    assert entry.read_text(encoding="utf-8") == "[0.0, 1.0]"
