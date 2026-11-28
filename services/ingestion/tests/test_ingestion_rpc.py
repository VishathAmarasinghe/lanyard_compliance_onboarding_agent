"""The knowledge RPC only lets the API switch policy versions (SPEC-19 R19-5, ADR-0040)."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from lanyard_ingestion.search_rpc import KnowledgeRpc
from py_common.messaging import rpc as rpc_module
from py_common.messaging.rpc import RpcRequestError


def _rpc() -> KnowledgeRpc:
    return KnowledgeRpc(cast(Any, None), cast(Any, None), cast(Any, None))


async def test_activate_is_refused_without_the_apis_sender() -> None:
    body = json.dumps(
        {"op": "activate", "document_id": "0192f5f8-0000-7000-8000-000000000001", "active": True}
    ).encode()
    for sender in (None, "lanyard_mcp"):
        token = rpc_module._sender.set(sender)
        try:
            with pytest.raises(RpcRequestError, match="only the API"):
                await _rpc()("talentbridge", body)
        finally:
            rpc_module._sender.reset(token)


async def test_an_unknown_operation_is_a_bad_request() -> None:
    with pytest.raises(RpcRequestError, match="unknown operation"):
        await _rpc()("talentbridge", b'{"op": "drop"}')
