"""`make export-graphs`: the case graph, the agent graph and the tool manifest in exports/
(SPEC-09 commit 5, SPEC-14 commit 7).

python -m lanyard_workflow.export          # write the files
python -m lanyard_workflow.export --check  # fail when the files do not match the code

Every file is rendered from the code itself (LangGraph's own graph, the registry's own
declarations), so the exports always match what runs. Nothing here needs a database or a model
key: the agent is built over scripted fake models that are never called.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from lanyard_workflow.graph import CaseNodes, build_case_graph

EXPORTS = Path(__file__).resolve().parents[4] / "exports"


def _agent_graph() -> Any:
    from lanyard_agent_tools import REGISTRY
    from py_common.llm import ModelLayer, ProviderKeys, load_models_config
    from py_common.llm.fake import ScriptedFakeChatModel
    from pydantic import SecretStr

    from lanyard_workflow.agent.harness import AgentHarness

    config = load_models_config()
    agent = config.role("agent")
    layer = ModelLayer(
        config,
        keys=ProviderKeys(
            openai_api_key=SecretStr("export"), anthropic_api_key=SecretStr("export")
        ),
        overrides={
            agent.primary.model: ScriptedFakeChatModel(model_name="primary"),
            agent.fallback.model: ScriptedFakeChatModel(model_name="fallback"),
        },
    )
    return AgentHarness(layer, registry=REGISTRY).build_for_export().get_graph()


def render() -> dict[str, str]:
    """The exported files, by name."""
    from lanyard_agent_tools import REGISTRY

    case_graph = build_case_graph(CaseNodes(db=None)).get_graph()  # type: ignore[arg-type]
    agent_graph = _agent_graph()

    def as_json(shape: Any) -> str:
        return json.dumps(shape, indent=2, sort_keys=True, default=str) + "\n"

    return {
        "case-graph.mmd": case_graph.draw_mermaid(),
        "case-graph.json": as_json(case_graph.to_json()),
        "agent-graph.mmd": agent_graph.draw_mermaid(),
        "agent-graph.json": as_json(agent_graph.to_json()),
        "tool-manifest.json": REGISTRY.manifest_json(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m lanyard_workflow.export")
    parser.add_argument("--check", action="store_true", help="fail if exports/ is out of date")
    parser.add_argument("--out", type=Path, default=EXPORTS)
    args = parser.parse_args(argv)
    stale = []
    for name, content in render().items():
        path = args.out / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                stale.append(name)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        print(f"wrote {path}")
    if stale:
        print(f"out of date: {', '.join(stale)}; run make export-graphs", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
