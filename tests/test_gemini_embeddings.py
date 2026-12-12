"""Tests for GeminiEmbeddingProvider (google-genai)."""
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from memory.embeddings.gemini import GeminiEmbeddingProvider


@pytest.mark.asyncio
async def test_embed_text_mocked():
    provider = GeminiEmbeddingProvider(api_key="test-key")
    mock_client = MagicMock()
    mock_client.models.embed_content.return_value = SimpleNamespace(
        embeddings=[SimpleNamespace(values=[0.1, 0.2, 0.3])]
    )
    provider._client = mock_client

    vec = await provider.embed_text("hello world")
    assert vec == [0.1, 0.2, 0.3]
    mock_client.models.embed_content.assert_called_once()
    kwargs = mock_client.models.embed_content.call_args.kwargs
    assert kwargs["model"] == "models/gemini-embedding-001"
    assert kwargs["contents"] == "hello world"
    assert kwargs["config"].task_type == "RETRIEVAL_DOCUMENT"


@pytest.mark.asyncio
async def test_embed_batch_mocked_preserves_order():
    provider = GeminiEmbeddingProvider(api_key="test-key")
    mock_client = MagicMock()
    mock_client.models.embed_content.return_value = SimpleNamespace(
        embeddings=[
            SimpleNamespace(values=[1.0, 0.0]),
            SimpleNamespace(values=[0.0, 2.0]),
            SimpleNamespace(values=[3.0, 4.0]),
        ]
    )
    provider._client = mock_client

    vecs = await provider.embed_batch(["first", "second", "third"])
    assert vecs == [[1.0, 0.0], [0.0, 2.0], [3.0, 4.0]]
    kwargs = mock_client.models.embed_content.call_args.kwargs
    assert kwargs["model"] == "models/gemini-embedding-001"
    assert kwargs["contents"] == ["first", "second", "third"]
    assert kwargs["config"].task_type == "RETRIEVAL_DOCUMENT"


def test_reads_api_key_from_agent_config(monkeypatch):
    monkeypatch.setattr(
        "memory.embeddings.gemini.get_agent_config",
        lambda: SimpleNamespace(gemini_api_key="cfg-key-123"),
    )
    provider = GeminiEmbeddingProvider()
    assert provider._api_key == "cfg-key-123"


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_chromadb_semantic_ranking(tmp_path):
    if os.environ.get("JARVIS_LIVE_TESTS") != "1":
        pytest.skip("Set JARVIS_LIVE_TESTS=1 to run live embedding test")

    import chromadb

    provider = GeminiEmbeddingProvider()
    if not provider._api_key:
        pytest.skip("GEMINI_API_KEY not configured")

    docs = [
        "Paris is the capital of France",
        "Bananas are yellow",
        "The GPU has 4 GB of memory",
    ]
    doc_vecs = await provider.embed_batch(docs)
    assert len(doc_vecs) == 3
    assert all(len(v) == 3072 for v in doc_vecs)

    client = chromadb.PersistentClient(path=str(tmp_path / "chroma_test"))
    col = client.create_collection(name="test_emb", metadata={"hnsw:space": "cosine"})
    col.add(
        ids=["d0", "d1", "d2"],
        documents=docs,
        embeddings=doc_vecs,
    )

    q_vec = await provider.embed_text("what is the capital of France")
    res = col.query(query_embeddings=[q_vec], n_results=3)
    assert res["documents"][0][0] == "Paris is the capital of France"


@pytest.mark.asyncio
async def test_embed_query_uses_retrieval_query():
    provider = GeminiEmbeddingProvider(api_key="test-key")
    mock_client = MagicMock()
    mock_client.models.embed_content.return_value = SimpleNamespace(
        embeddings=[SimpleNamespace(values=[0.5, 0.6])]
    )
    provider._client = mock_client

    vec = await provider.embed_query("search query")
    assert vec == [0.5, 0.6]
    kwargs = mock_client.models.embed_content.call_args.kwargs
    assert kwargs["config"].task_type == "RETRIEVAL_QUERY"


@pytest.mark.asyncio
async def test_chroma_search_calls_embed_query(tmp_path):
    from memory.adapters.chroma import ChromaLongTermAdapter

    mock_provider = MagicMock()
    async def _eq(q):
        return [0.1, 0.2, 0.3]
    mock_provider.embed_query = MagicMock(side_effect=_eq)

    adapter = ChromaLongTermAdapter.__new__(ChromaLongTermAdapter)
    adapter._embedding_provider = mock_provider
    adapter._get_target_collection = MagicMock(
        return_value=MagicMock(
            query=MagicMock(return_value={"ids": [[]], "documents": [[]], "metadatas": [[]], "distances": [[]]})
        )
    )
    await adapter.search("test query")
    mock_provider.embed_query.assert_called_once_with("test query")
