"""Helpers for the model-layer tests: a fast config and fake HTTP transports for both providers."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import yaml
from py_common.llm import ModelsConfig, Provider, parse_models_config
from py_common.llm.factory import HttpClients

REPO_ROOT = Path(__file__).resolve().parents[3]
MODELS_YAML = REPO_ROOT / "config" / "models.yaml"


def models_data() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(MODELS_YAML.read_text(encoding="utf-8"))
    return data


def fast_config(**changes: Any) -> ModelsConfig:
    """The real models.yaml with no retry delays, plus dotted-path changes.

    fast_config(**{"roles.agent.retry.max_retries": 0})
    """
    data = copy.deepcopy(models_data())
    for role in data["roles"].values():
        role["retry"] = {**role["retry"], "initial_delay_s": 0.0, "max_delay_s": 0.0}
    for path, value in changes.items():
        node = data
        *parents, leaf = path.split(".")
        for part in parents:
            node = node[part]
        node[leaf] = value
    return parse_models_config(data)


@dataclass
class Recorder:
    """A mock HTTP server: records every request body and answers with `respond`."""

    respond: Callable[[httpx2.Request], httpx2.Response]
    requests: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        request.read()
        self.requests.append(request)
        return self.respond(request)

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests]

    def clients(self) -> HttpClients:
        transport = httpx2.MockTransport(self.handle)
        return HttpClients(
            sync=httpx2.Client(transport=transport),
            async_=httpx2.AsyncClient(transport=transport),
        )


def status(code: int) -> Callable[[httpx2.Request], httpx2.Response]:
    def respond(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(code, json={"error": {"message": f"simulated {code}"}})

    return respond


def anthropic_message(
    text: str, *, input_tokens: int = 10, output_tokens: int = 3
) -> dict[str, Any]:
    return {
        "id": "msg_fake",
        "type": "message",
        "role": "assistant",
        "model": "claude-fake",
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
    }


def anthropic_reply(text: str) -> Callable[[httpx2.Request], httpx2.Response]:
    """Answers a non-streaming request with JSON, a streaming one with server-sent events."""

    def respond(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        message = anthropic_message(text)
        if not body.get("stream"):
            return httpx2.Response(200, json=message)
        start = {**message, "content": [], "stop_reason": None}
        start["usage"] = {**message["usage"], "output_tokens": 0}
        events = [
            ("message_start", {"type": "message_start", "message": start}),
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": text},
                },
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": message["usage"]["output_tokens"]},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
        sse = "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)
        return httpx2.Response(
            200, content=sse.encode(), headers={"content-type": "text/event-stream"}
        )

    return respond


def http(
    openai: Recorder | None = None, anthropic: Recorder | None = None
) -> dict[Provider, HttpClients]:
    clients: dict[Provider, HttpClients] = {}
    if openai is not None:
        clients[Provider.OPENAI] = openai.clients()
    if anthropic is not None:
        clients[Provider.ANTHROPIC] = anthropic.clients()
    return clients
