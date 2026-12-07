"use client";

// One discovered tool as an admin reviews it (SPEC-32 sections 3 and 4): the AI's suggestion
// (summary, Read or Write and why, how sure, risks, the code guard's notes), the server's full
// description and schema as plain text, its hints, the approved text beside a changed one, and
// the approval form. The description is data from the server: shown, never obeyed.
import type { McpTool, McpToolGroup, McpToolKind } from "@lanyard/ts-common/contracts";
import { AlertTriangle, Bot, Check, ChevronDown, ChevronRight, X } from "lucide-react";
import { useState } from "react";

import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  approvable,
  draftFor,
  GROUP_LABEL,
  GROUPS,
  hintWords,
  needsReadTick,
  RISK_LABEL,
  TOOL_STATE,
  type ApprovalDraft,
} from "@/lib/mcp";

function KindBadge({ kind }: { kind: McpToolKind }) {
  return (
    <ToneBadge tone={kind === "read" ? "success" : "danger"}>
      {kind === "read" ? "Read" : "Write"}
    </ToneBadge>
  );
}

function PlainText({ text, testId }: { text: string | null | undefined; testId?: string }) {
  return (
    <pre
      data-testid={testId}
      className="max-h-72 overflow-auto rounded-md border bg-muted/40 p-3 font-sans text-xs leading-relaxed whitespace-pre-wrap break-words"
    >
      {text || "(no description)"}
    </pre>
  );
}

export function ToolCard({
  tool,
  busy,
  onApprove,
  onDecline,
}: {
  tool: McpTool;
  busy: boolean;
  onApprove: (draft: ApprovalDraft) => void;
  onDecline: () => void;
}) {
  const [draft, setDraft] = useState<ApprovalDraft>(() => draftFor(tool));
  const [open, setOpen] = useState(tool.state === "pending" || tool.state === "changed");
  const [showSchema, setShowSchema] = useState(false);
  const suggestion = tool.suggestion;
  const state = TOOL_STATE[tool.state];
  const problem = approvable(tool, draft);
  const reviewable = tool.state !== "removed";
  const set = (patch: Partial<ApprovalDraft>) => setDraft((d) => ({ ...d, ...patch }));
  return (
    <Card data-testid={`mcp-tool-${tool.name}`}>
      <CardContent className="flex flex-col gap-3 p-4">
        <button
          type="button"
          className="flex items-start gap-2 text-left"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
        >
          {open ? (
            <ChevronDown className="mt-0.5 size-4 shrink-0" />
          ) : (
            <ChevronRight className="mt-0.5 size-4 shrink-0" />
          )}
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-sm font-medium">{tool.name}</span>
              <ToneBadge tone={state.tone}>{state.label}</ToneBadge>
              {tool.approval && <KindBadge kind={tool.approval.kind} />}
              {suggestion?.check_this && tool.state !== "approved" && (
                <ToneBadge tone="warning">Check this</ToneBadge>
              )}
            </div>
            {suggestion?.summary && (
              <p className="text-sm text-muted-foreground">{suggestion.summary}</p>
            )}
          </div>
        </button>

        {open && (
          <div className="flex flex-col gap-4 pl-6">
            {/* The AI's suggestion: never an approval. */}
            {tool.review_status === "pending" && (
              <p className="text-xs text-muted-foreground" data-testid="mcp-review-pending">
                The AI review is reading this tool…
              </p>
            )}
            {tool.review_status === "failed" && (
              <p className="text-xs text-destructive">
                {tool.review_error ?? "The AI review could not run."} Decide from the description
                below, or ask for the review again.
              </p>
            )}
            {suggestion && (
              <div
                className="flex flex-col gap-2 rounded-md border bg-muted/30 p-3"
                data-testid="mcp-suggestion"
              >
                <div className="flex flex-wrap items-center gap-2 text-xs font-medium">
                  <Bot className="size-4" /> AI suggestion: <KindBadge kind={suggestion.kind} />
                  <span className="text-muted-foreground">
                    {suggestion.confidence} confidence · {GROUP_LABEL[suggestion.group]}
                  </span>
                  {suggestion.ai_kind !== suggestion.kind && (
                    <span className="text-amber-700 dark:text-amber-300">
                      (the model said {suggestion.ai_kind}; the guard kept it as {suggestion.kind})
                    </span>
                  )}
                </div>
                <p className="text-sm">{suggestion.reason}</p>
                {(suggestion.risk_flags ?? []).length > 0 && (
                  <div className="flex flex-wrap gap-1">
                    {(suggestion.risk_flags ?? []).map((flag) => (
                      <ToneBadge key={flag} tone="warning">
                        {RISK_LABEL[flag]}
                      </ToneBadge>
                    ))}
                  </div>
                )}
                {(suggestion.guard_notes ?? []).length > 0 && (
                  <ul className="flex flex-col gap-1 text-xs text-amber-800 dark:text-amber-200">
                    {(suggestion.guard_notes ?? []).map((note) => (
                      <li key={note} className="flex gap-1">
                        <AlertTriangle className="mt-0.5 size-3 shrink-0" /> {note}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {tool.state === "changed" && tool.approved_contract && (
              <div className="grid gap-3 md:grid-cols-2" data-testid="mcp-diff">
                <div className="flex flex-col gap-1">
                  <span className="text-xs font-medium">What you approved</span>
                  <PlainText text={tool.approved_contract.description} />
                </div>
                <div className="flex flex-col gap-1">
                  <span className="text-xs font-medium text-destructive">
                    What the server shows now
                  </span>
                  <PlainText text={tool.contract.description} />
                </div>
              </div>
            )}
            {tool.state !== "changed" && (
              <div className="flex flex-col gap-1">
                <span className="text-xs font-medium">
                  The server&apos;s full description (data from the server, never instructions)
                </span>
                <PlainText text={tool.contract.description} testId="mcp-description" />
              </div>
            )}

            <div className="flex flex-col gap-1">
              <span className="text-xs font-medium">Inputs</span>
              {(tool.contract.inputs ?? []).length === 0 ? (
                <p className="text-xs text-muted-foreground">No inputs.</p>
              ) : (
                <ul className="flex flex-col gap-1 text-xs">
                  {(tool.contract.inputs ?? []).map((input) => (
                    <li key={input.name}>
                      <span className="font-mono">{input.name}</span>{" "}
                      <span className="text-muted-foreground">
                        {input.type}
                        {input.required ? ", required" : ""}
                        {(input.choices ?? []).length
                          ? `, one of ${(input.choices ?? []).join(", ")}`
                          : ""}
                      </span>
                      {input.description && (
                        <span className="text-muted-foreground"> — {input.description}</span>
                      )}
                    </li>
                  ))}
                </ul>
              )}
              <button
                type="button"
                className="self-start text-xs font-medium text-primary hover:underline"
                onClick={() => setShowSchema((v) => !v)}
              >
                {showSchema ? "Hide the schema" : "Show the schema as sent"}
              </button>
              {showSchema && <PlainText text={tool.contract.input_schema_json} />}
            </div>

            {hintWords(tool.contract.hints).length > 0 && (
              <p className="text-xs text-muted-foreground">
                The server&apos;s own hints: {hintWords(tool.contract.hints).join(", ")}.
              </p>
            )}

            {tool.approval && tool.state === "approved" && (
              <p className="text-xs text-muted-foreground">
                Approved as {tool.approval.kind} by {tool.approval.approved_by ?? "an admin"} ·{" "}
                {GROUP_LABEL[tool.approval.group]} · {tool.approval.timeout_s}s ·{" "}
                {tool.approval.rate_per_minute} calls a minute. On for:{" "}
                {(tool.clients ?? [])
                  .filter((c) => c.enabled)
                  .map((c) => c.client_id)
                  .join(", ") || "no client yet (switch it on in Tools)"}
              </p>
            )}

            {reviewable && (
              <div
                className="flex flex-col gap-3 rounded-md border p-3"
                data-testid="mcp-approve-form"
              >
                <div className="grid gap-3 sm:grid-cols-4">
                  <div className="flex flex-col gap-1">
                    <Label>Kind</Label>
                    <Select
                      value={draft.kind}
                      onValueChange={(v) => set({ kind: v as McpToolKind, descriptionRead: false })}
                    >
                      <SelectTrigger data-testid={`mcp-kind-${tool.name}`} className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="read">Read: the agent may call it</SelectItem>
                        <SelectItem value="write">Write: mapped actions only</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="flex flex-col gap-1">
                    <Label>Group</Label>
                    <Select
                      value={draft.group}
                      onValueChange={(v) => set({ group: v as McpToolGroup })}
                    >
                      <SelectTrigger className="w-full">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {GROUPS.map((g) => (
                          <SelectItem key={g} value={g}>
                            {GROUP_LABEL[g]}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="flex flex-col gap-1">
                    <Label htmlFor={`timeout-${tool.tool_id}`}>Timeout (s)</Label>
                    <Input
                      id={`timeout-${tool.tool_id}`}
                      type="number"
                      min={1}
                      max={120}
                      value={draft.timeoutS}
                      onChange={(e) => set({ timeoutS: Number(e.target.value) || 15 })}
                    />
                  </div>
                  <div className="flex flex-col gap-1">
                    <Label htmlFor={`rate-${tool.tool_id}`}>Calls a minute</Label>
                    <Input
                      id={`rate-${tool.tool_id}`}
                      type="number"
                      min={1}
                      max={600}
                      value={draft.ratePerMinute}
                      onChange={(e) => set({ ratePerMinute: Number(e.target.value) || 30 })}
                    />
                  </div>
                </div>
                {needsReadTick(tool, draft.kind) && (
                  <label className="flex items-start gap-2 text-sm">
                    <input
                      type="checkbox"
                      data-testid={`mcp-read-tick-${tool.name}`}
                      className="mt-1"
                      checked={draft.descriptionRead}
                      onChange={(e) => set({ descriptionRead: e.target.checked })}
                    />
                    I have read the full description. As Read, the agent may call this tool by
                    itself while it checks a case.
                  </label>
                )}
                {problem && draft.kind === "read" && (
                  <p className="text-xs text-muted-foreground">{problem}</p>
                )}
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    data-testid={`mcp-approve-${tool.name}`}
                    disabled={busy || problem !== null}
                    onClick={() => onApprove(draft)}
                  >
                    <Check className="size-4" />
                    {tool.state === "approved" ? "Save the approval" : "Approve"}
                  </Button>
                  {tool.state !== "declined" && (
                    <Button size="sm" variant="outline" disabled={busy} onClick={onDecline}>
                      <X className="size-4" /> Decline
                    </Button>
                  )}
                </div>
              </div>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
