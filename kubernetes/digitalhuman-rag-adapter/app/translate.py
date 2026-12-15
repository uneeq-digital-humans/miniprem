"""Translation between the UneeQ/Flowise contract and NVIDIA RAG.

Inbound  (UneeQ -> us):  Flowise prediction shape
    { "question": str,
      "history": [ {"type": "human"|"apiMessage", "message": str}, ... ],
      "streaming": bool,
      "overrideConfig": { "sessionId": str, ... } }

Outbound (us -> NVIDIA RAG): OpenAI chat-completions shape
    { "messages": [ {"role": "system"|"user"|"assistant", "content": str} ],
      "use_knowledge_base": bool, "collection_names": [str],
      "model": str, "temperature": float, "top_p": float,
      "max_tokens": int, "stream": bool }

NVIDIA RAG blueprint compatibility (rag-server 2.3.x and 2.6.x):
  * `collection_names: [str]` is the only collection selector 2.6 reads. The
    old `collection_name: str` was deprecated in 2.3 and removed from the
    Prompt/DocumentSearch models in 2.6; pydantic silently drops it, so a
    request that still sends it is answered from the server's DEFAULT
    collection. 2.3.2 already accepts `collection_names`, so one shape serves
    both versions.
  * /v1/search sizes its result with `reranker_top_k` (1..25), with or without
    the reranker. There is no `top_k` field; one sent is silently ignored.
  * rag-server has no `stream` field: /v1/chat/completions and /v1/generate
    always answer as SSE (see rag_client.complete_chat). `stream` is still
    sent because it is harmless and keeps the payload OpenAI-shaped.

The model's reply may contain UneeQ inline tags (e.g. <uneeq:action_wavehello />).
We pass them through verbatim — Renny converts/animates them. Nothing here
strips or rewrites tags.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from .config import settings
from .prompt import prompt_store

Message = Dict[str, str]


def parse_request(body: Dict[str, Any]) -> Tuple[str, List[Message], Optional[str], bool, Dict[str, Any]]:
    """Return (question, inline_history, session_id, streaming, overrides)."""
    question = (body.get("question") or body.get("prompt") or "").strip()

    override = body.get("overrideConfig") or {}
    session_id = override.get("sessionId") or body.get("sessionId")

    # streaming can arrive as "streaming" (Flowise) or "stream" (OpenAI-ish)
    streaming = bool(body.get("streaming", body.get("stream", True)))

    inline_history: List[Message] = []
    for turn in body.get("history") or []:
        ttype = (turn.get("type") or turn.get("role") or "").lower()
        text = turn.get("message") or turn.get("content") or ""
        if not text:
            continue
        if ttype in {"human", "user", "userMessage".lower()}:
            inline_history.append({"role": "user", "content": text})
        else:  # apiMessage / ai / assistant
            inline_history.append({"role": "assistant", "content": text})

    return question, inline_history, session_id, streaming, override


def build_rag_payload(
    question: str,
    remembered: List[Message],
    inline_history: List[Message],
    streaming: bool,
    override: Dict[str, Any],
    system_prompt: str | None = None,
    use_kb_default: bool | None = None,
    enable_guardrails: bool | None = None,
) -> Dict[str, Any]:
    """Assemble the OpenAI-style payload for the NVIDIA RAG server.

    `system_prompt` is the effective persona prompt (a kiosk-edited override if
    present, else the ConfigMap default). Falls back to the file-backed prompt.

    `use_kb_default` is the EFFECTIVE knowledge-base toggle (the kiosk's persisted
    /admin/use-kb override when set, else the env default). The caller supplies it
    so the runtime switch drives /prompt traffic too; falling back to the static
    env setting here would silently ignore the kiosk toggle for voice turns.
    """
    messages: List[Message] = [
        {"role": "system", "content": system_prompt or prompt_store.text}
    ]
    # Redis-remembered turns first, then any history the caller passed inline.
    messages.extend(remembered)
    messages.extend(inline_history)
    messages.append({"role": "user", "content": question})

    payload: Dict[str, Any] = {
        "messages": messages,
        "model": override.get("model", settings.rag_model),
        "temperature": override.get("temperature", settings.temperature),
        "top_p": override.get("topP", override.get("top_p", settings.top_p)),
        "max_tokens": override.get("maxTokens", settings.max_tokens),
        "stream": streaming,
        # NVIDIA RAG extensions
        "use_knowledge_base": override.get(
            "useKnowledgeBase",
            use_kb_default if use_kb_default is not None
            else settings.use_knowledge_base,
        ),
        # List form only: see the module docstring (collection_name is ignored
        # by rag-server 2.6).
        "collection_names": rag_collection_names(override),
    }
    if enable_guardrails is not None:
        payload["enable_guardrails"] = bool(enable_guardrails)
    return payload


# rag-server Prompt bounds (src/nvidia_rag/rag_server/server.py, v2.6.2): a value
# outside them is a 422, so clamp instead of failing the turn.
_RAG_BOUNDS = (
    ("temperature", 0.0, 1.0, float),
    ("top_p", 0.1, 1.0, float),
    ("max_tokens", 0, 128000, int),
)


def build_rag_chat_payload(
    body: Dict[str, Any],
    use_kb_default: bool,
    enable_guardrails: Optional[bool] = None,
) -> Dict[str, Any]:
    """Turn a kiosk OpenAI chat-completions body into a rag-server request.

    rag-server 2.6.2 requires at least one user message and a user message last;
    it does not require alternation. It APPENDS any system message to its own
    prompt.yaml system prompt, so the kiosk's persona prompt still applies.
    OpenAI-only fields (stream_options, response_format, n, ...) are dropped.
    `model` is left to the rag-server default (APP_LLM_MODELNAME) because the
    kiosk's model name may not match the served id.
    """
    messages = [m for m in (body.get("messages") or [])
                if m.get("role") in {"system", "user", "assistant"}]
    system_text = "\n\n".join(
        m["content"] for m in messages
        if m.get("role") == "system" and isinstance(m.get("content"), str) and m["content"]
    )
    turns = [m for m in messages if m.get("role") != "system"]
    while turns and turns[-1].get("role") != "user":
        turns.pop()  # rag-server rejects a request whose last turn is not the user's
    out = ([{"role": "system", "content": system_text}] if system_text else []) + turns

    names = body.get("collection_names")
    if not (isinstance(names, list) and names):
        single = body.get("collection_name")
        names = [single] if single else [settings.collection_name]

    payload: Dict[str, Any] = {
        "messages": out,
        "use_knowledge_base": bool(body.get("use_knowledge_base", use_kb_default)),
        "collection_names": [str(n) for n in names if n],
        "stream": True,
    }
    for key, lo, hi, cast in _RAG_BOUNDS:
        if body.get(key) is None:
            continue
        try:
            payload[key] = cast(max(lo, min(hi, cast(body[key]))))
        except (TypeError, ValueError):
            pass
    if body.get("stop"):
        payload["stop"] = body["stop"] if isinstance(body["stop"], list) else [body["stop"]]
    if enable_guardrails is not None:
        payload["enable_guardrails"] = bool(enable_guardrails)
    return payload


def openai_chunk(content: str, model: str, chunk_id: str, finish: Optional[str] = None) -> bytes:
    """One OpenAI chat.completion.chunk SSE frame (the shape the kiosk reader parses)."""
    frame = {
        "id": chunk_id,
        "object": "chat.completion.chunk",
        "model": model,
        "choices": [{
            "index": 0,
            "delta": {"content": content} if content else {},
            "finish_reason": finish,
        }],
    }
    return f"data: {json.dumps(frame)}\n\n".encode("utf-8")


def rag_collection_names(override: Dict[str, Any]) -> List[str]:
    """Collections for a rag-server request, from overrideConfig or the default.

    Accepts the Flowise-style `collectionName` (one) or `collectionNames` (list).
    """
    names = override.get("collectionNames")
    if isinstance(names, list) and names:
        return [str(n) for n in names if n]
    return [override.get("collectionName") or settings.collection_name]


# rag-server's DocumentSearch/Prompt bound reranker_top_k to 1..25
# (src/nvidia_rag/rag_server/server.py, v2.3.2 and v2.6.2). A larger value is a
# 422, so clamp rather than fail the request.
RAG_MAX_RERANKER_TOP_K = 25


def build_search_payload(query: str, collection: str, k: int) -> Dict[str, Any]:
    """Body for rag-server POST /v1/search (2.3.x and 2.6.x).

    `reranker_top_k` is the number of chunks returned whether or not the
    reranker is on; `vdb_top_k` (candidates fetched before reranking) is left
    to the server default (100), which is always >= reranker_top_k.
    """
    top_k = max(1, min(int(k), RAG_MAX_RERANKER_TOP_K))
    return {"query": query, "collection_names": [collection], "reranker_top_k": top_k}


# --- Response token extraction (NVIDIA / OpenAI SSE) ------------------------

def extract_token(openai_chunk: Dict[str, Any]) -> str:
    """Pull the text delta out of one OpenAI/NVIDIA streaming chunk."""
    try:
        choices = openai_chunk.get("choices") or []
        if not choices:
            return ""
        delta = choices[0].get("delta") or {}
        if "content" in delta and delta["content"]:
            return delta["content"]
        # Some servers send full message instead of delta on non-stream replies.
        msg = choices[0].get("message") or {}
        return msg.get("content", "") or ""
    except Exception:
        return ""


# --- Outbound SSE in the shape Renny/Flowise expects ------------------------

def sse_flowise(event: str, data: Any) -> bytes:
    """One Flowise-style SSE frame: `data:{"event":..,"data":..}\\n\\n`."""
    return f"data:{json.dumps({'event': event, 'data': data})}\n\n".encode("utf-8")


def flowise_final_json(answer: str, question: str, history: List[Message]) -> Dict[str, Any]:
    """Non-streaming Flowise prediction response body."""
    new_history = list(history) + [
        {"type": "human", "message": question},
        {"type": "apiMessage", "message": answer},
    ]
    return {"text": answer, "result": answer, "question": question, "history": new_history}
