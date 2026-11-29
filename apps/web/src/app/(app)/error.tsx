"use client";

// A page that fails to render shows this inside the shell (sidebar and top bar stay), with a
// retry, instead of Next.js's full-screen "This page couldn't load".
import { AlertTriangle, RotateCw } from "lucide-react";
import Link from "next/link";
import { useEffect } from "react";

import { Button } from "@/components/ui/button";

export default function AppError({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  useEffect(() => {
    console.error("page error", error);
  }, [error]);
  return (
    <div className="mx-auto flex max-w-md flex-col items-center gap-4 py-24 text-center">
      <span className="flex size-12 items-center justify-center rounded-full bg-warning-tint text-warning">
        <AlertTriangle className="size-6" />
      </span>
      <div className="space-y-1">
        <h1 className="text-lg font-semibold">This page hit a problem</h1>
        <p className="text-sm text-muted-foreground">
          Nothing was lost. Try again, or go back to the inbox.
          {error.digest && (
            <span className="mt-2 block font-mono text-xs">Reference: {error.digest}</span>
          )}
        </p>
      </div>
      <div className="flex gap-2">
        <Button onClick={reset}>
          <RotateCw className="size-4" /> Try again
        </Button>
        <Button variant="outline" asChild>
          <Link href="/inbox">Go to the inbox</Link>
        </Button>
      </div>
    </div>
  );
}
