// The MCP connection screen's rules (SPEC-20 commit 5, R20-6; SPEC-19 R19-3). A tool's full
// description is untrusted input from the server: an admin reads it before it can be allow-listed,
// and a description whose hash changed must be read again (old and new side by side) before the
// tool is re-approved. Write tools default to "approval required".
import type { ApprovalMode, McpToolGrant, McpToolReview } from "@lanyard/ts-common/contracts";

export interface GrantDraft {
  allowed: boolean;
  approval: ApprovalMode;
}

/** The current allow-list of one client on this connection, as editable drafts. */
export function draftsFor(
  tools: readonly McpToolReview[],
  clientId: string,
): Record<string, GrantDraft> {
  const drafts: Record<string, GrantDraft> = {};
  for (const tool of tools) {
    const grant = (tool.grants ?? []).find((g) => g.client_id === clientId);
    drafts[tool.name] = {
      allowed: grant !== undefined && grant.enabled && !tool.changed,
      approval: grant?.approval ?? defaultApproval(tool),
    };
  }
  return drafts;
}

/** Read-only tools may run on their own by default; anything else waits for a person. */
export function defaultApproval(tool: McpToolReview): ApprovalMode {
  return tool.read_only === true ? "automatic" : "approval_required";
}

/** A tool may be ticked only after its current description was marked as read. */
export function canAllow(tool: McpToolReview, reviewed: ReadonlySet<string>): boolean {
  return reviewed.has(`${tool.name}:${tool.description_sha256}`);
}

export function reviewKey(tool: McpToolReview): string {
  return `${tool.name}:${tool.description_sha256}`;
}

/** The `PUT /admin/mcp/{id}/allowlist` body's tools; refuses a tool nobody has read. */
export function grantsFrom(
  connection: string,
  tools: readonly McpToolReview[],
  drafts: Record<string, GrantDraft>,
  reviewed: ReadonlySet<string>,
): { grants: McpToolGrant[]; unread: string[] } {
  const grants: McpToolGrant[] = [];
  const unread: string[] = [];
  for (const tool of tools) {
    const draft = drafts[tool.name];
    if (!draft?.allowed) continue;
    if (!canAllow(tool, reviewed)) unread.push(tool.name);
    else grants.push({ connection, tool: tool.name, approval: draft.approval });
  }
  return { grants, unread };
}
