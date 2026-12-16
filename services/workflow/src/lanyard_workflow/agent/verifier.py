"""The second check before Ready (SPEC-34, ADR-0053).

    verifier = Verifier(layer)
    record = await verifier.check(run, facts, trail=trail)   # only for an accepted Ready
    summary.verifier = record
    summary.forced_reasons += record_reasons(record, run)

When the agent proposes Ready, a separate model reads the same evidence and looks only for
reasons the case should not be Ready. It is a step of the checking pass, after the agent and
before the gate, not part of the agent: it never shares the agent's state, so it never sees the
agent's thoughts, notes, reasons or route (LangGraph's evaluator pattern; an `after_agent`
middleware would have been handed all of them). Its objections go to a person, never back to the
agent.

- **Packet.** Built in code from what the run read and checked: each satisfied item's rule, the
  documents offered for it (as `read_document` summarised them, identity numbers and dates of
  birth hidden, plus the masked evidence quotes), the code checks, the policy passages the run
  retrieved, the placement and today's date. Document text is wrapped as data (rule 14).
- **Call.** One structured call through the shared `StructuredCaller` on the `verifier` role
  (`ProviderStrategy(strict=True)`, the layer's retry, fallback, rate limit and usage, one repair
  attempt), inside its own usage ledger whose calls are then added to the run's, so case cost
  includes the check but a fallback here never marks the agent's run degraded.
- **Decided in code.** An objection survives only when every citation is in the packet and every
  quoted phrase is in what it cites (the citation guard's rule). `enforce` turns each surviving
  objection into a `VERIFIER_OBJECTION` reason; `shadow` records it and changes nothing; a check
  that cannot run is `VERIFIER_UNAVAILABLE` (not Ready: it fails safe) in `enforce`.
- **Shown.** `verifier_*` trail events (its reasoning, masked; one line per item; the outcome), an
  `evaluator` observation `verify_ready` in Langfuse with its input and output, the metrics
  `lanyard_verifier_runs` and `lanyard_verifier_objections`, and the score `verifier.objections`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from decimal import Decimal
from typing import Any

from lanyard_agent_tools import CaseFacts, RunRecorder
from lanyard_agent_tools.proposal import ProposalInput, document_key, unsupported_quotes
from lanyard_agent_tools.summaries import summarise_check, summarise_extraction
from lanyard_contracts.agent_run import (
    VerifierEndPayload,
    VerifierItemPayload,
    VerifierOutcome,
    VerifierStartPayload,
)
from lanyard_contracts.case import ItemState, Reason, Route
from lanyard_contracts.documents import Extraction
from lanyard_contracts.proposal import (
    VERIFIER_OBJECTION,
    VERIFIER_UNAVAILABLE,
    ProposedRoute,
    VerifierMode,
    VerifierObjection,
    VerifierVerdict,
)
from lanyard_read_document.model import neutralise
from lanyard_workflow.agent.events import RunTrail
from lanyard_workflow.agent.harness import AgentRun
from lanyard_workflow.agent.persist import VerifierRecord
from py_common.llm import ModelLayer, Role
from py_common.llm.content import message_parts
from py_common.llm.ledger import model_run
from py_common.llm.structured import StructuredCaller
from py_common.masking import mask, mask_value
from py_common.prompts import Prompt, PromptLoader
from py_common.telemetry import metrics as m
from py_common.telemetry import set_io, verifier_span
from py_common.telemetry.langfuse import send_score
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger(__name__)

PROMPT = "lanyard/verifier/system"
MAX_PASSAGES = 30
MAX_PASSAGE_CHARS = 3000


class VerifierSettings(BaseSettings):
    """`VERIFIER_*`, with safe defaults; every one is in `.env.example`."""

    model_config = SettingsConfigDict(env_prefix="VERIFIER_", extra="ignore")

    mode: VerifierMode = VerifierMode.SHADOW
    """off; shadow (record, change nothing: production starts here); enforce."""

    timeout_s: float = Field(default=90.0, gt=0, le=600)
    """The whole check, retries and fallback included."""

    shadow_min_cases: int = Field(default=50, ge=0, le=100_000)
    """Ready cases to see in shadow before the owner decides on `enforce` (dashboard only)."""


def eligible(run: AgentRun) -> bool:
    """Only the agent's own accepted Ready proposal, from a run that is not degraded: every other
    route is already as safe as the check could make it, and a degraded run never reaches Ready
    (the gate sends it to review)."""
    proposal = run.proposal
    return proposal is not None and proposal.route is Route.READY and not run.degraded


# ------------------------------------------------------------------------------ the packet


def _satisfied(proposal: ProposedRoute) -> list[str]:
    return [i.requirement_id for i in proposal.items if i.status is ItemState.SATISFIED]


def _offered(recorder: RunRecorder) -> dict[str, list[str]]:
    """The documents the accepted proposal named for each item (the claim being checked)."""
    if not recorder.proposals:
        return {}
    accepted = recorder.proposals[-1]
    if not isinstance(accepted, ProposalInput):
        return {}
    return {item.requirement_id: list(item.document_ids) for item in accepted.items}


def _quotes(extraction: Extraction) -> dict[str, str]:
    """Masked evidence quotes of the fields a person may see (sensitive ones stay hidden)."""
    summary = {f.name: f for f in summarise_extraction(extraction).fields}
    out: dict[str, str] = {}
    for name, info in summary.items():
        if info.sensitive:
            continue
        evidence = getattr(getattr(extraction.data, name, None), "evidence", None)
        if evidence is not None and evidence.quote:
            out[name] = neutralise(mask(evidence.quote))
    return out


def build_packet(
    facts: CaseFacts, recorder: RunRecorder, proposal: ProposedRoute, today: str
) -> tuple[dict[str, Any], frozenset[str]]:
    """The evidence packet and the IDs it lets an objection cite. Nothing from the agent's own
    words is in it: no thought, note, reason or route."""
    offered = _offered(recorder)
    allowed: set[str] = set()
    used_checks: set[str] = set()
    items: list[dict[str, Any]] = []
    for requirement_id in _satisfied(proposal):
        effective = facts.requirement(requirement_id)
        if effective is None:
            continue
        rule = effective.requirement
        accepted = [t.value for t in rule.conditions.accepted_types] or [rule.document_type.value]
        documents = []
        for raw in offered.get(requirement_id, []):
            key = document_key(recorder, facts, raw)
            extraction = recorder.extractions.get(key) if key is not None else None
            if extraction is None:
                continue
            doc_id = str(extraction.document_id)
            checks = [c for cid, c in recorder.checks.items() if doc_id in cid]
            used_checks.update(c.check_id for c in checks)
            summary = summarise_extraction(extraction, tuple(checks))
            allowed.add(summary.citation)
            allowed.update(c.check_id for c in summary.checks)
            documents.append(
                {
                    **summary.model_dump(mode="json"),
                    "evidence_quotes": _quotes(extraction),
                }
            )
        items.append(
            {
                "requirement_id": requirement_id,
                "title": rule.title,
                "layer": str(getattr(effective.layer, "value", effective.layer)),
                "rule": {
                    "accepted_document_types": accepted,
                    "contract_types": [str(getattr(c, "value", c)) for c in rule.contract_types],
                    "max_age_days": rule.conditions.max_age_days,
                    "pending_allowed_until_day": rule.conditions.pending_allowed_until_day,
                    "required_checks": list(rule.required_checks),
                    "coordinator_verification_only": rule.coordinator_verification,
                },
                "documents": documents,
            }
        )
    case_checks = [
        summarise_check(c).model_dump(mode="json")
        for cid, c in recorder.checks.items()
        if cid not in used_checks and facts.case_id in cid
    ]
    allowed.update(c["check_id"] for c in case_checks)
    passages = []
    for chunk in list(recorder.chunks.values())[:MAX_PASSAGES]:
        allowed.add(chunk.chunk_id)
        passages.append(
            {
                "chunk_id": chunk.chunk_id,
                "document": chunk.document_title,
                "clause": chunk.clause,
                "section": " > ".join(chunk.section_path),
                "text": neutralise(mask(chunk.text[:MAX_PASSAGE_CHARS])),
            }
        )
    placement = facts.placement
    packet = {
        "today": today,
        "placement": {
            "client": facts.client_name,
            "role": placement.role if placement else None,
            "country": placement.country if placement else None,
            "contract_type": placement.contract_type if placement else None,
            "start_date": placement.start_date.isoformat() if placement else None,
        },
        "items": items,
        "case_checks": case_checks,
        "policy_passages": passages,
    }
    return mask_value(packet), frozenset(allowed)


def screen(
    verdict: VerifierVerdict,
    *,
    items: list[str],
    allowed: frozenset[str],
    recorder: RunRecorder,
) -> tuple[list[VerifierObjection], list[str]]:
    """Objections that cite only the packet and quote only what they cite; and why the rest
    were dropped."""
    kept: list[VerifierObjection] = []
    dropped: list[str] = []
    for objection in verdict.objections:
        where = objection.requirement_id
        if where not in items:
            dropped.append(f"{where}: not an item the check was asked about")
            continue
        outside = [c for c in objection.citations if c not in allowed]
        if outside:
            dropped.append(
                f"{where}: cites what the packet does not hold ({', '.join(outside[:3])})"
            )
            continue
        misquoted = unsupported_quotes(objection.problem, list(objection.citations), recorder)
        if misquoted:
            dropped.append(f'{where}: quotes "{misquoted[0][:60]}", which is not in its sources')
            continue
        kept.append(objection)
    return kept, dropped


def record_reasons(record: VerifierRecord, run: AgentRun) -> list[Reason]:
    """The forced reasons the record adds: none in shadow or off; in enforce, one per objection,
    or `VERIFIER_UNAVAILABLE` when the check could not run."""
    if record.mode is not VerifierMode.ENFORCE:
        return []
    if record.outcome is VerifierOutcome.UNAVAILABLE:
        return [
            Reason(
                code=VERIFIER_UNAVAILABLE,
                text="The second check before Ready could not run, so the case is not approved "
                "automatically; a person reviews it.",
                citations=[run.citation],
            )
        ]
    return [
        Reason(
            code=VERIFIER_OBJECTION,
            text=f"Second check: {o.problem}",
            citations=list(o.citations),
        )
        for o in record.objections
    ]


# ------------------------------------------------------------------------------ the check


class Verifier:
    """Runs the second check for one Ready proposal. Never raises into the pass."""

    def __init__(
        self,
        layer: ModelLayer,
        *,
        settings: VerifierSettings | None = None,
        prompts: PromptLoader | Prompt | None = None,
        prompts_dir: Any = None,
    ) -> None:
        self.layer = layer
        self.settings = settings or VerifierSettings()
        if prompts is None and prompts_dir is not None:
            prompts = PromptLoader.for_dir(prompts_dir)
        self._prompts: PromptLoader | Prompt = prompts or PromptLoader()
        self._caller = StructuredCaller(
            layer,
            role=Role.VERIFIER,
            strict=True,
            span_name="verify_ready.model_call",
            tracer_name="lanyard.verifier",
        )

    @property
    def mode(self) -> VerifierMode:
        return self.settings.mode

    def prompt(self) -> Prompt:
        if isinstance(self._prompts, Prompt):
            return self._prompts
        return self._prompts.get(PROMPT)

    def _primary_model(self) -> str | None:
        try:
            return self.layer.config.role(Role.VERIFIER).primary.model
        except (KeyError, ValueError):
            return None

    async def off(self, trail: RunTrail | None) -> VerifierRecord:
        """`VERIFIER_MODE=off` on a Ready proposal: nothing runs, and the trail says so."""
        record = VerifierRecord(mode=VerifierMode.OFF, outcome=VerifierOutcome.OFF)
        if trail is not None:
            await trail.verifier_end(
                VerifierEndPayload(
                    outcome=VerifierOutcome.OFF, objections=0, duration_ms=0, cost_usd="0"
                )
            )
        m.verifier_runs.add(1, {"mode": "off", "outcome": "off"})
        return record

    async def check(
        self, run: AgentRun, facts: CaseFacts, *, trail: RunTrail | None, today: str
    ) -> VerifierRecord:
        proposal = run.proposal
        if proposal is None:  # eligible() checked it; kept for type narrowing
            raise ValueError("the second check needs the agent's proposal")
        mode = self.mode
        packet, allowed = build_packet(facts, run.recorder, proposal, today)
        items = [i["requirement_id"] for i in packet["items"]]
        primary = self._primary_model()
        started = time.monotonic()
        if trail is not None:
            await trail.verifier_start(
                VerifierStartPayload(
                    items=items, model=primary or "unknown", fallback=False, mode=mode.value
                )
            )
        with verifier_span(
            case_id=facts.case_id,
            client_id=facts.client_id,
            tenant_id=facts.tenant_id,
            mode=mode.value,
            items=len(items),
        ) as span:
            set_io(span, input={"items": items, "packet_size": len(str(packet))})
            record = await self._judge(run, packet, allowed, items, primary, mode, trail, facts)
            record.duration_ms = int((time.monotonic() - started) * 1000)
            set_io(span, output=record.model_dump(mode="json"))
            span_id = format(span.get_span_context().span_id, "016x")
        await self._finish(run, record, trail, span_id)
        return record

    async def _judge(
        self,
        run: AgentRun,
        packet: dict[str, Any],
        allowed: frozenset[str],
        items: list[str],
        primary: str | None,
        mode: VerifierMode,
        trail: RunTrail | None,
        facts: CaseFacts,
    ) -> VerifierRecord:
        with model_run() as ledger:
            ledger.client_id = run.ledger.client_id
            try:
                prompt = self.prompt()
                answer = await asyncio.wait_for(
                    self._caller.answer(
                        system=prompt.text,
                        content=[
                            {
                                "type": "text",
                                "text": "<evidence_packet>\n"
                                + json.dumps(packet, ensure_ascii=False, indent=1)
                                + "\n</evidence_packet>",
                            }
                        ],
                        schema=VerifierVerdict,
                        purpose="verify_ready",
                        prompt=prompt,
                    ),
                    timeout=self.settings.timeout_s,
                )
            except Exception as error:  # timeout, refusal, invalid twice, outage: fail safe
                log.warning(
                    "second check unavailable",
                    extra={"error": type(error).__name__, "case_id": facts.case_id},
                )
                return self._merge(
                    run,
                    ledger,
                    VerifierRecord(
                        mode=mode,
                        outcome=VerifierOutcome.UNAVAILABLE,
                        items=items,
                        model=primary,
                        error=f"{type(error).__name__}: {mask(str(error))[:300]}",
                    ),
                )
        model = _model_of(answer.message) or primary
        fallback = bool(model and primary and model != primary and not model.startswith(primary))
        if trail is not None and answer.message is not None:
            reasoning = message_parts(answer.message).reasoning_text
            if reasoning:
                await trail.verifier_thought(reasoning)
        kept, dropped = screen(answer.value, items=items, allowed=allowed, recorder=run.recorder)
        if kept:
            outcome = (
                VerifierOutcome.SENT_TO_REVIEW
                if mode is VerifierMode.ENFORCE
                else VerifierOutcome.SHADOW_OBJECTED
            )
        else:
            outcome = VerifierOutcome.KEPT_READY
        return self._merge(
            run,
            ledger,
            VerifierRecord(
                mode=mode,
                outcome=outcome,
                items=items,
                objections=kept,
                dropped=dropped,
                model=model,
                fallback=fallback,
            ),
        )

    @staticmethod
    def _merge(run: AgentRun, ledger: Any, record: VerifierRecord) -> VerifierRecord:
        """The check's model calls join the run's ledger: case cost includes them."""
        cost = Decimal(0)
        for call in ledger.calls:
            run.ledger.add(call)
            cost += call.cost_usd
        record.cost_usd = str(cost.quantize(Decimal("0.000001")))
        return record

    async def _finish(
        self, run: AgentRun, record: VerifierRecord, trail: RunTrail | None, span_id: str
    ) -> None:
        objecting = {o.requirement_id: o for o in record.objections}
        if trail is not None:
            for requirement_id in record.items:
                objection = objecting.get(requirement_id)
                await trail.verifier_item(
                    VerifierItemPayload(
                        requirement_id=requirement_id,
                        objection=objection is not None,
                        problem=objection.problem if objection else None,
                        citations=list(objection.citations) if objection else [],
                    )
                )
            await trail.verifier_end(
                VerifierEndPayload(
                    outcome=record.outcome,
                    objections=len(record.objections),
                    dropped=len(record.dropped),
                    dropped_why=[d[:500] for d in record.dropped[:10]],
                    model=record.model,
                    fallback=record.fallback,
                    duration_ms=record.duration_ms,
                    cost_usd=record.cost_usd,
                )
            )
        m.verifier_runs.add(1, {"mode": record.mode.value, "outcome": record.outcome.value})
        if record.objections:
            m.verifier_objections.add(len(record.objections), {"mode": record.mode.value})
        send_score(
            name="verifier.objections",
            value=float(len(record.objections)),
            trace_id=run.trace_id,
            observation_id=span_id,
            comment=f"{record.mode.value}: {record.outcome.value}",
        )
        log.info(
            "second check finished",
            extra={
                "mode": record.mode.value,
                "outcome": record.outcome.value,
                "objections": len(record.objections),
                "dropped": len(record.dropped),
                "model": record.model,
                "fallback": record.fallback,
                "duration_ms": record.duration_ms,
            },
        )


def _model_of(message: Any) -> str | None:
    metadata = getattr(message, "response_metadata", None) or {}
    name = metadata.get("model_name") or metadata.get("model")
    return str(name) if name else None


__all__ = [
    "PROMPT",
    "Verifier",
    "VerifierSettings",
    "build_packet",
    "eligible",
    "record_reasons",
    "screen",
]
