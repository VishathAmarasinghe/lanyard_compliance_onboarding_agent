"""Mirror the code registry into the `tools` table, which the admin screens read (SPEC-20).

The registry in code is the source of truth; the table is a copy the workers refresh at start.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from lanyard_tool_registry.registry import ToolRegistry

_UPSERT = text(
    """
    INSERT INTO tools (name, version, description, risk, approval, timeout_s, always_on,
                       terminal, locked, enabled_for, updated_at)
    VALUES (:name, :version, :description, :risk, :approval, :timeout, :always_on,
            :terminal, :locked, :enabled_for, now())
    ON CONFLICT (name) DO UPDATE
       SET version = EXCLUDED.version, description = EXCLUDED.description,
           risk = EXCLUDED.risk, approval = EXCLUDED.approval,
           timeout_s = EXCLUDED.timeout_s, always_on = EXCLUDED.always_on,
           terminal = EXCLUDED.terminal, locked = EXCLUDED.locked,
           enabled_for = EXCLUDED.enabled_for, updated_at = now()
     WHERE (tools.version, tools.description, tools.risk, tools.approval, tools.timeout_s,
            tools.always_on, tools.terminal, tools.locked, tools.enabled_for)
           IS DISTINCT FROM (EXCLUDED.version, EXCLUDED.description, EXCLUDED.risk,
                             EXCLUDED.approval, EXCLUDED.timeout_s, EXCLUDED.always_on,
                             EXCLUDED.terminal, EXCLUDED.locked, EXCLUDED.enabled_for)
    """
)


async def sync_tools(conn: AsyncConnection, registry: ToolRegistry) -> int:
    """Upsert every tool; returns how many tools the registry holds."""
    count = 0
    for spec in registry:
        await conn.execute(
            _UPSERT,
            {
                "name": spec.name,
                "version": spec.version,
                "description": spec.description[:4000],
                "risk": spec.risk.value,
                "approval": spec.approval.value,
                "timeout": Decimal(str(spec.timeout_s)).quantize(Decimal("0.01")),
                "always_on": spec.always_on,
                "terminal": spec.terminal,
                "locked": spec.locked,
                "enabled_for": sorted(spec.enabled_for) if spec.enabled_for is not None else None,
            },
        )
        count += 1
    return count


async def tool_overrides(conn: AsyncConnection, client_id: str) -> dict[str, bool]:
    """Per-client switches set in admin (`tool_enablement`), on top of the settings file."""
    result = await conn.execute(
        text(
            "SELECT tool_name, enabled FROM tool_enablement "
            "WHERE client_id = :client AND tool_name IS NOT NULL"
        ),
        {"client": client_id},
    )
    return {str(row.tool_name): bool(row.enabled) for row in result}
