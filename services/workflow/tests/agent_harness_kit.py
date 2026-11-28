"""Builds a model layer whose agent models are scripted fakes, on either provider order."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path
from typing import Any

import yaml
from py_common.llm import ModelLayer, parse_models_config
from py_common.llm.fake import ScriptedFakeChatModel, tool_call

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools" / "agent_tools" / "tests"))

import agent_testkit as kit
from lanyard_agent_tools.drafting import DRAFT_NAMESPACE

REPO = Path(__file__).resolve().parents[3]


def models_config(*, anthropic_primary: bool = False) -> Any:
    data = yaml.safe_load((REPO / "config" / "models.yaml").read_text(encoding="utf-8"))
    for role in data["roles"].values():
        role["retry"] = {"max_retries": 0, "initial_delay_s": 0, "max_delay_s": 0}
    if anthropic_primary:
        agent = data["roles"]["agent"]
        agent["primary"], agent["fallback"] = agent["fallback"], agent["primary"]
    return parse_models_config(data)


def layer_with(
    primary: ScriptedFakeChatModel,
    fallback: ScriptedFakeChatModel | None = None,
    *,
    anthropic_primary: bool = False,
) -> ModelLayer:
    config = models_config(anthropic_primary=anthropic_primary)
    agent = config.role("agent")
    overrides = {
        agent.primary.model: primary,
        agent.fallback.model: fallback or ScriptedFakeChatModel(script=[]),
    }
    return ModelLayer(config, overrides=overrides)


def draft_id(case_id: str, version: int, number: int = 1) -> str:
    return "draft-" + uuid.uuid5(DRAFT_NAMESPACE, f"{case_id}:{version}:{number}").hex[:12]


def kasun_script(*, final: Any = None) -> list[Any]:
    """The Kasun-for-Lumio run, step by step, ending with a Ready proposal."""
    steps: list[Any] = [
        tool_call("list_attachments", {}, input_tokens=900, output_tokens=20),
        tool_call("get_client_rules", {}, input_tokens=1100, output_tokens=20),
        tool_call("read_document", {"document_id": str(kit.KASUN_FILE_DOC)}, input_tokens=1300),
        tool_call("read_document", {"document_id": f"email:{kit.KASUN_EMAIL}"}, input_tokens=1500),
        tool_call("validate_nic", {"document_id": str(kit.KASUN_NIC)}, input_tokens=1600),
        tool_call("compare_names", {}, input_tokens=1700),
        tool_call(
            "search_policy",
            {"query": "nic formats and photo identity", "requirement_id": "lk.identity"},
            input_tokens=1800,
        ),
    ]
    steps.append(
        final
        if final is not None
        else tool_call(
            "propose_route",
            {
                "route": "ready",
                "items": kit.kasun_ready_items(),
                "reasons": kit.kasun_ready_reasons(),
            },
            input_tokens=2200,
            output_tokens=400,
        )
    )
    return steps
