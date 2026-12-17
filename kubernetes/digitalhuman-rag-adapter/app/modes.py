"""Conversation modes: LLM only, RAG + LLM, RAG + guardrails + LLM.

The mode decides where BOTH conversation entrypoints send a turn: the platform's
voice path (/prompt/openai, /api/v1/prediction) and the kiosk's typed path
(/v1/chat/completions).

    llm             Straight to the LLM (LLM_URL). No retrieval, no guardrails.
                    Lowest latency.
    rag             Retrieval + LLM. With RAG_MODE=blueprint every turn goes to
                    NVIDIA rag-server with enable_guardrails=false; with
                    RAG_MODE=local the adapter's own Milvus Lite store is used.
    rag_guardrails  As rag, through rag-server with enable_guardrails=true, so
                    NeMo Guardrails checks the question and the answer. Needs
                    RAG_MODE=blueprint and a rag-server deployed with
                    NEMO_GUARDRAILS_URL (GUARDRAILS_AVAILABLE=true).

CONVERSATION_MODE unset keeps the behaviour from before modes existed: /prompt
follows RAG_MODE, and /v1 goes straight to the LLM in blueprint mode.

rag-server 2.6.2 reads `enable_guardrails` per request (Prompt model in
src/nvidia_rag/rag_server/server.py), so the adapter can switch between rag and
rag_guardrails at runtime without restarting rag-server.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Optional

from .config import settings

log = logging.getLogger("rag-adapter.modes")

LLM = "llm"
RAG = "rag"
RAG_GUARDRAILS = "rag_guardrails"
MODES = (LLM, RAG, RAG_GUARDRAILS)

_MODE_FILE = "/data/conversation_mode.json"
_override: Optional[str] = None  # runtime choice from the kiosk, persisted to /data


def normalise(value: Optional[str]) -> str:
    """Lower-cased mode name, accepting a few spellings. '' means unset."""
    v = "_".join(re.split(r"[\s+\-_]+", (value or "").strip().lower())).strip("_")
    aliases = {
        "llm_only": LLM,
        "rag_llm": RAG,
        "rag_guardrails_llm": RAG_GUARDRAILS,
        "guardrails": RAG_GUARDRAILS,
    }
    v = aliases.get(v, v)
    return v if v in MODES else ""


def available() -> list[str]:
    """Modes this deployment can actually run."""
    out = [LLM, RAG]
    if settings.rag_mode == "blueprint" and settings.guardrails_available:
        out.append(RAG_GUARDRAILS)
    return out


def _configured() -> str:
    raw = settings.conversation_mode
    mode = normalise(raw)
    if raw and not mode:
        log.warning("CONVERSATION_MODE=%r is not one of %s; ignoring it", raw, ", ".join(MODES))
    return mode


def current() -> str:
    """The effective mode, or '' when no mode is configured (legacy routing).

    A mode this deployment cannot run (rag_guardrails without guardrails
    installed) falls back to rag rather than failing every turn.
    """
    mode = _override or _configured()
    if mode == RAG_GUARDRAILS and RAG_GUARDRAILS not in available():
        log.warning("rag_guardrails requested but guardrails are not available here; using rag")
        return RAG
    return mode


def set_override(mode: str) -> str:
    """Persist a runtime mode chosen from the kiosk. Returns the stored mode."""
    global _override
    m = normalise(mode)
    if not m:
        raise ValueError(f"unknown conversation mode {mode!r}; use one of {', '.join(MODES)}")
    if m not in available():
        raise ValueError(f"conversation mode {m!r} is not available on this deployment")
    _override = m
    try:
        os.makedirs(os.path.dirname(_MODE_FILE), exist_ok=True)
        with open(_MODE_FILE, "w") as fh:
            json.dump({"mode": m}, fh)
    except OSError as exc:
        log.warning("could not persist conversation mode: %s", exc)
    return m


def clear_override() -> None:
    global _override
    _override = None
    try:
        os.remove(_MODE_FILE)
    except OSError:
        pass


def load_override() -> None:
    global _override
    try:
        with open(_MODE_FILE) as fh:
            data = json.load(fh)
        # A valid file holds an object; anything else (array, string, number) is ignored.
        _override = normalise(data.get("mode")) or None if isinstance(data, dict) else None
    except (OSError, ValueError):
        _override = None


def retrieval_on() -> bool:
    """False only in LLM-only mode."""
    return current() != LLM


def prompt_via_rag_server() -> bool:
    """Voice path (/prompt): send the turn to rag-server?"""
    mode = current()
    if mode == LLM:
        return False
    return settings.rag_mode == "blueprint"


def v1_via_rag_server() -> bool:
    """Kiosk path (/v1/chat/completions): send the turn to rag-server?

    Unset mode keeps the old behaviour (straight to the LLM) so existing
    deployments do not change when they pick up this image.
    """
    return current() in (RAG, RAG_GUARDRAILS) and settings.rag_mode == "blueprint"


def enable_guardrails() -> Optional[bool]:
    """Value for rag-server's per-request enable_guardrails, or None to omit it.

    rag sends False explicitly so a rag-server deployed with guardrails on
    (ENABLE_GUARDRAILS=True) still honours a kiosk switch to plain rag.
    """
    mode = current()
    if mode == RAG_GUARDRAILS:
        return True
    if mode == RAG:
        return False
    return None


def describe() -> dict:
    return {
        "mode": current() or None,
        "configured": _configured() or None,
        "override": _override,
        "available": available(),
        "rag_mode": settings.rag_mode,
        "knowledge_base": retrieval_on(),
    }


load_override()
