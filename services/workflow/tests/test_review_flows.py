"""SPEC-16 acceptance against a real Postgres: review, approvals, corrections, right-to-work
checks, triage, withdraw and reopen, and exactly-once resumes (R16-1 to R16-6, R20-5)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

import pytest
from lanyard_contracts.documents import Extraction
from pipeline_kit import configure_clients
from py_common.messaging.errors import StaleMessage
from review_kit import (
    approve_all,
    decide,
    deliver,
    events,
    execute,
    make_runner,
    packet,
    pending_approvals,
    review_envelope,
    set_settings,
    settle,
    state_of,
    version_of,
)
from workflow_testkit import TENANT, TestFile, add_placement, add_upload, rows, scalar

if TYPE_CHECKING:
    from conftest import Env

pytestmark = pytest.mark.integration

PRIYA = "priya.nair@example.test"


async def kasun_in_review(env: Env) -> tuple[str, object]:
    configure_clients(env.admin)
    runner = make_runner(env)
    case_id = await settle(env, add_upload(env.admin, [TestFile("nic.pdf")]))
    await runner.run(TENANT, case_id)
    assert state_of(env, case_id) == "needs_review"
    return case_id, runner


async def priya_in_review(env: Env) -> tuple[str, object]:
    configure_clients(env.admin)
    runner = make_runner(env)
    case_id = await settle(env, add_upload(env.admin, [TestFile("brp.pdf")], sender=PRIYA))
    await runner.run(TENANT, case_id)
    assert state_of(env, case_id) == "needs_review"
    return case_id, runner


def latest_request(env: Env, case_id: str) -> Any:
    """The newest drafted candidate request (the gate may have drafted one earlier)."""
    found = [a for a in pending_approvals(env, case_id) if a.email_purpose == "candidate_request"]
    return found[-1]


def rtw_check(env: Env) -> dict[str, object]:
    return {
        "kind": "record_rtw_check",
        "check": {
            "method": "online_share_code",
            "checked_at": datetime.now(UTC).isoformat(),
            "result": "permitted",
            "reference": "W7K-3QX-9PL",
            "checked_by": str(env.seed.tom),
        },
    }


# ------------------------------------------------------------------------ the review packet


async def test_a_case_in_review_waits_with_its_packet(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    snapshot = await runner._graph.aget_state({"configurable": {"thread_id": case_id}})  # type: ignore[attr-defined]
    assert snapshot.next == ("review",)
    sent = snapshot.interrupts[0].value
    assert sent["waiting_in"] == "needs_review"
    assert [r["code"] for r in sent["packet"]["reasons"]] == [
        r["code"] for r in packet(env, case_id)
    ]
    assert {"degraded", "security", "not_verified", "items"} <= set(sent["packet"])


# ------------------------------------------------------------------------------- approve


async def test_approving_every_reason_sends_lumio_to_ready(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    await decide(env, runner, case_id, approve_all(packet(env, case_id)))
    assert state_of(env, case_id) == "ready"
    decision = rows(
        env.admin,
        "SELECT final_route, proposed, versions FROM decisions WHERE case_id = :c "
        "ORDER BY created_at DESC LIMIT 1",
        c=case_id,
    )[0]
    assert decision.final_route == "ready" and decision.proposed is None
    assert decision.versions["decided_by"] == str(env.seed.dilini)
    kinds = {
        r.event_type
        for r in rows(env.admin, "SELECT event_type FROM outbox WHERE case_id = :c", c=case_id)
    }
    assert "action.requested" in kinds  # the hand-off (sheet row, Slack) runs on its own
    welcome = [a for a in pending_approvals(env, case_id) if a.email_purpose == "welcome"]
    assert len(welcome) == 1 and welcome[0].status == "pending"
    review = rows(
        env.admin, "SELECT decision_kind, reviewer_id FROM reviews WHERE case_id = :c", c=case_id
    )
    assert [(r.decision_kind, r.reviewer_id) for r in review] == [
        ("decide_reasons", env.seed.dilini)
    ]
    assert scalar(
        env.admin, "SELECT count(*) FROM dataset_candidates WHERE case_id = :c", c=case_id
    )


async def test_northbank_needs_the_rtw_check_then_goes_to_client_signoff(env: Env) -> None:
    case_id, runner = await priya_in_review(env)
    # Approving everything is not enough for a UK case without a recorded check.
    await decide(env, runner, case_id, approve_all(packet(env, case_id)))
    assert state_of(env, case_id) == "needs_review"
    assert [r["code"] for r in packet(env, case_id)] == ["RTW_CHECK_NOT_RECORDED"]

    # R16-1: the coordinator records a passing check; a fresh gate pass runs.
    await decide(env, runner, case_id, rtw_check(env), reviewer=env.seed.tom)
    assert scalar(env.admin, "SELECT result FROM rtw_checks WHERE case_id = :c", c=case_id) == (
        "permitted"
    )
    assert "rtw_check_recorded" in events(env, case_id)
    # The stub's pass still asks for a person, so approve once more: now to sign-off.
    if state_of(env, case_id) == "needs_review":
        await decide(env, runner, case_id, approve_all(packet(env, case_id)), reviewer=env.seed.tom)
    assert state_of(env, case_id) == "client_signoff"
    token = rows(
        env.admin,
        "SELECT id, token_hash, used_at FROM signoff_tokens WHERE case_id = :c",
        c=case_id,
    )
    assert len(token) == 1 and len(token[0].token_hash) == 64 and token[0].used_at is None
    request = [a for a in pending_approvals(env, case_id) if a.email_purpose == "signoff_request"]
    assert len(request) == 1  # Northbank: the request to HR waits for approval
    assert "{signoff_link}" in request[0].payload["action"]["body_text"]
    assert SECRET_NOT_IN(request[0].payload)


def SECRET_NOT_IN(payload: dict[str, object]) -> bool:  # noqa: N802 - reads as an assertion
    from review_kit import SECRET

    return SECRET not in json.dumps(payload)


# --------------------------------------------------------------------------- ask for more


async def test_ask_for_more_waits_with_a_drafted_request(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    await decide(
        env,
        runner,
        case_id,
        {
            "kind": "ask_for_more",
            "requirement_ids": ["lk.identity"],
            "note": "A clearer photo of both sides, please.",
        },
    )
    assert state_of(env, case_id) == "waiting_on_candidate"
    drafts = [
        a
        for a in pending_approvals(env, case_id)
        if a.email_purpose == "candidate_request"
        and "A clearer photo of both sides" in a.payload["action"]["body_text"]
    ]
    assert len(drafts) == 1 and drafts[0].status == "pending"
    assert (
        scalar(
            env.admin,
            "SELECT count(*) FROM scheduled_jobs WHERE case_id = :c AND kind = 'reminder' "
            "AND status = 'pending'",
            c=case_id,
        )
        == 1
    )


# ---------------------------------------------------------------------------- approvals


async def test_an_edited_email_is_sent_once_with_the_edits(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    await decide(env, runner, case_id, {"kind": "ask_for_more", "requirement_ids": ["lk.identity"]})
    approval = latest_request(env, case_id)
    decision = {
        "kind": "decide_approval",
        "approval_id": str(approval.id),
        "decision": {
            "decision": "edit",
            "edited_email": {"subject": "Your NIC, please", "body_text": "Hi Kasun, edited text."},
        },
    }
    envelope = review_envelope(env, case_id, decision)
    await deliver(env, runner, envelope)
    await deliver(env, runner, envelope)  # a replay, and a second click, send nothing more
    await decide(env, runner, case_id, decision)
    sent = rows(
        env.admin,
        "SELECT envelope FROM outbox WHERE case_id = :c AND event_type = 'action.requested' "
        "AND idempotency_key = (SELECT idempotency_key FROM approvals WHERE id = :a)",
        c=case_id,
        a=approval.id,
    )
    assert len(sent) == 1
    action = sent[0].envelope["payload"]["action"]
    assert (action["subject"], action["body_text"]) == (
        "Your NIC, please",
        "Hi Kasun, edited text.",
    )
    assert sent[0].envelope["payload"]["approval_id"] == str(approval.id)
    after = rows(
        env.admin, "SELECT status, approver_id, payload FROM approvals WHERE id = :a", a=approval.id
    )[0]
    assert after.status == "edited" and after.approver_id == env.seed.dilini
    assert after.payload["edited"]["subject"] == "Your NIC, please"
    assert (
        scalar(
            env.admin,
            "SELECT count(*) FROM audit_log WHERE target = :t",
            t=f"approval:{approval.id}",
        )
        == 1
    )


async def test_a_rejected_approval_sends_nothing(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    await decide(env, runner, case_id, {"kind": "ask_for_more", "requirement_ids": ["lk.identity"]})
    approval = latest_request(env, case_id)
    await decide(
        env,
        runner,
        case_id,
        {
            "kind": "decide_approval",
            "approval_id": str(approval.id),
            "decision": {"decision": "reject", "reject_reason_code": "WRONG_ITEMS"},
        },
    )
    assert (
        scalar(env.admin, "SELECT status FROM approvals WHERE id = :a", a=approval.id) == "rejected"
    )
    assert not rows(
        env.admin,
        "SELECT 1 FROM outbox WHERE idempotency_key = (SELECT idempotency_key FROM approvals "
        "WHERE id = :a)",
        a=approval.id,
    )


# -------------------------------------------------------------------------- exactly once


async def test_a_replayed_decision_changes_nothing(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    envelope = review_envelope(env, case_id, approve_all(packet(env, case_id)))
    await deliver(env, runner, envelope)
    before = (
        version_of(env, case_id),
        scalar(env.admin, "SELECT count(*) FROM decisions WHERE case_id = :c", c=case_id),
        scalar(env.admin, "SELECT count(*) FROM outbox WHERE case_id = :c", c=case_id),
        scalar(env.admin, "SELECT count(*) FROM approvals WHERE case_id = :c", c=case_id),
        len(events(env, case_id)),
    )
    await deliver(env, runner, envelope)
    after = (
        version_of(env, case_id),
        scalar(env.admin, "SELECT count(*) FROM decisions WHERE case_id = :c", c=case_id),
        scalar(env.admin, "SELECT count(*) FROM outbox WHERE case_id = :c", c=case_id),
        scalar(env.admin, "SELECT count(*) FROM approvals WHERE case_id = :c", c=case_id),
        len(events(env, case_id)),
    )
    assert after == before


async def test_a_decision_on_an_old_version_is_discarded(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    stale = review_envelope(env, case_id, approve_all(packet(env, case_id)), version=0)
    with pytest.raises(StaleMessage):
        await deliver(env, runner, stale)
    assert state_of(env, case_id) == "needs_review"
    assert "decision_discarded" in events(env, case_id)


# --------------------------------------------------------------------- corrections (R16-2)


def _nic_with_misread_birth_date(case_id: str, document_id: uuid.UUID, file_id: uuid.UUID) -> str:
    from agent_harness_kit import kit

    data = json.loads(kit.extraction("kasun-nic").model_dump_json())
    data["document_id"], data["file_id"] = str(document_id), str(file_id)
    for name in ("full_name", "nic_number", "date_of_birth", "sex", "address"):
        field = data["data"].get(name)
        if isinstance(field, dict) and field.get("evidence"):
            field["evidence"]["file_id"] = str(file_id)
    dob = data["data"]["date_of_birth"]
    dob["value"] = "1997-01-21"
    dob["checks"] = [
        {
            "check_id": f"check:date_of_birth_consistent:{case_id}/date_of_birth",
            "check": "date_of_birth_consistent",
            "outcome": "fail",
            "detail": "The date of birth differs between the NIC and the number it encodes.",
        }
    ]
    return Extraction.model_validate(data).model_dump_json()


async def test_correcting_a_misread_date_of_birth_clears_the_conflict(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    document = rows(env.admin, "SELECT id, file_id FROM documents WHERE case_id = :c", c=case_id)[0]
    execute(
        env,
        "UPDATE documents SET document_type = 'nic' WHERE id = :d",
        d=document.id,
    )
    execute(
        env,
        "INSERT INTO extractions (tenant_id, document_id, case_id, schema_version, data) "
        "VALUES (:t, :d, :c, 1, CAST(:data AS jsonb))",
        t=TENANT,
        d=document.id,
        c=case_id,
        data=_nic_with_misread_birth_date(case_id, document.id, document.file_id),
    )
    # A new gate pass sees the failed check (a person decides it).
    await decide(env, runner, case_id, rtw_check_free_correction(document.id, "1997-01-21"))
    assert any(r["code"] == "CHECK_FAILED" for r in packet(env, case_id)), packet(env, case_id)

    await decide(env, runner, case_id, rtw_check_free_correction(document.id, "1997-01-12"))
    assert not any(r["code"] == "CHECK_FAILED" for r in packet(env, case_id))
    corrected = rows(
        env.admin,
        "SELECT field_path, old_value, new_value, corrected_by, reason FROM field_corrections "
        "WHERE case_id = :c ORDER BY created_at",
        c=case_id,
    )[-1]
    assert (corrected.field_path, corrected.new_value, corrected.corrected_by) == (
        "date_of_birth",
        "1997-01-12",
        env.seed.dilini,
    )
    assert corrected.old_value == "1997-01-21"
    current = scalar(
        env.admin,
        "SELECT data FROM extractions WHERE document_id = :d AND superseded_at IS NULL",
        d=document.id,
    )
    assert current["data"]["date_of_birth"]["value"] == "1997-01-12"
    assert (
        scalar(env.admin, "SELECT count(*) FROM extractions WHERE document_id = :d", d=document.id)
        == 3
    )  # the original and both corrections are kept


def rtw_check_free_correction(document_id: uuid.UUID, value: str) -> dict[str, object]:
    return {
        "kind": "correct_field",
        "correction": {
            "document_id": str(document_id),
            "field_path": "date_of_birth",
            "new_value": value,
            "reason": "Read from the card: the day is 12, not 21.",
        },
    }


# --------------------------------------------------------------------------- triage (R16-3)


async def test_a_triage_case_assigned_to_lumio_continues_as_his_lumio_case(env: Env) -> None:
    configure_clients(env.admin)
    runner = make_runner(env)
    add_placement(env.admin, env.seed.kasun, "northbank", "PL-KASUN-NB")
    case_id = await settle(env, add_upload(env.admin, [TestFile("degree.pdf")]))
    assert scalar(env.admin, "SELECT triage FROM cases WHERE id = :c", c=case_id) is True
    await runner.run(TENANT, case_id)
    assert state_of(env, case_id) == "needs_review"
    options = scalar(
        env.admin,
        "SELECT count(*) FROM api_case_triage_options WHERE case_id = :c",
        c=case_id,
    )
    assert options == 0  # the view needs a signed-in user; the options are on the event
    await decide(
        env,
        runner,
        case_id,
        {"kind": "assign_placement", "placement_id": str(env.seed.kasun_lumio)},
    )
    case = rows(
        env.admin,
        "SELECT triage, client_id, placement_id, state FROM cases WHERE id = :c",
        c=case_id,
    )[0]
    assert (case.triage, case.client_id, case.placement_id) == (
        False,
        "lumio",
        env.seed.kasun_lumio,
    )
    assert "triage_resolved" in events(env, case_id)
    assert events(env, case_id).count("checking_started") == 2  # checked again as Lumio's case
    assert case.state == "needs_review"


# ------------------------------------------------------------------ withdraw, reject, reopen


async def test_withdraw_closes_and_an_admin_reopens(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    await decide(env, runner, case_id, {"kind": "withdraw", "note": "Took another offer."})
    assert state_of(env, case_id) == "closed"
    assert scalar(env.admin, "SELECT closed_reason FROM cases WHERE id = :c", c=case_id).startswith(
        "withdrawn"
    )
    assert (
        scalar(env.admin, "SELECT status FROM placements WHERE id = :p", p=env.seed.kasun_lumio)
        == "withdrawn"
    )
    # New files never wake a closed case...
    await runner.run(TENANT, case_id)
    assert state_of(env, case_id) == "closed"
    # ...but an admin can reopen it: a new Checking pass (R20-5).
    await decide(env, runner, case_id, {"kind": "reopen", "reason": "Offer accepted after all."})
    assert "case_reopened" in events(env, case_id)
    assert events(env, case_id).count("checking_started") == 2
    assert state_of(env, case_id) == "needs_review"


async def test_reject_closes_with_the_reason_code(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    await decide(env, runner, case_id, {"kind": "reject", "reason_code": "FAILED_CHECKS"})
    assert state_of(env, case_id) == "closed"
    assert "FAILED_CHECKS" in scalar(
        env.admin, "SELECT closed_reason FROM cases WHERE id = :c", c=case_id
    )


async def test_rejecting_a_reason_asks_the_candidate_again(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    reasons = packet(env, case_id)
    decisions = [{"reason_code": r["code"], "decision": "approve"} for r in reasons]
    decisions[0] = {
        "reason_code": reasons[0]["code"],
        "decision": "reject",
        "reject_reason_code": "DOC_UNREADABLE",
    }
    await decide(env, runner, case_id, {"kind": "decide_reasons", "decisions": decisions})
    assert state_of(env, case_id) == "waiting_on_candidate"
    assert any(a.email_purpose == "candidate_request" for a in pending_approvals(env, case_id))


async def test_a_review_that_skips_a_reason_is_refused(env: Env) -> None:
    case_id, runner = await kasun_in_review(env)
    reasons = packet(env, case_id)
    if len(reasons) < 2:
        reasons = [*reasons, {"code": "EXTRA"}]
    partial = {
        "kind": "decide_reasons",
        "decisions": [{"reason_code": reasons[0]["code"], "decision": "approve"}],
    }
    await decide(env, runner, case_id, partial)
    assert state_of(env, case_id) == "needs_review"
    assert "review_refused" in events(env, case_id)


# ------------------------------------------------------------------------ audit sample


async def test_with_the_sample_rate_at_100_every_automatic_ready_is_audited(env: Env) -> None:
    from langgraph.checkpoint.memory import InMemorySaver
    from lanyard_workflow.graph import CaseNodes, build_case_graph
    from lanyard_workflow.runner import CaseRunner
    from pipeline_kit import agent_checker
    from test_agent_pipeline import kasun_reader, kasun_script

    configure_clients(env.admin)
    set_settings(env, "lumio", audit_sample_rate=1.0)
    upload = add_upload(
        env.admin,
        [TestFile("kasun-documents.pdf", pages=3)],
        subject="Documents for my Lumio start",
    )
    case_id = await settle(env, upload)
    file_id = upload.verdicts[0].file_id
    checker, _ = agent_checker(
        env.db, kasun_script(case_id, file_id, upload.email_id), reader=kasun_reader(file_id)
    )
    nodes = CaseNodes(env.db, checker=checker, clock=lambda: datetime(2026, 11, 27, 9, tzinfo=UTC))
    await CaseRunner(env.db, build_case_graph(nodes, InMemorySaver())).run(TENANT, case_id)
    assert state_of(env, case_id) == "ready"
    sampled = rows(
        env.admin,
        "SELECT case_id, client_id, verdict FROM audit_samples",
    )
    assert [(s.case_id, s.client_id, s.verdict) for s in sampled] == [(case_id, "lumio", None)]
    assert "audit_sampled" in events(env, case_id)


# --------------------------------------------------------------------- rules versions (R20-1)


async def test_a_rules_change_does_not_change_a_running_cases_rule_set(env: Env) -> None:
    """SPEC-20 R20-1: a case in Waiting on candidate keeps the client rule set it started under,
    even when a new version is saved with the same effective date."""
    from lanyard_workflow.agent.facts import load_requirements, pinned_rule_set_version

    for version, requirement in ((1, "lumio.nda"), (2, "lumio.nda_v2")):
        execute(
            env,
            "INSERT INTO rule_sets (id, tenant_id, scope, layer, version, effective_date, "
            "content_sha256) VALUES (:id, :t, 'lumio', 'client', :v, '2026-01-01', :sha)",
            id=uuid.UUID(int=version),
            t=TENANT,
            v=version,
            sha=f"{version:064d}",
        )
        execute(
            env,
            "INSERT INTO requirements (tenant_id, rule_set_id, requirement_id, title, "
            "document_type) VALUES (:t, :rs, :r, 'Signed NDA', 'signed_nda')",
            t=TENANT,
            rs=uuid.UUID(int=version),
            r=requirement,
        )
    execute(
        env,
        "INSERT INTO cases (id, tenant_id, client_id, start_date, state, rule_set_version) "
        "VALUES ('TB-2026-0777', :t, 'lumio', '2026-12-14', 'waiting_on_candidate', 1)",
        t=TENANT,
    )
    async with env.db.transaction(TENANT) as conn:
        pinned = await pinned_rule_set_version(conn, "TB-2026-0777")
        running, versions = await load_requirements(
            conn, "lumio", "LK", "contractor", date(2026, 11, 28), client_version=pinned
        )
        latest, _ = await load_requirements(conn, "lumio", "LK", "contractor", date(2026, 11, 28))
    ids = {r.requirement.requirement_id for r in running}
    assert pinned == 1 and versions["client:lumio"] == 1
    assert "lumio.nda" in ids and "lumio.nda_v2" not in ids
    assert "lumio.nda_v2" in {r.requirement.requirement_id for r in latest}
    assert state_of(env, "TB-2026-0777") == "waiting_on_candidate"


# ------------------------------------------------------------------- Langfuse scores (R21-4)


async def test_review_decisions_and_corrections_become_scores_on_the_run(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SPEC-21 R21-4: each applied review is a `review.decision` score, and a correction also a
    `review.correction` score, on the latest agent run's observation; never the value itself."""
    import lanyard_workflow.review.scores as scores

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(scores, "send_score", lambda **kw: sent.append(kw) or True)
    case_id, runner = await kasun_in_review(env)
    trace, observation = "c" * 32, "d" * 16
    execute(
        env,
        "INSERT INTO agent_runs (id, tenant_id, case_id, case_version, started_at, trace_id, "
        "observation_id) VALUES (gen_random_uuid(), :t, :c, 1, now(), :trace, :obs)",
        t=TENANT,
        c=case_id,
        trace=trace,
        obs=observation,
    )
    document = rows(env.admin, "SELECT id FROM documents WHERE case_id = :c", c=case_id)[0]
    await decide(env, runner, case_id, rtw_check_free_correction(document.id, "1997-01-12"))
    names = [s["name"] for s in sent]
    assert names == ["review.decision", "review.correction"], sent
    decision, correction = sent
    assert decision["value"] == "correct_field"
    assert correction["value"] == "date_of_birth"
    for score in sent:
        assert (score["trace_id"], score["observation_id"]) == (trace, observation)
        assert "1997" not in json.dumps(score, default=str)
    # The same review applied again sends the same score IDs, never new ones.
    assert decision["score_id"] == scores.score_id(
        uuid.UUID(decision["metadata"]["review_id"]), "review.decision"
    )
