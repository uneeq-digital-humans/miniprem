"""Conversation modes: LLM only, RAG + LLM, RAG + guardrails + LLM (app/modes.py)."""
import json
import os
from types import SimpleNamespace

os.environ.setdefault("PROMPT_FILE", "/nonexistent")  # use fallback prompt

import pytest  # noqa: E402

from app import modes  # noqa: E402
from app.translate import build_rag_chat_payload, build_rag_payload, openai_chunk  # noqa: E402


def _cfg(monkeypatch, tmp_path, conversation_mode="", rag_mode="blueprint", guardrails=False):
    monkeypatch.setattr(modes, "settings", SimpleNamespace(
        conversation_mode=conversation_mode, rag_mode=rag_mode,
        guardrails_available=guardrails,
    ))
    monkeypatch.setattr(modes, "_MODE_FILE", str(tmp_path / "mode.json"))
    monkeypatch.setattr(modes, "_override", None)


# ---- routing table ----------------------------------------------------------

@pytest.mark.parametrize("mode,rag_mode,guardrails,prompt_rag,v1_rag,flag,kb", [
    # unset: behaviour from before modes (prompt follows RAG_MODE, /v1 direct)
    ("", "blueprint", False, True, False, None, True),
    ("", "local", False, False, False, None, True),
    # LLM only: nothing goes to rag-server, no retrieval
    ("llm", "blueprint", True, False, False, None, False),
    ("llm", "local", False, False, False, None, False),
    # RAG + LLM: both paths through rag-server, guardrails explicitly off
    ("rag", "blueprint", True, True, True, False, True),
    ("rag", "local", False, False, False, False, True),
    # RAG + guardrails + LLM
    ("rag_guardrails", "blueprint", True, True, True, True, True),
])
def test_routing(monkeypatch, tmp_path, mode, rag_mode, guardrails, prompt_rag, v1_rag, flag, kb):
    _cfg(monkeypatch, tmp_path, mode, rag_mode, guardrails)
    assert modes.prompt_via_rag_server() is prompt_rag
    assert modes.v1_via_rag_server() is v1_rag
    assert modes.enable_guardrails() is flag
    assert modes.retrieval_on() is kb


def test_guardrails_mode_without_guardrails_falls_back_to_rag(monkeypatch, tmp_path):
    _cfg(monkeypatch, tmp_path, "rag_guardrails", "blueprint", guardrails=False)
    assert modes.current() == modes.RAG
    assert modes.enable_guardrails() is False
    assert modes.RAG_GUARDRAILS not in modes.available()


def test_unknown_mode_is_ignored(monkeypatch, tmp_path):
    _cfg(monkeypatch, tmp_path, "everything")
    assert modes.current() == ""


@pytest.mark.parametrize("raw,want", [
    ("LLM", "llm"), ("llm-only", "llm"), ("RAG + LLM", "rag"),
    ("rag-guardrails", "rag_guardrails"), ("RAG + Guardrails + LLM", "rag_guardrails"),
])
def test_mode_spellings(raw, want):
    assert modes.normalise(raw) == want


def test_runtime_override_persists_and_clears(monkeypatch, tmp_path):
    _cfg(monkeypatch, tmp_path, "rag", "blueprint", guardrails=True)
    assert modes.set_override("rag_guardrails") == "rag_guardrails"
    assert json.loads((tmp_path / "mode.json").read_text()) == {"mode": "rag_guardrails"}
    monkeypatch.setattr(modes, "_override", None)
    modes.load_override()
    assert modes.current() == "rag_guardrails"
    modes.clear_override()
    assert modes.current() == "rag"
    assert not (tmp_path / "mode.json").exists()


def test_runtime_override_rejects_unavailable_mode(monkeypatch, tmp_path):
    _cfg(monkeypatch, tmp_path, "rag", "blueprint", guardrails=False)
    with pytest.raises(ValueError):
        modes.set_override("rag_guardrails")
    with pytest.raises(ValueError):
        modes.set_override("nonsense")


# ---- rag-server request shapes ----------------------------------------------

def test_prompt_payload_carries_guardrails_flag_only_when_set():
    assert "enable_guardrails" not in build_rag_payload("hi", [], [], True, {})
    assert build_rag_payload("hi", [], [], True, {}, enable_guardrails=True)["enable_guardrails"] is True
    assert build_rag_payload("hi", [], [], True, {}, enable_guardrails=False)["enable_guardrails"] is False


def test_kiosk_body_becomes_rag_server_request():
    body = {
        "model": "kiosk-model-name",
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": 1.4,          # rag-server caps at 1.0
        "top_p": 0.0,                # rag-server floor is 0.1
        "max_tokens": 512,
        "collection_names": ["kiosk_docs"],
        "messages": [
            {"role": "system", "content": "You are Sophie."},
            {"role": "system", "content": "Answer briefly."},
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi there"},
            {"role": "user", "content": "what is the warranty?"},
        ],
    }
    p = build_rag_chat_payload(body, use_kb_default=True, enable_guardrails=True)
    assert p["messages"][0] == {"role": "system", "content": "You are Sophie.\n\nAnswer briefly."}
    assert [m["role"] for m in p["messages"]] == ["system", "user", "assistant", "user"]
    assert p["collection_names"] == ["kiosk_docs"]
    assert p["use_knowledge_base"] is True
    assert p["enable_guardrails"] is True
    assert p["temperature"] == 1.0 and p["top_p"] == 0.1 and p["max_tokens"] == 512
    # OpenAI-only fields and the kiosk's model name do not reach rag-server
    assert "stream_options" not in p and "model" not in p


def test_kiosk_body_ends_on_a_user_turn():
    body = {"messages": [{"role": "user", "content": "q"}, {"role": "assistant", "content": "partial"}]}
    p = build_rag_chat_payload(body, use_kb_default=True)
    assert p["messages"][-1]["role"] == "user"
    assert "enable_guardrails" not in p


def test_kiosk_kb_switch_and_default_collection():
    p = build_rag_chat_payload(
        {"messages": [{"role": "user", "content": "q"}], "use_knowledge_base": False},
        use_kb_default=True,
    )
    assert p["use_knowledge_base"] is False
    assert len(p["collection_names"]) == 1


def test_openai_chunk_shape():
    frame = openai_chunk("Hel", "m", "id1")
    assert frame.startswith(b"data: ") and frame.endswith(b"\n\n")
    j = json.loads(frame[6:])
    assert j["choices"][0]["delta"] == {"content": "Hel"}
    end = json.loads(openai_chunk("", "m", "id1", finish="stop")[6:])
    assert end["choices"][0] == {"index": 0, "delta": {}, "finish_reason": "stop"}


@pytest.mark.parametrize("content", ["[1, 2]", '"rag"', "42", "null", "{not json"])
def test_load_override_ignores_malformed_file(monkeypatch, tmp_path, content):
    _cfg(monkeypatch, tmp_path, "rag")
    (tmp_path / "mode.json").write_text(content)
    modes.load_override()
    assert modes._override is None
