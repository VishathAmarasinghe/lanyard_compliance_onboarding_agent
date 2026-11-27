"""Real provider classes over a fake HTTP transport: what each request actually carries
(SPEC-10 R10-6), and the embeddings client (R10-5)."""

from __future__ import annotations

import json
from typing import Any

import httpx2
import pytest
from langchain.agents.middleware import ModelRequest
from langchain.agents.structured_output import ProviderStrategy, ToolStrategy
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from llm_testkit import Recorder, anthropic_reply, fast_config, http, status
from py_common.llm import (
    EmbeddingModelMismatch,
    EmbeddingsUnavailable,
    ModelLayer,
    ModelRequestInvalid,
    ProviderKeys,
    model_run,
)
from py_common.llm.middleware import apply_provider_rules
from pydantic import BaseModel, SecretStr

KEYS = ProviderKeys(
    OPENAI_API_KEY=SecretStr("test-openai-key"),  # type: ignore[call-arg]
    ANTHROPIC_API_KEY=SecretStr("test-anthropic-key"),
)


@tool
def lookup_rule(client: str) -> str:
    """Look up one client's right-to-work rule."""
    return f"{client}: rule"


class Route(BaseModel):
    route: str


def _layer(openai: Recorder, anthropic: Recorder, **changes: Any) -> ModelLayer:
    return ModelLayer(
        fast_config(**changes), keys=KEYS, http_clients=http(openai=openai, anthropic=anthropic)
    )


async def _ask(layer: ModelLayer, role: str, **agent_kwargs: Any) -> Any:
    agent = layer.create_agent(role, system_prompt="You check onboarding cases.", **agent_kwargs)
    return await agent.ainvoke({"messages": [{"role": "user", "content": "Check case LY-1."}]})


async def test_an_anthropic_fallback_request_has_effort_and_no_sampling_or_forced_tool_choice() -> (
    None
):
    openai = Recorder(status(503))
    anthropic = Recorder(anthropic_reply('{"route": "needs_review"}'))
    layer = _layer(openai, anthropic)
    with model_run() as run:
        result = await _ask(
            layer, "agent", tools=[lookup_rule], response_format=ToolStrategy(Route)
        )
    assert result["structured_response"] == Route(route="needs_review")
    assert run.degraded
    assert len(openai.requests) == 3  # first call plus two retries, all 503

    (body,) = anthropic.bodies()
    assert body["model"] == "claude-opus-5-5"
    for sampling in ("temperature", "top_p", "top_k"):
        assert sampling not in body
    assert body.get("tool_choice", {"type": "auto"})["type"] == "auto"
    assert body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["type"] == "json_schema"  # ToolStrategy -> native
    assert body.get("thinking", {"type": "adaptive"})["type"] == "adaptive"
    assert "budget_tokens" not in json.dumps(body.get("thinking", {}))
    assert "fallbacks" not in body  # server-side refusal fallbacks stay off
    assert body["stream"] is True  # the agent's fallback streams long requests
    assert "cache_control" in json.dumps(body)  # breakpoint after the system prompt and tools
    # anthropic 2.x sends the API key as a bearer token.
    assert anthropic.requests[0].headers["authorization"] == "Bearer test-anthropic-key"


async def test_the_openai_primary_sends_reasoning_effort_and_no_temperature() -> None:
    def chat_completion(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-6-luna",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "triaged"},
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
            },
        )

    openai = Recorder(chat_completion)
    anthropic = Recorder(status(500))
    layer = _layer(openai, anthropic, **{"roles.utility.primary.temperature": 0.0})
    with model_run() as run:
        result = await _ask(layer, "utility")
    assert result["messages"][-1].content == "triaged"
    (body,) = openai.bodies()
    assert body["model"] == "gpt-6-luna"
    assert body["reasoning_effort"] == "low"
    assert "temperature" not in body  # gpt-6-luna rejects it; the factory drops it
    assert not anthropic.requests
    assert not run.degraded
    assert run.calls[0].usage.input_tokens == 12


async def test_an_anthropic_refusal_over_http_raises_model_refused_without_more_models() -> None:
    def refused(request: httpx2.Request) -> httpx2.Response:
        message = {
            "id": "msg_r",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [],
            "stop_reason": "refusal",
            "stop_sequence": None,
            "stop_details": {"type": "refusal", "category": "cyber", "explanation": None},
            "usage": {"input_tokens": 5, "output_tokens": 0},
        }
        return httpx2.Response(200, json=message)

    from py_common.llm import ModelRefused

    openai = Recorder(status(503))
    anthropic = Recorder(refused)
    with pytest.raises(ModelRefused):
        await _ask(_layer(openai, anthropic), "utility")
    assert len(anthropic.requests) == 1


# --------------------------------------------------------------------------------- the rules alone


def _request(model: Any, **fields: Any) -> ModelRequest[Any]:
    return ModelRequest(model=model, messages=[HumanMessage("hi")], **fields)


def test_rules_strip_sampling_and_forced_tool_choice_for_anthropic() -> None:
    layer = ModelLayer(fast_config(), keys=KEYS)
    claude = layer.chat_model("agent", attempt="fallback")
    request = apply_provider_rules(
        _request(
            claude,
            tool_choice="any",
            model_settings={"temperature": 0, "top_p": 1, "top_k": 5, "cache_control": {}},
            response_format=ToolStrategy(Route),
        )
    )
    assert request.model_settings == {"cache_control": {}}
    assert request.tool_choice == "auto"
    assert isinstance(request.response_format, ProviderStrategy)


@pytest.mark.parametrize(
    "choice",
    [
        "required",
        "lookup_rule",
        {"type": "tool", "name": "lookup_rule"},
        {"type": "function", "function": {"name": "lookup_rule"}},
    ],
)
def test_every_forced_tool_choice_becomes_auto_on_anthropic(choice: Any) -> None:
    claude = ModelLayer(fast_config(), keys=KEYS).chat_model("reader", attempt="fallback")
    assert apply_provider_rules(_request(claude, tool_choice=choice)).tool_choice == "auto"


def test_rules_leave_an_openai_request_alone_except_rejected_temperature() -> None:
    gpt = ModelLayer(fast_config(), keys=KEYS).chat_model("agent")
    request = apply_provider_rules(
        _request(gpt, tool_choice="any", model_settings={"temperature": 0})
    )
    assert request.tool_choice == "any"
    assert "temperature" not in request.model_settings  # gpt-6.1-sol rejects it


def test_an_assistant_prefill_is_caught_before_it_reaches_anthropic() -> None:
    claude = ModelLayer(fast_config(), keys=KEYS).chat_model("agent", attempt="fallback")
    request = ModelRequest(model=claude, messages=[HumanMessage("hi"), AIMessage("Sure,")])
    with pytest.raises(ModelRequestInvalid, match="prefill"):
        apply_provider_rules(request)


# --------------------------------------------------------------------------------- embeddings


def _embeddings_reply(dimensions: int) -> Any:
    def respond(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        data = [
            {"object": "embedding", "index": i, "embedding": [0.01 * i] * dimensions}
            for i in range(len(body["input"]))
        ]
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "data": data,
                "model": body["model"],
                "usage": {"prompt_tokens": 7 * len(data), "total_tokens": 7 * len(data)},
            },
        )

    return respond


async def test_embeddings_are_stamped_batched_and_costed() -> None:
    openai = Recorder(_embeddings_reply(3072))
    layer = ModelLayer(
        fast_config(**{"embeddings.batch_size": 2}), keys=KEYS, http_clients=http(openai=openai)
    )
    client = layer.embeddings()
    with model_run() as run:
        vectors = await client.aembed_documents(["a", "b", "c"])
    assert len(vectors) == 3 and all(len(v) == 3072 for v in vectors)
    assert [len(body["input"]) for body in openai.bodies()] == [2, 1]
    assert {body["dimensions"] for body in openai.bodies()} == {3072}
    assert client.stamp.as_metadata() == {
        "embedding_provider": "openai",
        "embedding_model": "text-embedding-3-large",
        "embedding_dimensions": 3072,
    }
    assert run.tokens_in == 21
    assert run.calls[0].role == "embeddings"


async def test_an_embeddings_outage_raises_embeddings_unavailable_with_no_other_model() -> None:
    openai = Recorder(status(503))
    anthropic = Recorder(status(200))
    layer = ModelLayer(
        fast_config(**{"embeddings.max_retries": 0}),
        keys=KEYS,
        http_clients=http(openai=openai, anthropic=anthropic),
    )
    with pytest.raises(EmbeddingsUnavailable):
        await layer.embeddings().aembed_query("share code")
    assert {r.url.host for r in openai.requests} == {"api.openai.com"}
    assert {json.loads(r.content)["model"] for r in openai.requests} == {"text-embedding-3-large"}
    assert not anthropic.requests


def test_a_collection_from_another_model_is_refused() -> None:
    client = ModelLayer(fast_config(), keys=KEYS).embeddings()
    client.check_compatible(client.stamp.as_metadata())
    with pytest.raises(EmbeddingModelMismatch, match="text-embedding-3-small"):
        client.check_compatible(
            {
                "embedding_provider": "openai",
                "embedding_model": "text-embedding-3-small",
                "embedding_dimensions": 1536,
            }
        )
    with pytest.raises(EmbeddingModelMismatch, match="no embedding stamp"):
        client.check_compatible({})


async def test_vectors_of_the_wrong_size_are_rejected() -> None:
    openai = Recorder(_embeddings_reply(1536))
    layer = ModelLayer(fast_config(), keys=KEYS, http_clients=http(openai=openai))
    with pytest.raises(EmbeddingModelMismatch, match="1536 dims"):
        await layer.embeddings().aembed_query("x")


# --------------------------------------------------------------------------------- credentials


async def test_without_an_api_key_the_sdk_resolves_anthropic_credentials_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # ANTHROPIC_AUTH_TOKEN stands in for the `ant auth login` profile: both come from the SDK's
    # own credential chain, which only runs when no api_key is passed.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-from-the-sdk-chain")
    openai = Recorder(status(503))
    anthropic = Recorder(anthropic_reply("ok"))
    keys = ProviderKeys(OPENAI_API_KEY=SecretStr("test-openai-key"))  # type: ignore[call-arg]
    layer = ModelLayer(
        fast_config(), keys=keys, http_clients=http(openai=openai, anthropic=anthropic)
    )
    await _ask(layer, "utility")
    assert anthropic.requests[0].headers["authorization"] == "Bearer token-from-the-sdk-chain"


def test_with_no_anthropic_credentials_at_all_the_layer_still_builds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))  # no profile on disk
    keys = ProviderKeys(OPENAI_API_KEY=SecretStr("test-openai-key"))  # type: ignore[call-arg]
    layer = ModelLayer(fast_config(), keys=keys)
    assert layer.chat_model("agent", attempt="fallback") is not None
    assert layer.middleware("agent")
