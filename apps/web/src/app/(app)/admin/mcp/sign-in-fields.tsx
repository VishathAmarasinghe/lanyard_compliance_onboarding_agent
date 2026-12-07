"use client";

// The sign-in part of the Add server and Edit sign-in forms (SPEC-32 section 1). Secrets typed
// here are sent once, sealed by the API and never shown again; on an edit, an empty secret field
// keeps the stored one.
import type { McpAuthKind } from "@lanyard/ts-common/contracts";
import { Plus, Trash2 } from "lucide-react";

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
import { AUTH_KINDS, type SignInForm } from "@/lib/mcp";

export function SignInFields({
  form,
  onChange,
  editing = false,
  secretSetAt,
}: {
  form: SignInForm;
  onChange: (next: SignInForm) => void;
  editing?: boolean;
  /** When a secret is stored already: the fields may stay empty to keep it. */
  secretSetAt?: string | null;
}) {
  const set = (patch: Partial<SignInForm>) => onChange({ ...form, ...patch });
  const keep = editing && secretSetAt ? "Leave empty to keep the stored one" : undefined;
  const kind = AUTH_KINDS.find((k) => k.kind === form.kind);
  return (
    <div className="flex flex-col gap-3" data-testid="mcp-sign-in">
      <div className="flex flex-col gap-1">
        <Label htmlFor="mcp-auth-kind">Sign-in</Label>
        <Select value={form.kind} onValueChange={(value) => set({ kind: value as McpAuthKind })}>
          <SelectTrigger id="mcp-auth-kind" data-testid="mcp-auth-kind" className="w-full">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {AUTH_KINDS.map((k) => (
              <SelectItem key={k.kind} value={k.kind}>
                {k.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {kind && <p className="text-xs text-muted-foreground">{kind.hint}</p>}
      </div>

      {form.kind === "bearer" && (
        <div className="flex flex-col gap-1">
          <Label htmlFor="mcp-token">Token</Label>
          <Input
            id="mcp-token"
            data-testid="mcp-token"
            type="password"
            autoComplete="off"
            placeholder={keep ?? "Paste the token"}
            value={form.token}
            onChange={(e) => set({ token: e.target.value })}
          />
        </div>
      )}

      {form.kind === "api_key" && (
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-key-header">Header</Label>
            <Input
              id="mcp-key-header"
              value={form.header}
              onChange={(e) => set({ header: e.target.value })}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-key-prefix">Prefix (optional)</Label>
            <Input
              id="mcp-key-prefix"
              placeholder="Token "
              value={form.prefix}
              onChange={(e) => set({ prefix: e.target.value })}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-key-value">Key</Label>
            <Input
              id="mcp-key-value"
              data-testid="mcp-key-value"
              type="password"
              autoComplete="off"
              placeholder={keep ?? "Paste the key"}
              value={form.value}
              onChange={(e) => set({ value: e.target.value })}
            />
          </div>
        </div>
      )}

      {form.kind === "headers" && (
        <div className="flex flex-col gap-2">
          {form.headers.map((header, index) => (
            <div key={index} className="flex items-end gap-2">
              <div className="flex flex-1 flex-col gap-1">
                <Label htmlFor={`mcp-header-name-${index}`}>Header</Label>
                <Input
                  id={`mcp-header-name-${index}`}
                  placeholder="X-Tenant"
                  value={header.name}
                  onChange={(e) =>
                    set({
                      headers: form.headers.map((h, i) =>
                        i === index ? { ...h, name: e.target.value } : h,
                      ),
                    })
                  }
                />
              </div>
              <div className="flex flex-1 flex-col gap-1">
                <Label htmlFor={`mcp-header-value-${index}`}>Value</Label>
                <Input
                  id={`mcp-header-value-${index}`}
                  type="password"
                  autoComplete="off"
                  placeholder={keep ?? "Value"}
                  value={header.value}
                  onChange={(e) =>
                    set({
                      headers: form.headers.map((h, i) =>
                        i === index ? { ...h, value: e.target.value } : h,
                      ),
                    })
                  }
                />
              </div>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label="Remove this header"
                disabled={form.headers.length === 1}
                onClick={() => set({ headers: form.headers.filter((_, i) => i !== index) })}
              >
                <Trash2 className="size-4" />
              </Button>
            </div>
          ))}
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="self-start"
            disabled={form.headers.length >= 20}
            onClick={() => set({ headers: [...form.headers, { name: "", value: "" }] })}
          >
            <Plus className="size-4" /> Add a header
          </Button>
          <p className="text-xs text-muted-foreground">
            Host, Cookie, proxy and connection headers cannot be set.
          </p>
        </div>
      )}

      {form.kind === "oauth" && (
        <div className="grid gap-3 sm:grid-cols-3">
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-client-id">Client ID (optional)</Label>
            <Input
              id="mcp-client-id"
              placeholder="Registered automatically when empty"
              value={form.clientId}
              onChange={(e) => set({ clientId: e.target.value })}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-client-secret">Client secret (optional)</Label>
            <Input
              id="mcp-client-secret"
              type="password"
              autoComplete="off"
              placeholder={keep ?? "Only with a client ID"}
              value={form.clientSecret}
              onChange={(e) => set({ clientSecret: e.target.value })}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor="mcp-scopes">Scopes (optional)</Label>
            <Input
              id="mcp-scopes"
              placeholder="What the server asks for"
              value={form.scopes}
              onChange={(e) => set({ scopes: e.target.value })}
            />
          </div>
        </div>
      )}

      {form.kind === "secret_ref" && (
        <div className="flex flex-col gap-1">
          <Label htmlFor="mcp-reference">Secret reference</Label>
          <Input
            id="mcp-reference"
            placeholder="secret://orbit-mcp"
            value={form.reference}
            onChange={(e) => set({ reference: e.target.value })}
          />
        </div>
      )}
    </div>
  );
}
