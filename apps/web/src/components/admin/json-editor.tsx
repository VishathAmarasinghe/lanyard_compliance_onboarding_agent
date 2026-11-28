"use client";

// A plain JSON editor for the admin screens (SPEC-20: "Build simply"). It parses on every change
// and reports the first syntax error; the API validates the content against the contracts and
// names the field and rule that failed.
import { useState } from "react";

import { Textarea } from "@/components/ui/textarea";

export function parseJson(text: string): { value: unknown; error: string | null } {
  try {
    return { value: JSON.parse(text) as unknown, error: null };
  } catch (error) {
    return { value: null, error: error instanceof Error ? error.message : "Not valid JSON" };
  }
}

export function JsonEditor({
  initial,
  onChange,
  testId,
  rows = 24,
}: {
  initial: unknown;
  onChange: (value: unknown, error: string | null) => void;
  testId?: string;
  rows?: number;
}) {
  const [text, setText] = useState(() => JSON.stringify(initial, null, 2));
  const [error, setError] = useState<string | null>(null);
  return (
    <div className="flex flex-col gap-1">
      <Textarea
        data-testid={testId}
        spellCheck={false}
        rows={rows}
        className="font-mono text-xs"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          const parsed = parseJson(e.target.value);
          setError(parsed.error);
          onChange(parsed.value, parsed.error);
        }}
      />
      {error && <p className="text-xs text-destructive">{error}</p>}
    </div>
  );
}

/** The API's field problems as a list, so a failed save says exactly what to fix. */
export function FieldProblems({ problems }: { problems: { path: string; message: string }[] }) {
  if (problems.length === 0) return null;
  return (
    <ul
      className="list-disc rounded-md border border-destructive/40 bg-destructive/5 py-2 pr-3 pl-7 text-xs text-destructive"
      data-testid="field-problems"
    >
      {problems.map((p, i) => (
        <li key={i}>
          <span className="font-mono">{p.path}</span>: {p.message}
        </li>
      ))}
    </ul>
  );
}
