"""Kiosk /v1/chat/completions and platform /prompt routing per conversation mode.

rag-server and the LLM are stubbed; no network.
"""
import json
import os
from types import SimpleNamespace

os.environ.setdefault("PROMPT_FILE", "/nonexistent")
os.environ.setdefault("REDIS_URL", "")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import main, modes  # noqa: E402
from app import rag_client  # noqa: E402


def _rag_chunk(text):
    return {"choices": [{"index": 0, "finish_reason": None,
                         "message": {"role": "assistant", "content": text},
                         "delta": {"role": None, "content": text}}]}


@pytest.fixture
def wired(monkeypatch, tmp_path):
    calls = {"rag": [], "llm": []}

    async def fake_stream_chat(payload):
        calls["rag"].append(payload)
        for t in ("Warranty ", "is ", "3 years."):
            yield _rag_chunk(t)

    async def fake_served():
        return "google/gemma-4-26B-A4B-it"

    async def fake_llm_stream(messages):
        calls["llm"].append(messages)
        yield "direct"

    monkeypatch.setattr(main, "stream_chat", fake_stream_chat)
    monkeypatch.setattr(rag_client, "stream_chat", fake_stream_chat)  # complete_chat uses it
    monkeypatch.setattr(main, "_served_model", fake_served)
    monkeypatch.setattr(main.llm, "stream", fake_llm_stream)
    monkeypatch.setattr(modes, "_MODE_FILE", str(tmp_path / "mode.json"))
    monkeypatch.setattr(modes, "_override", None)

    def set_mode(mode, rag_mode="blueprint", guardrails=True):
        monkeypatch.setattr(modes, "settings", SimpleNamespace(
            conversation_mode=mode, rag_mode=rag_mode, guardrails_available=guardrails))
    return SimpleNamespace(client=TestClient(main.app), calls=calls, set_mode=set_mode)


def _sse_text(resp):
    out, done = [], False
    for line in resp.text.splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            done = True
            continue
        delta = json.loads(data)["choices"][0]["delta"]
        out.append(delta.get("content", ""))
    return "".join(out), done


KIOSK = {"model": "x", "stream": True, "collection_names": ["kiosk_docs"],
         "messages": [{"role": "system", "content": "You are Sophie."},
                      {"role": "user", "content": "what is the warranty?"}]}


@pytest.mark.parametrize("mode,flag", [("rag", False), ("rag_guardrails", True)])
def test_kiosk_chat_goes_through_rag_server(wired, mode, flag):
    wired.set_mode(mode)
    r = wired.client.post("/v1/chat/completions", json=KIOSK)
    assert r.status_code == 200
    text, done = _sse_text(r)
    assert text == "Warranty is 3 years." and done
    sent = wired.calls["rag"][-1]
    assert sent["enable_guardrails"] is flag
    assert sent["collection_names"] == ["kiosk_docs"]
    assert sent["messages"][-1] == {"role": "user", "content": "what is the warranty?"}


@pytest.mark.parametrize("server_kb", [True, False])
@pytest.mark.parametrize("mode", ["rag", "rag_guardrails"])
def test_kiosk_use_knowledge_base_false_does_not_switch_off_retrieval(wired, monkeypatch, mode, server_kb):
    """Lab install, 2026-12-13: the kiosk (generation=nim) retrieves via /v1/search and then
    sends use_knowledge_base=false. In the RAG modes the server setting must win, or
    rag-server skips retrieval and answers without the documents."""
    wired.set_mode(mode)
    monkeypatch.setattr(main, "_use_kb_override", server_kb)
    r = wired.client.post("/v1/chat/completions", json={**KIOSK, "use_knowledge_base": False})
    assert r.status_code == 200
    assert wired.calls["rag"][-1]["use_knowledge_base"] is server_kb


def test_kiosk_chat_non_streaming_through_rag_server(wired):
    wired.set_mode("rag")
    r = wired.client.post("/v1/chat/completions", json={**KIOSK, "stream": False})
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "Warranty is 3 years."


def test_platform_prompt_in_guardrails_mode_sets_flag(wired):
    wired.set_mode("rag_guardrails")
    r = wired.client.post("/prompt/openai", json={"question": "hi", "streaming": True})
    assert r.status_code == 200
    assert wired.calls["rag"][-1]["enable_guardrails"] is True


def test_platform_prompt_in_llm_mode_skips_rag_server(wired):
    wired.set_mode("llm")
    r = wired.client.post("/prompt/openai", json={"question": "hi", "streaming": True})
    assert r.status_code == 200
    assert "direct" in r.text
    assert wired.calls["rag"] == [] and len(wired.calls["llm"]) == 1
    system = wired.calls["llm"][0][0]["content"]
    assert "<context>" not in system  # no retrieval block


def test_mode_endpoint_reports_and_switches(wired):
    wired.set_mode("rag", guardrails=True)
    got = wired.client.get("/admin/conversation-mode").json()
    assert got["mode"] == "rag" and "rag_guardrails" in got["available"]
    r = wired.client.post("/admin/conversation-mode", json={"mode": "llm"})
    assert r.status_code == 200 and r.json()["mode"] == "llm" and r.json()["knowledge_base"] is False
    r = wired.client.post("/admin/conversation-mode", json={"mode": None})
    assert r.json()["mode"] == "rag"


def test_mode_endpoint_rejects_guardrails_when_not_installed(wired):
    wired.set_mode("rag", guardrails=False)
    r = wired.client.post("/admin/conversation-mode", json={"mode": "rag_guardrails"})
    assert r.status_code == 400
