"""The action runner: `action.requested` in, each outbound action performed exactly once
(architecture section 8; SPEC-15 commit 4).

For each message, under a transaction-scoped advisory lock on the idempotency key:

1. Read the action's `action_runs` row (created by the writer, or here for a released approval).
   `succeeded` means it already ran: nothing more happens (a duplicated message sends nothing).
2. `pending` or `failed`: claim it (`running`, attempts + 1) and commit the claim before calling
   the outside world.
3. `running` or `unknown` with nobody holding the lock: an earlier attempt may have acted and
   then crashed. The adapter reconciles if it can (the spreadsheet finds its key); if it cannot
   (email, Slack), the action is marked `unknown` and dead-lettered for a person: Lanyard never
   risks sending twice.
4. Call the adapter. Success is recorded inside the lock's transaction: `succeeded`, the
   external ID, the sent email's Message-ID on the outbox row (thread matching reads it), and
   an `action_completed` case event. A failure that certainly did not reach the outside world
   is marked `failed` and retried; a permanent one is dead-lettered.

The inbox (handled message IDs) in the consumer is a second, cheaper guard in front of this.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from typing import Any

from lanyard_contracts.activity import ActivityStatus, ActivityStepStatus
from lanyard_contracts.common import ActionType
from lanyard_contracts.events import ActionRequestedEnvelope
from lanyard_contracts.settings import SettingsError, load_client_settings
from opentelemetry import trace
from py_common.db import Database
from py_common.masking import mask
from py_common.messaging.consumer import MessageContext
from py_common.messaging.errors import PermanentError, is_permanent
from py_common.messaging.topology import RETRY_LIMIT
from py_common.telemetry import action_span, set_attributes
from py_common.telemetry import metrics as m
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_workflow import activity, cases
from lanyard_workflow.actions.adapters.base import (
    ActionAdapter,
    ActionContext,
    AdapterResult,
    CaseContext,
    NotPerformed,
    OutcomeUnknown,
)

log = logging.getLogger(__name__)


class ActionBusy(RuntimeError):  # noqa: N818 - reads as a state
    """Another runner holds this action right now; the message is retried shortly."""


async def load_case_context(conn: AsyncConnection, case_id: str) -> CaseContext:
    row = (
        await conn.execute(
            text(
                """
                SELECT c.id, c.client_id, cl.name AS client_name, cl.settings, c.placement_id,
                       cand.full_name, cand.email, p.role, p.start_date
                  FROM cases c
                  LEFT JOIN clients cl ON cl.tenant_id = c.tenant_id AND cl.id = c.client_id
                  LEFT JOIN candidates cand ON cand.id = c.candidate_id
                  LEFT JOIN placements p ON p.id = c.placement_id
                 WHERE c.id = :case
                """
            ),
            {"case": case_id},
        )
    ).first()
    if row is None:
        raise PermanentError(f"no case {case_id}")
    settings = None
    if row.settings:
        try:
            settings = load_client_settings(dict(row.settings), source=f"clients.{row.client_id}")
        except SettingsError:
            settings = None
    hr: set[str] = set()
    if settings is not None:
        hr |= {a for a in (settings.signoff.hr_contact, settings.handoff_email) if a}
    if row.client_id is not None:
        contacts = await conn.execute(
            text("SELECT email FROM client_contacts WHERE client_id = :c AND kind = 'hr'"),
            {"c": row.client_id},
        )
        hr |= {str(e) for e in contacts.scalars()}
    last = (
        await conn.execute(
            text(
                """
                SELECT e.message_id, e."references", e.in_reply_to, e.provider_thread_id
                  FROM inbound_emails e JOIN uploads u ON u.inbound_email_id = e.id
                 WHERE u.case_id = :case ORDER BY e.received_at DESC LIMIT 1
                """
            ),
            {"case": case_id},
        )
    ).first()
    references: tuple[str, ...] = ()
    if last is not None:
        references = tuple(
            dict.fromkeys(
                r for r in [*(last.references or []), last.in_reply_to, last.message_id] if r
            )
        )
    token = (
        await conn.execute(
            text(
                "SELECT id FROM signoff_tokens WHERE case_id = :case AND used_at IS NULL "
                "AND expires_at > now() ORDER BY created_at DESC LIMIT 1"
            ),
            {"case": case_id},
        )
    ).scalar_one_or_none()
    return CaseContext(
        signoff_token_id=token,
        case_id=row.id,
        client_id=row.client_id,
        client_name=row.client_name,
        settings=settings,
        placement_id=row.placement_id,
        candidate_name=row.full_name,
        candidate_email=row.email,
        hr_contacts=frozenset(hr),
        role=row.role,
        start_date=row.start_date,
        last_message_id=last.message_id if last else None,
        references=references,
        provider_thread_id=last.provider_thread_id if last else None,
    )


ESCALATE = frozenset({ActionType.UPDATE_CLIENT_SYSTEM})
SENT = frozenset({ActionType.SEND_EMAIL, ActionType.NOTIFY_SLACK})


class ActionRunner:
    def __init__(
        self,
        db: Database,
        adapters: Mapping[ActionType, ActionAdapter],
        *,
        coordinator_channel: str = "#lanyard-coordinators",
    ) -> None:
        self.db = db
        self.adapters = dict(adapters)
        self.coordinator_channel = coordinator_channel

    async def handle(self, context: MessageContext) -> None:
        envelope = context.envelope
        if not isinstance(envelope, ActionRequestedEnvelope):
            raise PermanentError("the action runner only takes action.requested")
        request = envelope.payload
        action = request.action
        adapter = self.adapters.get(action.type)
        if adapter is None:
            raise PermanentError(f"no adapter for {action.type.value}")
        ctx = ActionContext(
            tenant_id=envelope.tenant_id,
            case_id=envelope.case_id,
            action_id=request.action_id,
            idempotency_key=envelope.idempotency_key,
        )
        case = await load_case_context(context.connection, envelope.case_id)
        with action_span(
            action.type.value,
            idempotency_key=ctx.idempotency_key,
            case_id=envelope.case_id,
            tenant_id=envelope.tenant_id,
        ):
            try:
                await self._run(ctx, adapter, action, case, approval_id=request.approval_id)
            except ActionBusy:
                m.actions.add(1, {"type": action.type.value, "outcome": "busy"})
                raise
            except Exception as error:
                m.actions.add(1, {"type": action.type.value, "outcome": "failed"})
                last = context.attempt >= RETRY_LIMIT
                final = last or is_permanent(error) or isinstance(error, OutcomeUnknown)
                if action.type in ESCALATE and (last or is_permanent(error)):
                    await self._escalate(ctx, action, error)
                await self._card_failed(ctx, error, final=final)
                raise
            m.actions.add(1, {"type": action.type.value, "outcome": "done"})

    async def _card_failed(self, ctx: ActionContext, error: BaseException, *, final: bool) -> None:
        """The action's card on the activity board (SPEC-29): retried, or failed for good."""
        if isinstance(error, OutcomeUnknown):
            outcome = "It may already have run and cannot be checked; a person must look"
        elif final:
            outcome = f"Failed: {mask(type(error).__name__)}"
        else:
            outcome = "Failed; it will be tried again"
        try:
            async with self.db.transaction(ctx.tenant_id) as conn:
                await activity.send_finished(
                    conn,
                    ctx.tenant_id,
                    ctx.idempotency_key,
                    status=ActivityStatus.FAILED if final else ActivityStatus.RUNNING,
                    outcome=outcome,
                    step_status=ActivityStepStatus.FAILED if final else ActivityStepStatus.WARNING,
                )
        except Exception:
            log.warning("activity send card not updated", exc_info=True)

    async def _escalate(self, ctx: ActionContext, action: Any, error: BaseException) -> None:
        """A write to the client's system failed for good: the case goes to a person as a
        system issue (SPEC-19 R19-3). Replaying the dead-lettered message later still creates
        one ticket: the action's idempotency key is unchanged."""
        from datetime import UTC, datetime

        from lanyard_contracts.case import CaseState, Reason, Route

        from lanyard_workflow.review.route import apply_route

        async with self.db.transaction(ctx.tenant_id) as conn:
            case = await cases.get_case(conn, ctx.case_id, lock=True)
            if case is None or case.state in (CaseState.CLOSED, CaseState.NEEDS_REVIEW):
                return
            reason = Reason(
                code="CLIENT_SYSTEM_FAILED",
                text="The client's system could not be updated after retries ("
                + mask(f"{type(error).__name__}: {error}")[:200]
                + "). This is a system issue; engineering is alerted and the action can be "
                "retried.",
                citations=[f"action:{ctx.action_id}"],
            )
            await apply_route(
                conn,
                ctx.case_id,
                Route.NEEDS_REVIEW,
                key=f"action_failed:{ctx.idempotency_key}",
                reasons=[reason],
                summary="Updating the client's system failed; a person must check",
                actor="system",
                now=datetime.now(UTC),
                coordinator_channel=self.coordinator_channel,
                event_payload={"system_issue": True, "action": action.type.value},
            )
        log.error(
            "client system update failed; case sent to review",
            extra={"alert": "client_system_failed", "key": ctx.idempotency_key},
        )

    async def _run(
        self,
        ctx: ActionContext,
        adapter: ActionAdapter,
        action: Any,
        case: CaseContext,
        *,
        approval_id: Any,
    ) -> None:
        async with self.db.transaction(ctx.tenant_id) as lock:
            held = (
                await lock.execute(
                    text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 1))"),
                    {"key": f"lanyard:action:{ctx.tenant_id}:{ctx.idempotency_key}"},
                )
            ).scalar_one()
            if not held:
                raise ActionBusy("another runner is performing this action")
            status = await self._claim(ctx, action, approval_id)
            if status == "succeeded":
                log.info("action already done; nothing sent", extra={"key": ctx.idempotency_key})
                return
            try:
                if status == "running":
                    result = await adapter.reconcile(ctx, action, case)
                    if result is None:
                        await self._mark(ctx, "unknown", "an earlier attempt may have run")
                        raise OutcomeUnknown(
                            f"{action.type.value} may already have run and cannot be checked"
                        )
                else:
                    result = await adapter.perform(ctx, action, case)
            except NotPerformed as error:
                await self._mark(ctx, "failed", str(error))
                raise
            except OutcomeUnknown:
                raise
            except Exception as error:
                if is_permanent(error):
                    await self._mark(ctx, "failed", f"{type(error).__name__}: {error}")
                else:
                    # It may have reached the outside world: the next attempt reconciles.
                    await self._mark(ctx, "running", f"{type(error).__name__}: outcome unknown")
                raise
            await self._succeed(lock, ctx, action, result)

    async def _claim(self, ctx: ActionContext, action: Any, approval_id: Any) -> str:
        """Claim the action; returns 'claimed', 'running' (to reconcile) or 'succeeded'."""
        async with self.db.transaction(ctx.tenant_id) as conn:
            await conn.execute(
                text(
                    """
                    INSERT INTO action_runs (id, tenant_id, case_id, idempotency_key, action_type,
                                             approval_id)
                    VALUES (:id, :tenant, :case, :key, :type, :approval)
                    ON CONFLICT DO NOTHING
                    """
                ),
                {
                    "id": ctx.action_id,
                    "tenant": ctx.tenant_id,
                    "case": ctx.case_id,
                    "key": ctx.idempotency_key,
                    "type": action.type.value,
                    "approval": approval_id,
                },
            )
            row = (
                await conn.execute(
                    text("SELECT status FROM action_runs WHERE idempotency_key = :key FOR UPDATE"),
                    {"key": ctx.idempotency_key},
                )
            ).one()
            if row.status == "succeeded":
                return "succeeded"
            attempts = (
                await conn.execute(
                    text("SELECT attempts FROM action_runs WHERE idempotency_key = :key"),
                    {"key": ctx.idempotency_key},
                )
            ).scalar_one()
            await activity.send_started(
                conn,
                ctx.tenant_id,
                ctx.case_id,
                ctx.idempotency_key,
                action.type.value,
                int(attempts or 0) + 1,
            )
            if row.status in ("running", "unknown"):
                await conn.execute(
                    text(
                        "UPDATE action_runs SET attempts = attempts + 1 "
                        "WHERE idempotency_key = :key"
                    ),
                    {"key": ctx.idempotency_key},
                )
                return "running"
            await conn.execute(
                text(
                    "UPDATE action_runs SET status = 'running', attempts = attempts + 1, "
                    "started_at = now(), last_error = NULL WHERE idempotency_key = :key"
                ),
                {"key": ctx.idempotency_key},
            )
            return "claimed"

    async def _mark(self, ctx: ActionContext, status: str, error: str) -> None:
        async with self.db.transaction(ctx.tenant_id) as conn:
            await conn.execute(
                text(
                    "UPDATE action_runs SET status = :status, last_error = :error "
                    "WHERE idempotency_key = :key AND status <> 'succeeded'"
                ),
                {"status": status, "error": mask(error)[:500], "key": ctx.idempotency_key},
            )
        log.warning(
            "action not completed",
            extra={"key": ctx.idempotency_key, "status": status, "error": mask(error)[:200]},
        )

    async def _succeed(
        self, conn: AsyncConnection, ctx: ActionContext, action: Any, result: AdapterResult
    ) -> None:
        details = {k: mask(str(v))[:500] for k, v in result.details.items()}
        set_attributes(
            trace.get_current_span(),
            {
                "lanyard.action.external_id": result.external_id,
                "lanyard.action.message_id": result.message_id,
            },
        )
        await conn.execute(
            text(
                """
                UPDATE action_runs
                   SET status = 'succeeded', external_id = :external, message_id = :message,
                       details = CAST(:details AS jsonb), completed_at = now(), last_error = NULL
                 WHERE idempotency_key = :key
                """
            ),
            {
                "external": result.external_id,
                "message": result.message_id,
                "details": json.dumps(details),
                "key": ctx.idempotency_key,
            },
        )
        await conn.execute(
            text(
                "UPDATE outbox SET external_id = :external WHERE idempotency_key = :key "
                "AND event_type = 'action.requested'"
            ),
            {"external": result.message_id or result.external_id, "key": ctx.idempotency_key},
        )
        await conn.execute(
            text(
                "UPDATE approvals SET status = 'sent', sent_at = now() "
                "WHERE idempotency_key = :key AND status IN ('approved', 'edited')"
            ),
            {"key": ctx.idempotency_key},
        )
        case = await cases.get_case(conn, ctx.case_id, lock=True)
        if case is not None:
            await cases.append_event(
                conn,
                case,
                "action_completed",
                f"{action.type.value.replace('_', ' ').capitalize()} done",
                payload={"action": action.type.value, "key": ctx.idempotency_key, **details},
            )
        await activity.send_finished(
            conn,
            ctx.tenant_id,
            ctx.idempotency_key,
            status=ActivityStatus.DONE,
            outcome="Sent" if action.type in SENT else "Done",
            step_status=ActivityStepStatus.DONE,
        )
        log.info("action done", extra={"key": ctx.idempotency_key, "action": action.type.value})
