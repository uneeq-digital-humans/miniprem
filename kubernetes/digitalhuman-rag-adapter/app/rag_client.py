"""Thin async client for the NVIDIA RAG OpenAI-compatible chat endpoint."""
from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator, Dict

from .config import settings
from .http_client import shared_client
from .translate import extract_token

log = logging.getLogger("rag-adapter.rag")


def _headers() -> Dict[str, str]:
    h = {"Content-Type": "application/json", "Accept": "text/event-stream"}
    # CAUTION (rag-server 2.6): a Bearer token on /generate and /search is
    # forwarded to the vector DB as its auth token (_extract_vdb_auth_token in
    # rag_server/server.py). Leave RAG_API_KEY empty unless the token is meant
    # for the vector DB or a gateway in front of rag-server strips it.
    if settings.rag_api_key:
        h["Authorization"] = f"Bearer {settings.rag_api_key}"
    return h


def _url() -> str:
    return settings.rag_base_url.rstrip("/") + settings.rag_chat_path


async def stream_chat(payload: Dict[str, Any]) -> AsyncIterator[Dict[str, Any]]:
    """Yield parsed OpenAI/NVIDIA streaming chunks (dicts) until [DONE]."""
    client = shared_client()
    async with client.stream(
        "POST", _url(), json=payload, headers=_headers()
    ) as resp:
        resp.raise_for_status()
        async for line in resp.aiter_lines():
            if not line:
                continue
            line = line.strip()
            if line.startswith("data:"):
                line = line[len("data:"):].strip()
            if not line or line == "[DONE]":
                if line == "[DONE]":
                    return
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                log.debug("Skipping non-JSON SSE line: %r", line[:120])
                continue


async def complete_chat(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Non-streaming completion. Returns an OpenAI-style response.

    NVIDIA rag-server (2.3.x and 2.6.x) has no `stream` request field: its
    /v1/chat/completions and /v1/generate ALWAYS reply as SSE ChainResponse
    chunks (`stream` is commented out of the Prompt model in
    src/nvidia_rag/rag_server/server.py), so `resp.json()` on that body failed.
    Read the stream and join the deltas instead. stream_chat also parses a
    plain JSON body, so an OpenAI-style non-streaming server still works.
    """
    body = dict(payload)
    body["stream"] = False
    parts = [extract_token(chunk) async for chunk in stream_chat(body)]
    return {
        "object": "chat.completion",
        "choices": [{"index": 0, "finish_reason": "stop",
                     "message": {"role": "assistant", "content": "".join(parts)}}],
    }
