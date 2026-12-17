"""Request/response shapes the adapter uses against NVIDIA RAG rag-server and
ingestor-server (blueprint v2.6.2, images 2.6.0; also valid for 2.3.x).

No network: rag-server and ingestor-server are stubbed with httpx.MockTransport.
"""
import asyncio
import json
import os
from types import SimpleNamespace

os.environ.setdefault("PROMPT_FILE", "/nonexistent")  # use fallback prompt

import httpx  # noqa: E402

from app import ingestor_client, rag_client  # noqa: E402
from app.config import settings  # noqa: E402
from app.translate import (  # noqa: E402
    RAG_MAX_RERANKER_TOP_K,
    build_rag_payload,
    build_search_payload,
)


# ---- rag-server request bodies ----------------------------------------------

def test_payload_uses_collection_names_list_by_default():
    payload = build_rag_payload("hi", [], [], streaming=True, override={})
    assert payload["collection_names"] == [settings.collection_name]
    assert "collection_name" not in payload


def test_payload_accepts_collection_names_override():
    payload = build_rag_payload(
        "hi", [], [], streaming=True, override={"collectionNames": ["a", "b"]}
    )
    assert payload["collection_names"] == ["a", "b"]


def test_search_payload_uses_reranker_top_k_not_top_k():
    body = build_search_payload("q", "docs", 4)
    assert body == {"query": "q", "collection_names": ["docs"], "reranker_top_k": 4}
    assert "top_k" not in body and "collection_name" not in body


def test_search_payload_clamps_to_server_bounds():
    # DocumentSearch.reranker_top_k is ge=1, le=25 in 2.3.2 and 2.6.2.
    assert build_search_payload("q", "c", 50)["reranker_top_k"] == RAG_MAX_RERANKER_TOP_K == 25
    assert build_search_payload("q", "c", 0)["reranker_top_k"] == 1


# ---- rag-server non-streaming call reads the SSE body -----------------------

def _chunk(content="", finish=None):
    # Shape of a 2.6.2 ChainResponse streaming chunk (response_generator.py):
    # content in BOTH message and delta, no "[DONE]" terminator.
    return "data: " + json.dumps({
        "id": "x", "object": "chat.completion.chunk", "model": "m",
        "choices": [{"index": 0, "finish_reason": finish,
                     "message": {"role": "assistant", "content": content},
                     "delta": {"role": None, "content": content}}],
    }) + "\n\n"


def test_complete_chat_joins_rag_server_sse(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        sse = _chunk("Hello <uneeq:action_wavehello /> ") + _chunk("there.") + _chunk("", "stop")
        return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(rag_client, "shared_client", lambda: client)
    payload = build_rag_payload("hi", [], [], streaming=False, override={})
    resp = asyncio.run(rag_client.complete_chat(payload))
    assert resp["choices"][0]["message"]["content"] == "Hello <uneeq:action_wavehello /> there."
    assert seen["body"]["collection_names"] == [settings.collection_name]


def test_complete_chat_still_reads_plain_json(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(rag_client, "shared_client", lambda: client)
    resp = asyncio.run(rag_client.complete_chat({"messages": []}))
    assert resp["choices"][0]["message"]["content"] == "ok"


# ---- ingestor-server calls ----------------------------------------------------

def _ingestor(monkeypatch, handler):
    # Settings is a frozen dataclass: swap the module's reference instead.
    monkeypatch.setattr(ingestor_client, "settings", SimpleNamespace(ingestor_url="http://ingestor:8082/"))
    monkeypatch.setattr(ingestor_client, "_transport", httpx.MockTransport(handler))


def test_ingestor_list_collections(monkeypatch):
    def handler(request):
        assert (request.method, request.url.path) == ("GET", "/v1/collections")
        return httpx.Response(200, json={"total_collections": 2, "collections": [
            {"collection_name": "multimodal_data", "num_entities": 3},
            {"collection_name": "acme"}]})

    _ingestor(monkeypatch, handler)
    assert asyncio.run(ingestor_client.list_collections()) == ["multimodal_data", "acme"]


def test_ingestor_create_collection_sends_no_dimension(monkeypatch):
    def handler(request):
        assert (request.method, request.url.path) == ("POST", "/v1/collection")
        # 2.6 dropped embedding_dimension; the server picks it (2048 by default).
        assert json.loads(request.content) == {"collection_name": "acme"}
        return httpx.Response(200, json={"message": "ok", "collection_name": "acme"})

    _ingestor(monkeypatch, handler)
    asyncio.run(ingestor_client.create_collection("acme"))


def test_ingestor_delete_collection_body_is_name_list(monkeypatch):
    def handler(request):
        assert (request.method, request.url.path) == ("DELETE", "/v1/collections")
        assert json.loads(request.content) == ["acme"]
        return httpx.Response(200, json={"message": "ok"})

    _ingestor(monkeypatch, handler)
    asyncio.run(ingestor_client.delete_collection("acme"))


def test_ingestor_delete_document_query_and_body(monkeypatch):
    def handler(request):
        assert (request.method, request.url.path) == ("DELETE", "/v1/documents")
        assert request.url.params["collection_name"] == "acme"
        assert json.loads(request.content) == ["manual.pdf"]
        return httpx.Response(200, json={"message": "ok", "documents": []})

    _ingestor(monkeypatch, handler)
    asyncio.run(ingestor_client.delete_document("acme", "manual.pdf"))


def test_ingestor_error_raises(monkeypatch):
    _ingestor(monkeypatch, lambda request: httpx.Response(500, json={"message": "boom"}))
    try:
        asyncio.run(ingestor_client.delete_document("acme", "x.pdf"))
    except RuntimeError as exc:
        assert "HTTP 500" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")


# ---- default collection: RAG 2.6 refuses a missing one (lab install, 2026-12-11) ----

def test_ensure_collection_creates_a_missing_collection_once(monkeypatch):
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path, req.content.decode() if req.content else ""))
        if req.method == "GET":
            return httpx.Response(200, json={"collections": [{"collection_name": "other"}]})
        return httpx.Response(200, json={"message": "Collection created"})

    _ingestor(monkeypatch, handler)
    monkeypatch.setattr(ingestor_client, "_known", set())
    assert asyncio.run(ingestor_client.ensure_collection("multimodal_data")) is True
    assert ("POST", "/v1/collection", json.dumps({"collection_name": "multimodal_data"})) in [
        (m, p, json.dumps(json.loads(b)) if b else b) for m, p, b in calls]
    n = len(calls)
    asyncio.run(ingestor_client.ensure_collection("MULTIMODAL_DATA"))  # cached, case-insensitive
    assert len(calls) == n


def test_ensure_collection_skips_create_when_present(monkeypatch):
    calls = []

    def handler(req):
        calls.append(req.method)
        return httpx.Response(200, json={"collections": [{"collection_name": "multimodal_data"}]})

    _ingestor(monkeypatch, handler)
    monkeypatch.setattr(ingestor_client, "_known", set())
    asyncio.run(ingestor_client.ensure_collection("multimodal_data"))
    assert calls == ["GET"]


def test_ensure_collection_tolerates_already_exists(monkeypatch):
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json={"collections": []})
        return httpx.Response(409, json={"message": "Collection already exists"})

    _ingestor(monkeypatch, handler)
    monkeypatch.setattr(ingestor_client, "_known", set())
    assert asyncio.run(ingestor_client.ensure_collection("x")) is True
