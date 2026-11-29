// A tool's effective state for one client (SPEC-30 build 3). The same rule as
// `ToolSpec.effective_state` in `tools/registry/src/lanyard_tool_registry/spec.py`, which
// `ToolRegistry.enabled` uses to build the agent's tool list; keep both in step.
//
// - A locked tool (the agent cannot work without it, or a terminal one) is always on, no switch.
// - An admin override (`tool_enablement`, true or false) wins over everything else.
// - Otherwise an always-on tool is on, and any other tool follows the client's `enabled_tools`.
// - The registry's client cap (`enabled_for`) keeps a tool off for any client outside it.
export type ToolStateSource = "always_on" | "client_settings" | "override";

export interface ToolRule {
  name: string;
  always_on: boolean;
  locked: boolean;
  enabled_for: string[] | null;
}

export interface ToolState {
  effective: boolean;
  source: ToolStateSource;
  locked: boolean;
}

export function effectiveState(
  tool: ToolRule,
  clientId: string,
  switchedOn: ReadonlySet<string>,
  overrides: ReadonlyMap<string, boolean>,
): ToolState {
  const capped = tool.enabled_for !== null && !tool.enabled_for.includes(clientId);
  const override = overrides.get(tool.name);
  if (!tool.locked && override !== undefined) {
    return { effective: override && !capped, source: "override", locked: false };
  }
  if (tool.always_on || tool.locked) {
    return { effective: !capped, source: "always_on", locked: tool.locked };
  }
  return {
    effective: !capped && switchedOn.has(tool.name),
    source: "client_settings",
    locked: false,
  };
}
