"""Calls to the NVIDIA RAG blueprint ingestor-server (INGESTOR_URL).

Used for the kiosk's delete-document and collection list/create/delete actions
when INGESTOR_URL is set. Since blueprint 2.6 the default vector DB is
Elasticsearch, which the adapter's direct pymilvus path (vectorstore.py) cannot
see at all, so these go through the ingestor's own API, which works for
Elasticsearch and Milvus alike.

Request shapes match src/nvidia_rag/ingestor_server/server.py in both v2.3.2
and v2.6.2 (FastAPI root_path "/v1"):
    GET    /v1/collections                          -> {"collections": [{"collection_name": ..}]}
    POST   /v1/collection   {"collection_name": ..} (embedding dimension is the
           server's default; 2.6 dropped the embedding_dimension field)
    DELETE /v1/collections  body: ["name", ...]
    DELETE /v1/documents?collection_name=..  body: ["doc name", ...]
Elasticsearch stores collection names lowercased (2.6 elastic_vdb.py).
"""
from __future__ import annotations

from typing import Any, List

import httpx

from .config import settings

_TIMEOUT_S = 30.0
# Tests inject an httpx.MockTransport here; None = real network.
_transport: httpx.AsyncBaseTransport | None = None


def enabled() -> bool:
    return bool(settings.ingestor_url)


async def _request(method: str, path: str, what: str, **kw: Any) -> httpx.Response:
    url = settings.ingestor_url.rstrip("/") + path
    async with httpx.AsyncClient(timeout=_TIMEOUT_S, transport=_transport) as c:
        r = await c.request(method, url, **kw)
    if r.status_code >= 300:
        raise RuntimeError(f"ingestor {what} HTTP {r.status_code}: {r.text[:200]}")
    return r


async def list_collections() -> List[str]:
    r = await _request("GET", "/v1/collections", "list collections")
    return [
        col.get("collection_name")
        for col in (r.json().get("collections") or [])
        if col.get("collection_name")
    ]


async def create_collection(name: str) -> None:
    await _request("POST", "/v1/collection", "create collection",
                   json={"collection_name": name})


async def delete_collection(name: str) -> None:
    _known.discard(name.lower())
    await _request("DELETE", "/v1/collections", "delete collection", json=[name])


# Collections known to exist (lowercased: Elasticsearch stores names lowercased).
# NVIDIA RAG 2.6 rag-server answers 400 and the ingestor 500 for a collection
# that does not exist ("Ensure a collection is created using POST /collection
# endpoint first"), and nothing creates the adapter's default collection, so
# every RAG answer and kiosk upload failed on a fresh install (lab install,
# 2026-12-11). ensure_collection creates it on first use; one GET per name.
_known: set[str] = set()


async def ensure_collection(name: str) -> bool:
    """Make sure `name` exists in the blueprint's vector DB. True if it does now."""
    key = (name or "").lower()
    if not key or not enabled():
        return False
    if key in _known:
        return True
    existing = {c.lower() for c in await list_collections()}
    if key not in existing:
        try:
            await create_collection(name)
        except RuntimeError as exc:
            # Lost a race with another create, or the server already has it.
            if "exist" not in str(exc).lower():
                raise
    _known.add(key)
    return True


async def delete_document(collection: str, name: str) -> None:
    await _request("DELETE", "/v1/documents", "delete document",
                   params={"collection_name": collection}, json=[name])
