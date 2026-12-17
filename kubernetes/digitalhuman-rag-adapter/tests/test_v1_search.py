"""Kiosk retrieval: POST /v1/search passes through to NVIDIA rag-server /v1/search."""
import json
import os
from types import SimpleNamespace

os.environ.setdefault("PROMPT_FILE", "/nonexistent")
os.environ.setdefault("REDIS_URL", "")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main, modes  # noqa: E402

RESULTS = {"total_results": 1, "results": [{"document_name": "lab.pdf", "content": "Tuesday 14:00 UTC", "score": 0.9}]}


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self.content = json.dumps(payload).encode()
        self.text = self.content.decode()


@pytest.fixture
def wired(monkeypatch, tmp_path):
    sent = []
    state = {"status": 200}

    class _Client:
        async def post(self, url, json=None, **kw):
            sent.append((url, json))
            return _Resp(state["status"], RESULTS if state["status"] == 200 else {"detail": "x"})

    ensured = []

    async def fake_ensure(payload):
        ensured.append(list(payload.get("collection_names") or []))

    monkeypatch.setattr(main, "shared_client", lambda: _Client())
    monkeypatch.setattr(main, "_ensure_rag_collections", fake_ensure)
    import dataclasses
    monkeypatch.setattr(main, "settings", dataclasses.replace(main.settings, rag_base_url="http://rag-server:8081"))
    monkeypatch.setattr(modes, "_MODE_FILE", str(tmp_path / "mode.json"))
    monkeypatch.setattr(modes, "_override", None)

    def set_mode(mode):
        monkeypatch.setattr(modes, "settings", SimpleNamespace(
            conversation_mode=mode, rag_mode="blueprint", guardrails_available=True))
    return SimpleNamespace(client=TestClient(main.app), sent=sent, ensured=ensured, state=state, set_mode=set_mode)


@pytest.mark.parametrize("mode", ["rag", "rag_guardrails"])
def test_search_passes_through_in_rag_modes(wired, mode):
    wired.set_mode(mode)
    r = wired.client.post("/v1/search", json={"query": "maintenance window?", "reranker_top_k": 4,
                                              "vdb_endpoint": "http://evil:19530", "embedding_endpoint": "http://evil"})
    assert r.status_code == 200 and r.json() == RESULTS
    url, body = wired.sent[-1]
    assert url == "http://rag-server:8081/v1/search"
    assert body["query"] == "maintenance window?" and body["reranker_top_k"] == 4
    assert "vdb_endpoint" not in body and "embedding_endpoint" not in body
    assert body["collection_names"] == [main.settings.collection_name]
    assert wired.ensured[-1] == [main.settings.collection_name]


def test_search_keeps_the_kiosk_collections(wired):
    wired.set_mode("rag")
    wired.client.post("/v1/search", json={"query": "q", "collection_names": ["kiosk_docs"]})
    assert wired.sent[-1][1]["collection_names"] == ["kiosk_docs"]


def test_llm_mode_returns_empty_without_calling_rag(wired):
    wired.set_mode("llm")
    r = wired.client.post("/v1/search", json={"query": "q"})
    assert r.status_code == 200 and r.json() == {"total_results": 0, "results": []}
    assert wired.sent == []


def test_rag_server_error_is_empty_not_an_error(wired):
    wired.set_mode("rag")
    wired.state["status"] = 400
    r = wired.client.post("/v1/search", json={"query": "q"})
    assert r.status_code == 200 and r.json()["results"] == []


def test_empty_query_is_empty(wired):
    wired.set_mode("rag")
    assert wired.client.post("/v1/search", json={}).json()["results"] == []
    assert wired.sent == []
