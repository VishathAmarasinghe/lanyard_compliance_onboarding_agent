"use client";

// Live updates (SPEC-08 commit 3): one EventSource on /v1/stream. Each `case.changed` refreshes
// the case queries, so the inbox moves without a reload; each `activity.changed` refreshes the
// live activity board (SPEC-29); `case_chat.changed` refreshes the case copilot (SPEC-35);
// `knowledge_chat.changed` refreshes the Test knowledge drawer's
// conversation (SPEC-31); `rule_draft.changed` refreshes a rule draft and its list (SPEC-36); `resync` (the API's listener came back after a gap) refreshes
// everything. EventSource reconnects on its own, honouring `retry:`.
import {
  ActivityChangedSchema,
  AgentRunChangedSchema,
  CaseChangedSchema,
  CaseChatChangedSchema,
  KnowledgeChatChangedSchema,
  RuleDraftChangedSchema,
} from "@lanyard/ts-common/contracts";
import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";

export type StreamStatus = "connecting" | "live" | "offline";

export function useCaseStream(): StreamStatus {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<StreamStatus>("connecting");

  useEffect(() => {
    const source = new EventSource("/v1/stream", { withCredentials: true });
    const refresh = () => {
      void queryClient.invalidateQueries({ queryKey: ["cases"] });
      void queryClient.invalidateQueries({ queryKey: ["activity"] });
      void queryClient.invalidateQueries({ queryKey: ["agent-runs"] });
      void queryClient.invalidateQueries({ queryKey: ["agent-run-events"] });
    };
    source.addEventListener("ready", () => {
      setStatus("live");
      refresh();
    });
    source.addEventListener("case.changed", (event) => {
      const parsed = CaseChangedSchema.safeParse(JSON.parse((event as MessageEvent<string>).data));
      if (!parsed.success) return;
      void queryClient.invalidateQueries({ queryKey: ["cases"] });
      void queryClient.invalidateQueries({ queryKey: ["case", parsed.data.case_id] });
    });
    source.addEventListener("activity.changed", (event) => {
      const parsed = ActivityChangedSchema.safeParse(
        JSON.parse((event as MessageEvent<string>).data),
      );
      if (parsed.success) void queryClient.invalidateQueries({ queryKey: ["activity"] });
    });
    // The knowledge test agent's progress (SPEC-31): sent only to the user who asked.
    source.addEventListener("knowledge_chat.changed", (event) => {
      const parsed = KnowledgeChatChangedSchema.safeParse(
        JSON.parse((event as MessageEvent<string>).data),
      );
      if (parsed.success) {
        void queryClient.invalidateQueries({
          queryKey: ["knowledge-chat", parsed.data.conversation_id],
        });
      }
    });
    // The case copilot (SPEC-35): steps, cards and answers, sent only to the user who asked.
    source.addEventListener("case_chat.changed", (event) => {
      const parsed = CaseChatChangedSchema.safeParse(
        JSON.parse((event as MessageEvent<string>).data),
      );
      if (!parsed.success) return;
      void queryClient.invalidateQueries({
        queryKey: ["case-chat", parsed.data.case_id, parsed.data.conversation_id],
      });
      void queryClient.invalidateQueries({ queryKey: ["case-chats", parsed.data.case_id] });
    });
    // A rule draft's progress (SPEC-36): sent only to the person who asked for it.
    source.addEventListener("rule_draft.changed", (event) => {
      const parsed = RuleDraftChangedSchema.safeParse(
        JSON.parse((event as MessageEvent<string>).data),
      );
      if (!parsed.success) return;
      void queryClient.invalidateQueries({ queryKey: ["rule-draft", parsed.data.draft_id] });
      void queryClient.invalidateQueries({ queryKey: ["rule-drafts", parsed.data.client_id] });
    });
    // The case agent's run trail (SPEC-33): the case's run list and that run's events.
    source.addEventListener("agent_run.changed", (event) => {
      const parsed = AgentRunChangedSchema.safeParse(
        JSON.parse((event as MessageEvent<string>).data),
      );
      if (!parsed.success) return;
      void queryClient.invalidateQueries({ queryKey: ["agent-runs", parsed.data.case_id] });
      void queryClient.invalidateQueries({ queryKey: ["agent-run-events", parsed.data.run_id] });
    });
    source.addEventListener("resync", refresh);
    source.onerror = () =>
      setStatus(source.readyState === EventSource.CLOSED ? "offline" : "connecting");
    return () => source.close();
  }, [queryClient]);

  return status;
}
