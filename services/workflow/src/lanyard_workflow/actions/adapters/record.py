"""`save_record`: the final `CaseRecord` written to the placement (R15-2). Always automatic,
never frozen; writing it again with the same content is harmless, so a retry simply rewrites."""

from __future__ import annotations

from lanyard_contracts.common import ActionType
from lanyard_contracts.events import SaveRecordAction
from py_common.db import Database
from sqlalchemy import text

from lanyard_workflow.actions.adapters.base import (
    ActionContext,
    AdapterConfigError,
    AdapterResult,
    CaseContext,
)
from lanyard_workflow.actions.records import build_case_record


class SaveRecordAdapter:
    action_type = ActionType.SAVE_RECORD

    def __init__(self, db: Database) -> None:
        self.db = db

    async def perform(
        self, ctx: ActionContext, action: SaveRecordAction, case: CaseContext
    ) -> AdapterResult:
        async with self.db.transaction(ctx.tenant_id) as conn:
            record, placement_id = await build_case_record(conn, ctx.case_id)
            if placement_id != action.placement_id:
                raise AdapterConfigError("the record's placement is not the action's placement")
            await conn.execute(
                text(
                    "UPDATE placements SET record = CAST(:record AS jsonb), updated_at = now() "
                    "WHERE id = :id"
                ),
                {"record": record.model_dump_json(), "id": placement_id},
            )
        return AdapterResult(
            external_id=str(placement_id),
            details={"route": record.route.value, "state": record.state.value},
        )

    async def reconcile(
        self, ctx: ActionContext, action: SaveRecordAction, case: CaseContext
    ) -> AdapterResult | None:
        return await self.perform(ctx, action, case)
