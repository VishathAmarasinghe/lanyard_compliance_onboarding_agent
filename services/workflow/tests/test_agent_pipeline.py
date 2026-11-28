"""The agent in the Checking step, then the gate and its actions, against a real Postgres
(SPEC-14 commit 6, R14-5, R14-6; SPEC-15 R15-1 to R15-3)."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from agent_harness_kit import kit
from gate_kit import emergency_with_phone
from langgraph.checkpoint.memory import InMemorySaver
from lanyard_contracts.common import ActionType
from lanyard_contracts.events import parse_envelope
from lanyard_workflow.actions.adapters.base import AdapterResult
from lanyard_workflow.actions.runner import ActionRunner
from lanyard_workflow.checking import CaseParked
from lanyard_workflow.graph import CaseNodes, build_case_graph
from lanyard_workflow.intake import document_id, handle_files_ready
from lanyard_workflow.runner import CaseRunner
from pipeline_kit import agent_checker, configure_clients
from py_common.llm.fake import ScriptedFakeChatModel, provider_error, tool_call
from py_common.messaging.consumer import MessageContext
from py_common.telemetry import continue_trace, workflow_span
from py_common.telemetry import genai as g
from py_common.telemetry.testing import capture_spans
from workflow_testkit import TENANT, TestFile, Upload, add_upload, rows, scalar

if TYPE_CHECKING:
    from conftest import Env  # type only: several test folders have a conftest

pytestmark = pytest.mark.integration


async def settle(env: Env, upload: Upload) -> str:
    async with env.db.transaction(TENANT) as conn:
        await handle_files_ready(MessageContext(upload.envelope(), conn, 0, "case.files_ready"))
    return str(scalar(env.admin, "SELECT case_id FROM uploads WHERE id = :u", u=upload.upload_id))


def kasun_reader(file_id: uuid.UUID) -> kit.FakeReader:
    return kit.FakeReader(
        files={
            file_id: [
                kit.extraction("kasun-nic"),
                kit.extraction("kasun-contract"),
                kit.extraction("kasun-bank-letter"),
            ]
        },
        email=[emergency_with_phone()],
    )


def kasun_script(case_id: str, file_id: uuid.UUID, email_id: uuid.UUID) -> list[Any]:
    names_check = f"check:names_consistent:{case_id}/names"
    return [
        tool_call("list_attachments", {}, input_tokens=800, output_tokens=20),
        tool_call("get_client_rules", {}, input_tokens=900),
        tool_call("read_document", {"document_id": str(document_id(file_id))}, input_tokens=1000),
        tool_call("read_document", {"document_id": f"email:{email_id}"}, input_tokens=1100),
        tool_call("validate_nic", {"document_id": str(kit.KASUN_NIC)}, input_tokens=1200),
        tool_call("compare_names", {}, input_tokens=1300),
        tool_call("search_policy", {"query": "nic formats and photo identity"}, input_tokens=1400),
        tool_call(
            "propose_route",
            {
                "route": "ready",
                "items": kit.kasun_ready_items(),
                "reasons": [
                    {
                        "code": "ALL_ITEMS_SATISFIED",
                        "text": "The NIC is accepted and its number matches the birth date.",
                        "citations": ["chunk:lk-1-1", kit.NIC_CHECK],
                    },
                    {
                        "code": "NAMES_MATCH",
                        "text": "The name matches across the documents.",
                        "citations": [names_check],
                    },
                ],
            },
            input_tokens=2000,
            output_tokens=300,
        ),
    ]


async def test_kasun_for_lumio_runs_the_agent_and_reaches_ready_with_its_actions(env: Env) -> None:
    configure_clients(env.admin)
    upload = add_upload(env.admin, [TestFile("kasun-perera-documents.pdf", pages=3)])
    case_id = await settle(env, upload)
    file_id = upload.verdicts[0].file_id
    assert upload.email_id is not None
    checker, fake = agent_checker(
        env.db, kasun_script(case_id, file_id, upload.email_id), reader=kasun_reader(file_id)
    )
    graph = build_case_graph(
        CaseNodes(env.db, checker=checker, clock=lambda: kit.NOW), InMemorySaver()
    )
    await CaseRunner(env.db, graph).run(TENANT, case_id)

    conditions = scalar(env.admin, "SELECT conditions FROM decisions WHERE case_id = :c", c=case_id)
    summary = scalar(
        env.admin,
        "SELECT payload -> 'pass_summary' FROM case_events "
        "WHERE case_id = :c AND type = 'checking_finished'",
        c=case_id,
    )
    assert scalar(env.admin, "SELECT state FROM cases WHERE id = :c", c=case_id) == "ready", (
        conditions,
        summary["outcome"],
        summary.get("error"),
    )
    # R14-5: one agent_runs row, with cost and every version filled.
    run = rows(env.admin, "SELECT * FROM agent_runs WHERE case_id = :c", c=case_id)
    assert len(run) == 1
    assert run[0].model_calls == 8 and run[0].tool_calls == 8 and run[0].cost_usd > 0
    assert run[0].outcome == "proposed" and not run[0].degraded
    versions = run[0].versions
    for key in (
        "model_snapshots",
        "prompt_versions",
        "index_versions",
        "policy_versions",
        "tool_versions",
    ):
        assert versions[key], key
    assert versions["rule_set_version"] == kit.rule_set("agency-standard").version
    assert versions["settings_version"] == scalar(
        env.admin, "SELECT settings_version FROM clients WHERE id = 'lumio'"
    )
    # The reader's three documents replaced the file's placeholder; each has its extraction.
    docs = rows(env.admin, "SELECT id, document_type FROM documents WHERE case_id = :c", c=case_id)
    assert sorted(d.document_type for d in docs) == ["bank_details", "nic", "offer_contract"]
    assert scalar(env.admin, "SELECT count(*) FROM extractions WHERE case_id = :c", c=case_id) == 3
    decision = rows(env.admin, "SELECT * FROM decisions WHERE case_id = :c", c=case_id)[0]
    assert (decision.proposed_route, decision.final_route) == ("ready", "ready")
    assert decision.versions["gate_version"] == "1.0.0"
    assert decision.run_id == run[0].id
    # R15-2 and R15-3: Lumio's sheet row and Slack, the record, and the welcome email draft.
    queued = rows(
        env.admin,
        "SELECT envelope -> 'payload' -> 'action' ->> 'type' AS kind FROM outbox "
        "WHERE case_id = :c AND event_type = 'action.requested' ORDER BY 1",
        c=case_id,
    )
    assert [q.kind for q in queued] == ["append_sheet_row", "notify_slack", "save_record"]
    approvals = rows(
        env.admin, "SELECT email_purpose, status FROM approvals WHERE case_id = :c", c=case_id
    )
    assert [(a.email_purpose, a.status) for a in approvals] == [("welcome", "pending")]
    pending = rows(env.admin, "SELECT status FROM action_runs WHERE case_id = :c", c=case_id)
    assert {p.status for p in pending} == {"pending"} and len(pending) == 3
    # Re-running the case does nothing: one run, one decision, the same actions.
    await CaseRunner(env.db, graph).run(TENANT, case_id)
    assert scalar(env.admin, "SELECT count(*) FROM agent_runs WHERE case_id = :c", c=case_id) == 1
    assert fake.remaining == 0


async def test_a_model_outage_keeps_the_case_in_checking_and_parks_it(env: Env) -> None:
    configure_clients(env.admin)
    upload = add_upload(env.admin, [TestFile("kasun.pdf")])
    case_id = await settle(env, upload)
    fallback = ScriptedFakeChatModel(script=[provider_error(529, "anthropic")])
    checker, _ = agent_checker(env.db, [provider_error(503)], fallback=fallback)
    graph = build_case_graph(CaseNodes(env.db, checker=checker), InMemorySaver())
    with pytest.raises(CaseParked):
        await CaseRunner(env.db, graph).run(TENANT, case_id)
    assert scalar(env.admin, "SELECT state FROM cases WHERE id = :c", c=case_id) == "checking"
    events = [
        r.type
        for r in rows(
            env.admin, "SELECT type FROM case_events WHERE case_id = :c ORDER BY seq", c=case_id
        )
    ]
    assert "model_unavailable" in events
    assert (
        scalar(env.admin, "SELECT outcome FROM agent_runs WHERE case_id = :c", c=case_id)
        == "model_unavailable"
    )
    assert scalar(env.admin, "SELECT count(*) FROM decisions WHERE case_id = :c", c=case_id) == 0


async def test_a_budget_ends_in_needs_review_citing_the_run(env: Env) -> None:
    configure_clients(env.admin)
    case_id = await settle(env, add_upload(env.admin, [TestFile("kasun.pdf")]))
    script = [tool_call("list_attachments", {}, call_id=f"c{i}") for i in range(5)]
    checker, _ = agent_checker(env.db, script, max_model_calls=3)
    graph = build_case_graph(CaseNodes(env.db, checker=checker), InMemorySaver())
    await CaseRunner(env.db, graph).run(TENANT, case_id)
    assert scalar(env.admin, "SELECT state FROM cases WHERE id = :c", c=case_id) == "needs_review"
    reasons = scalar(env.admin, "SELECT reasons FROM decisions WHERE case_id = :c", c=case_id)
    assert "BUDGET" in [r["code"] for r in reasons]
    assert (
        scalar(env.admin, "SELECT budget_hit FROM agent_runs WHERE case_id = :c", c=case_id)
        == "model_calls"
    )


async def test_priya_act2_ends_in_needs_review_urgent_with_one_drafted_request(env: Env) -> None:
    from datetime import timedelta

    from agent_harness_kit import draft_id

    configure_clients(env.admin)
    with env.admin.begin() as conn:
        from sqlalchemy import text

        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(
            text("UPDATE placements SET start_date = :d WHERE id = :p"),
            {"d": kit.NOW.date() + timedelta(days=3), "p": env.seed.priya_northbank},
        )
    upload = add_upload(
        env.admin,
        [TestFile("priya-brp.jpg"), TestFile("priya-passport.jpg")],
        sender="priya.nair@example.test",
    )
    case_id = await settle(env, upload)
    brp_file, passport_file = (v.file_id for v in upload.verdicts)
    brp = kit.extraction("priya-brp")
    reader = kit.FakeReader(
        files={brp_file: [brp], passport_file: [kit.extraction("priya-passport")]}
    )
    case_version = int(scalar(env.admin, "SELECT version FROM cases WHERE id = :c", c=case_id)) + 1
    requirements = kit.requirements("country-gb", "agency-standard", "northbank")
    items = [
        {"requirement_id": r.requirement_id, "status": "missing", "document_ids": []}
        for r in requirements
    ]
    items[0] = {
        "requirement_id": "gb.right_to_work",
        "status": "not_accepted",
        "document_ids": [str(brp.document_id)],
    }
    draft = draft_id(case_id, case_version)
    script = [
        tool_call("list_attachments", {}),
        tool_call("read_document", {"document_id": str(document_id(brp_file))}),
        tool_call("read_document", {"document_id": str(document_id(passport_file))}),
        tool_call("search_policy", {"query": "Is a BRP accepted as right-to-work evidence?"}),
        tool_call(
            "draft_email",
            {
                "purpose": "candidate_request",
                "items": [
                    {
                        "problem": "A BRP is no longer accepted; please send a share code.",
                        "requirement_id": "gb.right_to_work",
                    }
                ],
            },
        ),
        tool_call(
            "propose_route",
            {
                "route": "waiting_on_candidate",
                "items": items,
                "reasons": [
                    {
                        "code": "DOC_NOT_ACCEPTED",
                        "text": 'BRPs "are no longer accepted as proof of the right to work".',
                        "citations": ["chunk:uk-2-2"],
                    }
                ],
                "actions": [
                    {"type": "send_email", "email_purpose": "candidate_request", "draft_id": draft}
                ],
            },
        ),
    ]
    checker, _ = agent_checker(env.db, script, reader=reader)
    graph = build_case_graph(
        CaseNodes(env.db, checker=checker, clock=lambda: kit.NOW), InMemorySaver()
    )
    await CaseRunner(env.db, graph).run(TENANT, case_id)

    case = rows(env.admin, "SELECT state, priority FROM cases WHERE id = :c", c=case_id)[0]
    assert (case.state, case.priority) == ("needs_review", "urgent")
    conditions = scalar(env.admin, "SELECT conditions FROM decisions WHERE case_id = :c", c=case_id)
    assert {"RTW_CHECK_NOT_RECORDED", "DOCUMENT_NOT_ACCEPTED"} <= {c["code"] for c in conditions}
    approvals = rows(
        env.admin,
        "SELECT email_purpose, recipient, status, templated, payload FROM approvals "
        "WHERE case_id = :c",
        c=case_id,
    )
    assert [(a.email_purpose, a.recipient, a.status, a.templated) for a in approvals] == [
        ("candidate_request", "candidate", "pending", False)  # the agent's own draft
    ]
    assert approvals[0].payload["draft_id"] == draft
    assert "share code" in approvals[0].payload["action"]["body_text"]
    assert approvals[0].payload["action"]["to"] == ["priya.nair@example.test"]


class _Recorded:
    """A stand-in for any outbound system: answers with an external ID."""

    def __init__(self, action_type: ActionType) -> None:
        self.action_type = action_type

    async def perform(self, ctx: Any, action: Any, case: Any) -> AdapterResult:
        return AdapterResult(external_id=f"ext-{self.action_type.value}")

    async def reconcile(self, ctx: Any, action: Any, case: Any) -> AdapterResult | None:
        return None


async def test_kasuns_lumio_case_is_one_trace_with_every_span_type(env: Env) -> None:
    """SPEC-21 R21-1: from the intake to the last action, Kasun's Lumio case is one trace with
    `invoke_workflow`, `invoke_agent`, `chat`, `execute_tool`, `retrieval`, `policy_gate` and
    `action` spans (the `scan` span, in the scan worker, is covered in its own tests), and the
    trace ID is stored on the run and the case (R21-2; the case view's link is tested in the
    database package)."""
    spans = capture_spans()
    configure_clients(env.admin)
    upload = add_upload(env.admin, [TestFile("kasun-perera-documents.pdf", pages=3)])
    with workflow_span("webhook"):  # the API's span, where the trace starts
        case_id = await settle(env, upload)
    file_id = upload.verdicts[0].file_id
    assert upload.email_id is not None
    checker, _ = agent_checker(
        env.db, kasun_script(case_id, file_id, upload.email_id), reader=kasun_reader(file_id)
    )
    graph = build_case_graph(
        CaseNodes(env.db, checker=checker, clock=lambda: kit.NOW), InMemorySaver()
    )
    case_trace = scalar(env.admin, "SELECT trace_id FROM cases WHERE id = :c", c=case_id)
    assert case_trace is not None and len(case_trace) == 32
    # The workflow worker picks the case up from a message carrying the intake's traceparent.
    with continue_trace(f"00-{case_trace}-{'1' * 16}-01"):
        await CaseRunner(env.db, graph).run(TENANT, case_id)
    assert scalar(env.admin, "SELECT state FROM cases WHERE id = :c", c=case_id) == "ready"

    runner = ActionRunner(env.db, {t: _Recorded(t) for t in ActionType})
    queued = rows(
        env.admin,
        "SELECT envelope FROM outbox WHERE case_id = :c AND event_type = 'action.requested'",
        c=case_id,
    )
    assert queued
    for row in queued:
        envelope = parse_envelope(json.dumps(row.envelope))
        assert envelope.traceparent is not None  # stamped by the gate, inside the trace
        with continue_trace(envelope.traceparent):
            async with env.db.transaction(TENANT) as conn:
                await runner.handle(MessageContext(envelope, conn, 0, "action.requested"))

    in_trace = [s for s in spans.get_finished_spans() if f"{s.context.trace_id:032x}" == case_trace]
    names = {s.name for s in in_trace}
    expected = set(g.SPAN_TYPES) - {g.SPAN_SCAN}
    assert expected <= names, expected - names
    agent = next(s for s in in_trace if s.name == g.SPAN_AGENT)
    attributes = agent.attributes or {}
    assert attributes["lanyard.agent.proposed_route"] == "ready"
    assert attributes["lanyard.agent.degraded"] is False
    assert attributes["lanyard.agent.model_calls"] == 8
    gate = next(s for s in in_trace if s.name == g.SPAN_GATE)
    assert (gate.attributes or {})["lanyard.gate.final_route"] == "ready"
    retrieval = next(s for s in in_trace if s.name == g.SPAN_RETRIEVAL)
    assert (retrieval.attributes or {})["lanyard.retrieval.no_rule_found"] is False
    tools = {
        (s.attributes or {}).get(g.GEN_AI_TOOL_NAME) for s in in_trace if s.name == g.SPAN_TOOL
    }
    assert {"read_document", "search_policy", "propose_route"} <= tools
    actions = [s for s in in_trace if s.name == g.SPAN_ACTION]
    assert {(s.attributes or {})["lanyard.action.external_id"] for s in actions} >= {
        "ext-append_sheet_row"
    }
    # R21-2: the run row carries the trace and its observation; the case page links to it.
    run = rows(
        env.admin, "SELECT trace_id, observation_id FROM agent_runs WHERE case_id = :c", c=case_id
    )
    assert run[0].trace_id == case_trace
    assert run[0].observation_id == f"{agent.context.span_id:016x}"


async def test_an_admin_switch_reaches_the_agent_on_the_next_pass(env: Env) -> None:
    """SPEC-20's per-client tool switch: off in `tool_enablement` means the agent is built
    without the tool, always-on tools included (SPEC-23 found it was never read)."""
    from sqlalchemy import text

    configure_clients(env.admin)
    with env.admin.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": TENANT})
        conn.execute(
            text(
                "INSERT INTO tools (name, version, description, risk, approval, timeout_s) "
                "VALUES ('search_policy', '1.0.0', 'x', 'read', 'automatic', 30) "
                "ON CONFLICT (name) DO NOTHING"
            )
        )
        conn.execute(
            text(
                "INSERT INTO tool_enablement (tenant_id, client_id, tool_name, enabled) "
                "VALUES (:t, 'lumio', 'search_policy', false)"
            ),
            {"t": TENANT},
        )
    case_id = await settle(env, add_upload(env.admin, [TestFile("kasun.pdf")]))
    script = [tool_call("list_attachments", {}, call_id=f"c{i}") for i in range(3)]
    checker, _ = agent_checker(env.db, script, max_model_calls=2)
    seen: dict[str, Any] = {}
    real_run = checker._harness.run

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return await real_run(*args, **kwargs)

    checker._harness.run = spy  # type: ignore[method-assign]
    graph = build_case_graph(CaseNodes(env.db, checker=checker), InMemorySaver())
    await CaseRunner(env.db, graph).run(TENANT, case_id)
    assert seen["tool_overrides"] == {"search_policy": False}
    specs = checker._harness.registry.enabled("lumio", (), seen["tool_overrides"])
    assert "search_policy" not in {s.name for s in specs}
