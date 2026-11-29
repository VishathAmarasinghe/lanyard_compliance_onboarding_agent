"use client";

// The case's agent runs and one run's trail (SPEC-33). Live: `agent_run.changed` on the stream
// invalidates both queries (hooks/use-case-stream.ts), and `resync` refetches everything, so a
// gap in the stream is caught up. While a run is running, a slow poll is a second safety net.
import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api/client";

const RUNNING_POLL_MS = 5000;

export function useAgentRuns(caseId: string | null | undefined) {
  return useQuery({
    queryKey: ["agent-runs", caseId],
    queryFn: ({ signal }) => api.agentRuns(caseId ?? "", signal),
    enabled: Boolean(caseId),
    refetchInterval: (query) =>
      query.state.data?.runs.some((r) => r.status === "running") ? RUNNING_POLL_MS : false,
  });
}

export function useAgentRunEvents(runId: string | null | undefined, running: boolean) {
  return useQuery({
    queryKey: ["agent-run-events", runId],
    queryFn: ({ signal }) => api.agentRunEvents(runId ?? "", signal),
    enabled: Boolean(runId),
    refetchInterval: running ? RUNNING_POLL_MS : false,
  });
}
