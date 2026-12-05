"use client";

// Rules (SPEC-20, SPEC-31, SPEC-36; architecture sections 2 and 19), redesigned 2026-12-04.
//
// One workspace: on the left every rule set (each client, each country's legal rules, the agency
// standard); on the right the selected one, with what is in force today, its checklist, its
// changes over time and, for a client, its drafts from policy. A client's checklist is the three
// layers merged as a case opened today sees them; the same requirement ID in a higher layer
// replaces the lower item and may only be stricter. Editing happens in place with a save bar;
// leaving with unsaved changes asks first. Drafting from policy runs in a dialog and is reviewed
// in a side panel; "Use this draft" opens it in the editor, and saving it is the approval.
//
// URL: `?set=client:<id>|country:<LK|GB>|agency&tab=checklist|history|drafts&draft=<id>`; the
// older `?client=<id>&draft=<id>` (the Knowledge page's link) still opens a client's draft.
import type {
  ClientInfo,
  Country,
  Requirement,
  RuleSet,
  RuleSetProvenance,
} from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarClock, HelpCircle, Pencil, Sparkles } from "lucide-react";
import { usePathname, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";

import { PageHeader } from "@/components/common/page-header";
import { ToneBadge } from "@/components/state-badge";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { problemsOf } from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import {
  COUNTRY_NAME,
  checklist,
  idPrefix,
  keyToParam,
  paramToKey,
  today,
  versionState,
  type LayerName,
  type RuleSetKey,
  type VersionState,
} from "@/lib/rules";

import { ChecklistView } from "./checklist-view";
import { DraftDialog } from "./draft-dialog";
import { DraftReviewSheet } from "./draft-review";
import { DraftsTab, currentDraft, useRuleDrafts } from "./drafts-tab";
import { HistoryView } from "./history-view";
import { LayerEditor, type FromDraft, type InheritedLayer } from "./layer-editor";
import { RuleSetNav } from "./rule-set-nav";

type Tab = "checklist" | "history" | "drafts";

function useChecks(): string[] {
  const tools = useQuery({ queryKey: ["admin", "tools"], queryFn: () => api.tools() });
  return (tools.data?.items ?? [])
    .map((t) => t.name)
    .filter((n) => /^(check|validate|compare|verify)_/.test(n))
    .sort();
}

function useHistory(layer: LayerName, scope: string, country: Country | null, enabled = true) {
  return useQuery({
    queryKey: ["admin", "rules-history", layer, scope, country],
    queryFn: () =>
      api.ruleHistory({ layer, scope, ...(layer === "country" && country ? { country } : {}) }),
    enabled,
  });
}

interface RuleSetData {
  loading: boolean;
  error: unknown;
  title: string;
  subtitle: string;
  editLayer: LayerName;
  /** Every version of the layer this page edits. */
  own: RuleSet[];
  ownState: VersionState;
  /** The layers in force today, as a case opened today combines them. */
  layers: Partial<Record<LayerName, RuleSet | undefined>>;
  titles: Record<LayerName, string>;
  provenance: RuleSetProvenance[];
}

function useRuleSet(key: RuleSetKey, client: ClientInfo | undefined): RuleSetData {
  const day = today();
  const country: Country | null =
    key.kind === "country" ? key.country : key.kind === "client" ? (client?.country ?? null) : null;
  const agency = useHistory("agency", "shared", null, key.kind !== "country");
  const countryHistory = useHistory(
    "country",
    "shared",
    country,
    country !== null && key.kind !== "agency",
  );
  const own = useHistory(
    "client",
    key.kind === "client" ? key.id : "",
    null,
    key.kind === "client",
  );
  const rules = useQuery({
    queryKey: ["admin", "rules", key.kind === "client" ? key.id : ""],
    queryFn: () => api.clientRules(key.kind === "client" ? key.id : ""),
    enabled: key.kind === "client",
  });
  const agencyState = versionState(agency.data?.items, day);
  const countryState = versionState(countryHistory.data?.items, day);
  const clientState = versionState(own.data?.items, day);
  const countryName = country ? COUNTRY_NAME[country] : "Country";
  const titles: Record<LayerName, string> = {
    country: `${countryName} legal rules`,
    agency: "Agency standard",
    client: client?.name ?? (key.kind === "client" ? key.id : "Client"),
  };
  if (key.kind === "client") {
    return {
      loading: !agency.data || !own.data || (country !== null && !countryHistory.data),
      error: agency.error ?? own.error ?? countryHistory.error ?? rules.error,
      title: titles.client,
      subtitle: `Client in ${countryName}. Its checklist is ${countryName}'s legal rules, the agency standard and its own items.`,
      editLayer: "client",
      own: own.data?.items ?? [],
      ownState: clientState,
      layers: {
        country: countryState.inForce,
        agency: agencyState.inForce,
        client: clientState.inForce,
      },
      titles,
      provenance: rules.data?.provenance ?? [],
    };
  }
  if (key.kind === "country") {
    return {
      loading: !countryHistory.data,
      error: countryHistory.error,
      title: titles.country,
      subtitle: `What the law in ${countryName} requires. Applies to every client placing people in ${countryName}; a client can add to it, never weaken it.`,
      editLayer: "country",
      own: countryHistory.data?.items ?? [],
      ownState: countryState,
      layers: { country: countryState.inForce },
      titles,
      provenance: [],
    };
  }
  return {
    loading: !agency.data,
    error: agency.error,
    title: titles.agency,
    subtitle:
      "The agency's own standard. Applies to every client in every country; a client can add to it, never weaken it.",
    editLayer: "agency",
    own: agency.data?.items ?? [],
    ownState: agencyState,
    layers: { agency: agencyState.inForce },
    titles,
    provenance: [],
  };
}

function HowRulesWork() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="ghost" size="sm" onClick={() => setOpen(true)} data-testid="rules-help">
        <HelpCircle /> How rules work
      </Button>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-lg" data-testid="rules-explanation">
          <DialogHeader>
            <DialogTitle>How rules work</DialogTitle>
            <DialogDescription>
              What a candidate must provide, and where it comes from.
            </DialogDescription>
          </DialogHeader>
          <ul className="flex flex-col gap-3 text-sm">
            <li>
              <strong>Three layers.</strong> A client&apos;s checklist is its country&apos;s legal
              rules, the agency standard, and the client&apos;s own items, in that order.
            </li>
            <li>
              <strong>Add, never weaken.</strong> A client adds items. To ask more of an inherited
              item (a shorter age limit, only a passport), it makes that item stricter under the
              same ID; saving refuses anything looser.
            </li>
            <li>
              <strong>Versions.</strong> Each save is a new version with the date it applies from. A
              case keeps the versions it started with, so rules never change under a running case.
            </li>
            <li>
              <strong>Contract types.</strong> An item can apply to some contract types only; the
              checklist shows how many items each type of placement needs.
            </li>
            <li>
              <strong>Drafts from policy.</strong> An agent can read a client&apos;s policy and
              draft its rules, each with the clause it rests on. You review and save the draft;
              nothing applies before that.
            </li>
          </ul>
        </DialogContent>
      </Dialog>
    </>
  );
}

function InForce({ data, keyKind }: { data: RuleSetData; keyKind: RuleSetKey["kind"] }) {
  const parts: { label: string; set: RuleSet | undefined }[] =
    keyKind === "client"
      ? [
          { label: data.titles.country, set: data.layers.country },
          { label: "Agency", set: data.layers.agency },
          { label: data.titles.client, set: data.layers.client },
        ]
      : [{ label: data.title, set: data.ownState.inForce }];
  const scheduled = data.ownState.scheduled.at(-1);
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs" data-testid="rules-in-force">
      <span className="text-muted-foreground">In force today:</span>
      {parts.map((p, i) => {
        // A client with no items of its own is normal (it uses the shared layers as they are);
        // a missing shared layer is not.
        const ownLayer = keyKind === "client" && i === parts.length - 1;
        return (
          <ToneBadge key={p.label} tone={p.set || ownLayer ? "neutral" : "warning"}>
            {p.label} {p.set ? `v${p.set.version}` : ownLayer ? "· no items of its own" : "· none"}
          </ToneBadge>
        );
      })}
      {scheduled && (
        <ToneBadge tone="info">
          <CalendarClock className="size-3" /> v{scheduled.version} starts{" "}
          {scheduled.effective_date}
        </ToneBadge>
      )}
    </div>
  );
}

function RuleSetDetail({
  ruleKey,
  client,
  tab,
  draftId,
  onTab,
  onDraft,
  onDirtyChange,
  guard,
}: {
  ruleKey: RuleSetKey;
  client: ClientInfo | undefined;
  tab: Tab;
  draftId: string | null;
  onTab: (tab: Tab) => void;
  onDraft: (draftId: string | null) => void;
  onDirtyChange: (dirty: boolean) => void;
  guard: (action: () => void) => void;
}) {
  const queryClient = useQueryClient();
  const checks = useChecks();
  const data = useRuleSet(ruleKey, client);
  const clientId = ruleKey.kind === "client" ? ruleKey.id : null;
  const drafts = useRuleDrafts(clientId);
  const [editing, setEditing] = useState<{ initial?: Requirement[]; fromDraft?: FromDraft } | null>(
    null,
  );
  const [drafting, setDrafting] = useState(false);
  const newest = [...data.own].sort((a, b) => b.version - a.version)[0];
  const base = newest?.requirements ?? [];
  const baseLabel = newest
    ? `version ${newest.version}${newest.version === data.ownState.inForce?.version ? " (in force)" : ` (starts ${newest.effective_date})`}`
    : "an empty list";
  const groups = useMemo(() => checklist(data.layers), [data.layers]);
  const inherited: InheritedLayer[] =
    ruleKey.kind === "client"
      ? [
          {
            layer: "country" as const,
            title: data.titles.country,
            requirements: data.layers.country?.requirements ?? [],
          },
          {
            layer: "agency" as const,
            title: data.titles.agency,
            requirements: data.layers.agency?.requirements ?? [],
          },
        ].filter((l) => l.requirements.length > 0)
      : [];

  const closeEditor = useCallback(() => {
    setEditing(null);
    onDirtyChange(false);
  }, [onDirtyChange]);

  const save = useMutation({
    mutationFn: async (args: { requirements: Requirement[]; effective: string }) => {
      if (ruleKey.kind === "client") {
        return api.saveClientRules(ruleKey.id, {
          effective_date: args.effective,
          requirements: args.requirements,
          source_draft_id: editing?.fromDraft?.id ?? null,
        });
      }
      return api.saveSharedRules({
        layer: ruleKey.kind,
        country: ruleKey.kind === "country" ? ruleKey.country : null,
        effective_date: args.effective,
        requirements: args.requirements,
      });
    },
    onSuccess: async () => {
      const fromDraft = editing?.fromDraft;
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["admin", "rules-history"] }),
        queryClient.invalidateQueries({ queryKey: ["admin", "rules"] }),
        fromDraft
          ? queryClient.invalidateQueries({ queryKey: ["rule-drafts", clientId] })
          : Promise.resolve(),
      ]);
      toast.success(
        fromDraft
          ? "Saved, and the draft is approved. Running cases keep their version."
          : "Saved as a new version. Running cases keep the version they started with.",
      );
      closeEditor();
      onTab("checklist");
    },
  });

  const startEdit = (initial?: Requirement[], fromDraft?: FromDraft) => {
    save.reset();
    setEditing({ initial, fromDraft });
    onTab("checklist");
  };

  if (data.error) return <p className="text-sm text-destructive">{problemText(data.error)}</p>;
  if (data.loading) return <Skeleton className="h-96 w-full" />;
  const current = currentDraft(drafts.data?.items ?? []);
  // The draft worth reviewing and any still being made (superseded ones are not counted).
  const draftCount = (drafts.data?.items ?? []).filter(
    (d) => d.draft_id === current || d.status === "drafting",
  ).length;

  return (
    <div className="flex min-w-0 flex-col gap-4">
      <header className="flex flex-col gap-3 rounded-xl border bg-card px-5 py-4">
        <div className="flex flex-wrap items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-lg font-semibold" data-testid="rules-title">
              {data.title}
            </h2>
            <p className="text-sm text-muted-foreground">{data.subtitle}</p>
          </div>
          {!editing && (
            <div className="flex flex-wrap gap-2">
              {ruleKey.kind === "client" && (
                <Button
                  variant="outline"
                  onClick={() => setDrafting(true)}
                  data-testid="draft-from-policies"
                >
                  <Sparkles /> Draft from policy
                </Button>
              )}
              <Button onClick={() => startEdit()} data-testid="rules-edit">
                <Pencil /> {ruleKey.kind === "client" ? "Edit client rules" : "Edit"}
              </Button>
            </div>
          )}
        </div>
        <InForce data={data} keyKind={ruleKey.kind} />
        {ruleKey.kind === "client" && current && !editing && tab !== "drafts" && (
          <button
            type="button"
            onClick={() => onDraft(current)}
            className="flex items-center gap-2 rounded-lg border border-primary/30 bg-primary/5 px-3 py-2 text-left text-sm hover:bg-primary/10"
            data-testid="draft-ready-banner"
          >
            <Sparkles className="size-4 text-primary" />A draft from policy is ready to review.
            <span className="ml-auto text-primary">Review it</span>
          </button>
        )}
      </header>

      {editing ? (
        <LayerEditor
          key={editing.fromDraft?.id ?? "edit"}
          layer={data.editLayer}
          title={data.title}
          prefix={idPrefix(ruleKey)}
          checks={checks}
          base={base}
          baseLabel={baseLabel}
          initial={editing.initial}
          fromDraft={editing.fromDraft ?? null}
          inherited={inherited}
          saving={save.isPending}
          problems={save.isError ? problemsOf(save.error) : []}
          onSave={(requirements, effective) => save.mutate({ requirements, effective })}
          onCancel={() => guard(closeEditor)}
          onDirtyChange={onDirtyChange}
          onViewDraft={(id) => onDraft(id)}
        />
      ) : (
        <Tabs value={tab} onValueChange={(v) => onTab(v as Tab)}>
          <TabsList>
            <TabsTrigger value="checklist" data-testid="tab-checklist">
              {ruleKey.kind === "client" ? "Checklist" : "Items"}
            </TabsTrigger>
            <TabsTrigger value="history" data-testid="tab-history">
              Changes over time
            </TabsTrigger>
            {ruleKey.kind === "client" && (
              <TabsTrigger value="drafts" data-testid="tab-drafts">
                Drafts{draftCount ? ` (${draftCount})` : ""}
              </TabsTrigger>
            )}
          </TabsList>
          <TabsContent value="checklist" className="pt-3">
            <ChecklistView
              groups={groups}
              titles={data.titles}
              notes={ruleKey.kind === "client" ? { client: "its own items" } : {}}
            />
          </TabsContent>
          <TabsContent value="history" className="pt-3">
            <HistoryView sets={data.own} state={data.ownState} provenance={data.provenance} />
          </TabsContent>
          {ruleKey.kind === "client" && (
            <TabsContent value="drafts" className="pt-3">
              <DraftsTab
                clientId={ruleKey.id}
                onStart={() => setDrafting(true)}
                onReview={(id) => onDraft(id)}
              />
            </TabsContent>
          )}
        </Tabs>
      )}

      {ruleKey.kind === "client" && (
        <>
          <DraftDialog
            clientId={ruleKey.id}
            clientName={data.title}
            open={drafting}
            onOpenChange={setDrafting}
            onReview={(id) => {
              setDrafting(false);
              onDraft(id);
            }}
          />
          <DraftReviewSheet
            draftId={draftId}
            clientLatest={base}
            canUse={!editing}
            onClose={() => onDraft(null)}
            onUse={(requirements, id, label) => {
              onDraft(null);
              startEdit(requirements, { id, label });
            }}
          />
        </>
      )}
    </div>
  );
}

export function RulesView() {
  const clients = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const params = useSearchParams();
  const pathname = usePathname();
  const items = useMemo(() => clients.data?.items ?? [], [clients.data]);
  const setParam = params.get("set");
  const legacyClient = params.get("client");
  const loaded = clients.data !== undefined;
  const selected = useMemo<RuleSetKey | null>(
    () =>
      paramToKey(setParam) ??
      (legacyClient ? paramToKey(`client:${legacyClient}`) : null) ??
      (items[0] ? { kind: "client", id: items[0].client_id } : loaded ? { kind: "agency" } : null),
    [setParam, legacyClient, items, loaded],
  );
  const tabParam = params.get("tab");
  const tab: Tab = tabParam === "history" || tabParam === "drafts" ? tabParam : "checklist";
  const draftId = params.get("draft");

  const [dirty, setDirty] = useState(false);
  const [pending, setPending] = useState<(() => void) | null>(null);
  const guard = useCallback(
    (action: () => void) => (dirty ? setPending(() => action) : action()),
    [dirty],
  );
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  const go = useCallback(
    (next: { key?: RuleSetKey; tab?: Tab; draft?: string | null }) => {
      // Built from the URL as it is now, not from this render's values: two updates in one
      // click (close the draft, then show the checklist) must not undo each other.
      const now = new URLSearchParams(window.location.search);
      const query = new URLSearchParams();
      const key = next.key ?? paramToKey(now.get("set")) ?? selected;
      if (key) query.set("set", keyToParam(key));
      const t = next.tab ?? (next.key ? "checklist" : (now.get("tab") ?? "checklist"));
      if (t !== "checklist") query.set("tab", t);
      const d = next.draft === undefined ? (next.key ? null : now.get("draft")) : next.draft;
      if (d) query.set("draft", d);
      // A shallow URL update (Next.js keeps useSearchParams in step with the history API):
      // switching rule sets or tabs is instant, with no server round trip.
      window.history.replaceState(null, "", `${pathname}?${query}`);
    },
    [selected, pathname],
  );

  const client =
    selected?.kind === "client" ? items.find((c) => c.client_id === selected.id) : undefined;

  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Rules"
        description="What each candidate must provide, where each item comes from, and since when."
        actions={<HowRulesWork />}
      />
      {clients.isError && <p className="text-sm text-destructive">{problemText(clients.error)}</p>}
      <div className="grid gap-4 md:grid-cols-[15rem_minmax(0,1fr)]">
        <aside className="md:sticky md:top-4 md:self-start">
          {clients.data ? (
            <RuleSetNav
              clients={items}
              selected={selected}
              onSelect={(key) => guard(() => go({ key }))}
            />
          ) : (
            <Skeleton className="h-64 w-full" />
          )}
        </aside>
        {selected && (selected.kind !== "client" || client || clients.data) ? (
          selected.kind === "client" && clients.data && !client ? (
            <p className="text-sm text-muted-foreground">No such client.</p>
          ) : (
            <RuleSetDetail
              key={keyToParam(selected)}
              ruleKey={selected}
              client={client}
              tab={tab}
              draftId={draftId}
              onTab={(t) => go({ tab: t })}
              onDraft={(d) => go({ draft: d })}
              onDirtyChange={setDirty}
              guard={guard}
            />
          )
        ) : (
          <Skeleton className="h-96 w-full" />
        )}
      </div>
      <AlertDialog open={pending !== null} onOpenChange={(open) => !open && setPending(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Discard your changes?</AlertDialogTitle>
            <AlertDialogDescription>
              The new version is not saved. Leaving now throws away what you changed.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Keep editing</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              data-testid="discard-changes"
              onClick={() => {
                const action = pending;
                setPending(null);
                setDirty(false);
                action?.();
              }}
            >
              Discard changes
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </section>
  );
}
