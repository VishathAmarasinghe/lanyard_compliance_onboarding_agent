"use client";

// A client's mapped MCP actions (SPEC-32 section 7), inside the Hand-off section. An action is an
// approved **write** tool switched on for this client, when it runs (on Ready, on Needs review,
// when the case closes, or only on request), and where each input comes from: a case field, a
// field read from a document, a fixed value, or nothing. The AI review's suggested mapping and
// trigger arrive pre-filled; the admin adjusts them. No model ever fills these inputs (rule 8).
// The action runs through the outbox and approvals; this form only saves the settings.
import type {
  CaseField,
  ClientSettings,
  McpAction,
  McpActionTrigger,
  McpInputMapping,
  McpInputSource,
  McpTool,
} from "@lanyard/ts-common/contracts";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Plus, Trash2 } from "lucide-react";
import Link from "next/link";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { api } from "@/lib/api/client";

const TRIGGERS: { value: McpActionTrigger; label: string }[] = [
  { value: "ready", label: "When the case is Ready" },
  { value: "needs_review", label: "When the case needs review" },
  { value: "closed", label: "When the case is withdrawn or rejected" },
  { value: "manual", label: "Only when someone runs it" },
];

const CASE_FIELDS: { value: CaseField; label: string }[] = [
  { value: "case_id", label: "Case ID" },
  { value: "candidate_name", label: "Candidate name" },
  { value: "candidate_first_name", label: "Candidate first name" },
  { value: "candidate_email", label: "Candidate email" },
  { value: "role", label: "Role" },
  { value: "start_date", label: "Start date" },
  { value: "end_date", label: "End date" },
  { value: "contract_type", label: "Contract type" },
  { value: "country", label: "Country" },
  { value: "location", label: "Location" },
  { value: "client_name", label: "Client name" },
  { value: "placement_ref", label: "Placement reference" },
];

const SOURCES: { value: McpInputSource; label: string }[] = [
  { value: "case_field", label: "A case field" },
  { value: "document_field", label: "A document field" },
  { value: "fixed", label: "A fixed value" },
  { value: "empty", label: "Leave empty" },
];

interface WriteTool {
  connectionId: string;
  connection: string;
  tool: string;
  summary: string | null;
}

function slug(text: string, taken: ReadonlySet<string>): string {
  const base =
    text
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 50) || "action";
  const start = /^[a-z]/.test(base) ? base : `a-${base}`;
  let candidate = start;
  for (let n = 2; taken.has(candidate); n += 1) candidate = `${start}-${n}`;
  return candidate;
}

function MappingRow({
  name,
  required,
  description,
  mapping,
  onChange,
}: {
  name: string;
  required: boolean;
  description: string | null | undefined;
  mapping: McpInputMapping | undefined;
  onChange: (next: McpInputMapping) => void;
}) {
  const source = mapping?.source ?? "empty";
  return (
    <div className="grid items-start gap-2 sm:grid-cols-[12rem_11rem_1fr]">
      <div className="flex flex-col">
        <span className="font-mono text-xs">
          {name}
          {required ? " *" : ""}
        </span>
        {description && (
          <span className="line-clamp-2 text-[11px] text-muted-foreground">{description}</span>
        )}
      </div>
      <Select
        value={source}
        onValueChange={(v) => {
          const next = v as McpInputSource;
          onChange(
            next === "case_field"
              ? { source: next, field: "case_id", document_field: null, value: null }
              : next === "document_field"
                ? {
                    source: next,
                    field: null,
                    document_field: "police_clearance.issue_date",
                    value: null,
                  }
                : next === "fixed"
                  ? { source: next, field: null, document_field: null, value: "" }
                  : { source: "empty", field: null, document_field: null, value: null },
          );
        }}
      >
        <SelectTrigger className="w-full" data-testid={`mcp-input-source-${name}`}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {SOURCES.map((s) => (
            <SelectItem key={s.value} value={s.value}>
              {s.label}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {source === "case_field" && (
        <Select
          value={mapping?.field ?? "case_id"}
          onValueChange={(v) =>
            onChange({
              source: "case_field",
              field: v as CaseField,
              document_field: null,
              value: null,
            })
          }
        >
          <SelectTrigger className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {CASE_FIELDS.map((f) => (
              <SelectItem key={f.value} value={f.value}>
                {f.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}
      {source === "document_field" && (
        <Input
          className="font-mono text-xs"
          placeholder="police_clearance.issue_date"
          value={mapping?.document_field ?? ""}
          onChange={(e) =>
            onChange({
              source: "document_field",
              field: null,
              document_field: e.target.value.trim(),
              value: null,
            })
          }
        />
      )}
      {source === "fixed" && (
        <Input
          value={String(mapping?.value ?? "")}
          onChange={(e) =>
            onChange({ source: "fixed", field: null, document_field: null, value: e.target.value })
          }
        />
      )}
      {source === "empty" && (
        <span className="text-xs text-muted-foreground">
          {required ? "Required: map it, or the action cannot run." : "Not sent."}
        </span>
      )}
    </div>
  );
}

function ActionEditor({
  action,
  tools,
  detail,
  onChange,
  onRemove,
}: {
  action: McpAction;
  tools: WriteTool[];
  detail: McpTool | undefined;
  onChange: (next: McpAction) => void;
  onRemove: () => void;
}) {
  const known = tools.some((t) => t.connection === action.connection && t.tool === action.tool);
  const inputs = detail?.contract.inputs ?? [];
  return (
    <div
      className="flex flex-col gap-3 rounded-lg border p-3"
      data-testid={`mcp-action-${action.action_id}`}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="flex flex-col gap-1">
          <Label>What it does</Label>
          <Input
            value={action.label}
            data-testid={`mcp-action-label-${action.action_id}`}
            onChange={(e) => onChange({ ...action, label: e.target.value })}
          />
        </div>
        <div className="flex flex-col gap-1">
          <Label>Tool</Label>
          <div className="flex h-9 items-center rounded-md border px-3 font-mono text-xs">
            {action.connection} · {action.tool}
          </div>
        </div>
        <div className="flex flex-col gap-1">
          <Label>When</Label>
          <Select
            value={action.trigger ?? "ready"}
            onValueChange={(v) => onChange({ ...action, trigger: v as McpActionTrigger })}
          >
            <SelectTrigger
              className="w-full"
              data-testid={`mcp-action-trigger-${action.action_id}`}
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {TRIGGERS.map((t) => (
                <SelectItem key={t.value} value={t.value}>
                  {t.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <Label>Approval</Label>
          <Select
            value={action.approval ?? "approval_required"}
            onValueChange={(v) =>
              onChange({ ...action, approval: v as "approval_required" | "automatic" })
            }
          >
            <SelectTrigger className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="approval_required">A person approves each run</SelectItem>
              <SelectItem value="automatic">Runs on its own</SelectItem>
            </SelectContent>
          </Select>
        </div>
      </div>
      {!known && (
        <p className="flex items-center gap-1 text-xs text-amber-700 dark:text-amber-300">
          <AlertTriangle className="size-3" /> This tool is not an approved write tool switched on
          for this client: the action is skipped until it is.
        </p>
      )}
      {inputs.length > 0 && (
        <div className="flex flex-col gap-2">
          <span className="text-xs font-medium">Inputs, filled from the case</span>
          {inputs.map((input) => (
            <MappingRow
              key={input.name}
              name={input.name}
              required={input.required ?? false}
              description={input.description}
              mapping={action.inputs?.[input.name]}
              onChange={(mapping) =>
                onChange({ ...action, inputs: { ...(action.inputs ?? {}), [input.name]: mapping } })
              }
            />
          ))}
        </div>
      )}
      <Button size="sm" variant="ghost" className="self-start" onClick={onRemove}>
        <Trash2 className="size-4" /> Remove this action
      </Button>
    </div>
  );
}

export function McpActionsEditor({
  clientId,
  current,
  onChange,
}: {
  clientId: string;
  current: ClientSettings;
  onChange: (s: ClientSettings) => void;
}) {
  const tools = useQuery({ queryKey: ["admin", "tools"], queryFn: () => api.tools() });
  const actions = current.mcp_actions ?? [];
  const writeTools: WriteTool[] = (tools.data?.servers ?? []).flatMap((server) =>
    (server.tools ?? [])
      .filter(
        (t) =>
          t.state === "approved" &&
          t.kind === "write" &&
          (t.clients ?? []).some((c) => c.client_id === clientId && c.enabled),
      )
      .map((t) => ({
        connectionId: server.connection_id,
        connection: server.name,
        tool: t.name,
        summary: t.summary ?? null,
      })),
  );
  const connectionIds = [
    ...new Set(
      actions
        .map((a) => (tools.data?.servers ?? []).find((s) => s.name === a.connection)?.connection_id)
        .concat(writeTools.map((t) => t.connectionId))
        .filter((id): id is string => Boolean(id)),
    ),
  ];
  const details = useQuery({
    queryKey: ["admin", "mcp", "details", ...connectionIds],
    queryFn: () => Promise.all(connectionIds.map((id) => api.mcpConnection(id))),
    enabled: connectionIds.length > 0,
  });
  const toolDetail = (connection: string, tool: string): McpTool | undefined =>
    details.data?.find((d) => d.name === connection)?.tools?.find((t) => t.name === tool);
  const update = (next: McpAction[]) => onChange({ ...current, mcp_actions: next });
  const add = (choice: WriteTool) => {
    const detail = toolDetail(choice.connection, choice.tool);
    const label = detail?.suggestion?.summary ?? `Run ${choice.tool}`;
    const taken = new Set(actions.map((a) => a.action_id));
    update([
      ...actions,
      {
        action_id: slug(choice.tool, taken),
        label: label.slice(0, 200),
        connection: choice.connection,
        tool: choice.tool,
        trigger: detail?.suggestion?.trigger ?? "ready",
        approval: "approval_required",
        inputs: { ...(detail?.suggestion?.input_mapping ?? {}) },
      },
    ]);
  };
  const unused = writeTools.filter(
    (t) => !actions.some((a) => a.connection === t.connection && a.tool === t.tool),
  );
  return (
    <div className="flex flex-col gap-3" data-testid="mcp-actions">
      <div>
        <h4 className="text-sm font-medium">Client system actions (MCP)</h4>
        <p className="text-xs text-muted-foreground">
          Approved write tools of connected servers, switched on for this client on the{" "}
          <Link href="/admin/tools" className="font-medium text-primary hover:underline">
            Tools page
          </Link>
          . Each input is filled from the case, never by a model; every run goes through the outbox
          and, unless set to run on its own, waits for a person&apos;s approval. A case page can
          also run an action now.
        </p>
      </div>
      {actions.map((action, index) => (
        <ActionEditor
          key={action.action_id}
          action={action}
          tools={writeTools}
          detail={toolDetail(action.connection, action.tool)}
          onChange={(next) => update(actions.map((a, i) => (i === index ? next : a)))}
          onRemove={() => update(actions.filter((_, i) => i !== index))}
        />
      ))}
      {unused.length > 0 ? (
        <Select
          onValueChange={(v) => {
            const choice = unused.find((t) => `${t.connection}/${t.tool}` === v);
            if (choice) add(choice);
          }}
        >
          <SelectTrigger className="w-full sm:w-96" data-testid="mcp-action-add">
            <Plus className="size-4" /> <SelectValue placeholder="Add an MCP action" />
          </SelectTrigger>
          <SelectContent>
            {unused.map((t) => (
              <SelectItem key={`${t.connection}/${t.tool}`} value={`${t.connection}/${t.tool}`}>
                {t.connection} · {t.tool}
                {t.summary ? ` — ${t.summary}` : ""}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : (
        actions.length === 0 && (
          <p className="text-xs text-muted-foreground">
            No write tool is switched on for this client yet.{" "}
            <Link href="/admin/mcp" className="font-medium text-primary hover:underline">
              Connect a server
            </Link>{" "}
            and approve a write tool first.
          </p>
        )
      )}
    </div>
  );
}
