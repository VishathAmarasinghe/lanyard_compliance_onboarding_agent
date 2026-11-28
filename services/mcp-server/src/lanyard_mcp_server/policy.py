"""Policy lookup over `rpc.knowledge` (ADR-0040): the ingestion worker answers with the agent's
own search for the caller's client (its policies and the shared country and agency rules), only
from active versions. The broker user `lanyard_mcp` may publish to that one routing key and read
its replies; it cannot switch a policy version on or off (only the API may)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Protocol

from py_common.masking import mask

from lanyard_mcp_server.credentials import Caller

log = logging.getLogger(__name__)

QUEUE = "rpc.knowledge"
MAX_CHUNKS = 5
MAX_TEXT = 2000


class Requester(Protocol):
    async def request(self, queue: str, tenant: str, body: Any) -> Any: ...


class PolicyLookup:
    def __init__(self, requester: Requester | None) -> None:
        self._requester = requester

    async def lookup(self, caller: Caller, question: str) -> dict[str, Any]:
        if self._requester is None:
            return {"available": False, "detail": "Policy lookup is not configured here."}
        body = {"op": "search", "request": {"scope": caller.client_id, "query": question[:1000]}}
        try:
            answer = await self._requester.request(QUEUE, caller.tenant_id, body)
        except (TimeoutError, asyncio.CancelledError):
            raise
        except Exception as error:
            log.warning("policy lookup failed: %s", type(error).__name__)
            return {"available": False, "detail": "The policy index did not answer; try again."}
        chunks = answer.get("chunks", []) if isinstance(answer, dict) else []
        return {
            "available": True,
            "no_rule_found": bool(answer.get("no_rule_found", not chunks))
            if isinstance(answer, dict)
            else True,
            "passages": [
                {
                    "document": chunk.get("document_title"),
                    "version": chunk.get("document_version"),
                    "section": " > ".join(chunk.get("section_path") or []),
                    "clause": chunk.get("clause"),
                    "page": chunk.get("page"),
                    "effective_date": chunk.get("effective_date"),
                    "scope": chunk.get("scope"),
                    "score": chunk.get("score"),
                    "text": mask(str(chunk.get("text", "")))[:MAX_TEXT],
                }
                for chunk in chunks[:MAX_CHUNKS]
                if isinstance(chunk, dict)
            ],
        }
