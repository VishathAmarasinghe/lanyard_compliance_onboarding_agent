"use client";

// Live updates (SPEC-08 commit 3): one EventSource on /v1/stream. Each `case.changed` refreshes
// the case queries, so the inbox moves without a reload; each `activity.changed` refreshes the
// live activity board (SPEC-29); `resync` (the API's listener came back after a gap) refreshes
// everything. EventSource reconnects on its own, honouring `retry:`.
import { ActivityChangedSchema, CaseChangedSchema } from "@lanyard/ts-common/contracts";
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
    source.addEventListener("resync", refresh);
    source.onerror = () =>
      setStatus(source.readyState === EventSource.CLOSED ? "offline" : "connecting");
    return () => source.close();
  }, [queryClient]);

  return status;
}
