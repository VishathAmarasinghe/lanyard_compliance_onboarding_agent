"use client";

// Users (SPEC-20 commit 4, R20-2). Role and, for coordinators, the clients they are assigned to
// (`user_client_assignments`): a coordinator sees only those clients' cases, from the next request.
import type { ClientInfo, UserInfo, UserRole } from "@lanyard/ts-common/contracts";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import { FieldProblems } from "@/components/admin/json-editor";
import { ToneBadge } from "@/components/state-badge";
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
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { problemsOf } from "@/lib/admin";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";

const ROLES: { value: UserRole; label: string }[] = [
  { value: "coordinator", label: "Coordinator" },
  { value: "compliance_lead", label: "Compliance lead" },
  { value: "admin", label: "Admin" },
];

function ClientChecks({
  clients,
  value,
  onChange,
}: {
  clients: ClientInfo[];
  value: string[];
  onChange: (next: string[]) => void;
}) {
  return (
    <div className="flex flex-col gap-1" data-testid="user-clients">
      {clients.map((c) => (
        <label key={c.client_id} className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            data-testid={`user-client-${c.client_id}`}
            checked={value.includes(c.client_id)}
            onChange={(e) =>
              onChange(
                e.target.checked ? [...value, c.client_id] : value.filter((v) => v !== c.client_id),
              )
            }
          />
          {c.name}
        </label>
      ))}
    </div>
  );
}

interface Draft {
  email: string;
  display_name: string;
  role: UserRole;
  active: boolean;
  client_ids: string[];
  password: string;
}

function UserSheet({
  user,
  creating,
  clients,
  self,
  onClose,
}: {
  user: UserInfo | null;
  creating: boolean;
  clients: ClientInfo[];
  self: boolean;
  onClose: () => void;
}) {
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState<Draft>({
    email: user?.email ?? "",
    display_name: user?.display_name ?? "",
    role: user?.role ?? "coordinator",
    active: user?.active ?? true,
    client_ids: user?.client_ids ?? [],
    password: "",
  });
  const save = useMutation({
    mutationFn: () => {
      const clientIds = draft.role === "coordinator" ? draft.client_ids : [];
      if (creating) {
        return api.createUser({
          email: draft.email.trim(),
          display_name: draft.display_name.trim(),
          role: draft.role,
          password: draft.password,
          client_ids: clientIds,
        });
      }
      return api.updateUser(user?.user_id ?? "", {
        display_name: draft.display_name.trim(),
        role: draft.role,
        active: draft.active,
        client_ids: clientIds,
      });
    },
    onSuccess: (data) => {
      queryClient.setQueryData(["admin", "users"], data);
      toast.success(creating ? "User created." : "User saved; it applies from their next request.");
      onClose();
    },
  });
  const open = creating || user !== null;
  const ready =
    draft.display_name.trim() !== "" &&
    (!creating || (draft.email.includes("@") && draft.password.length >= 12));
  return (
    <Sheet open={open} onOpenChange={(o) => !o && onClose()}>
      <SheetContent className="w-full sm:max-w-md" data-testid="user-sheet">
        <SheetHeader>
          <SheetTitle>{creating ? "New user" : user?.email}</SheetTitle>
          <SheetDescription>
            Coordinators see only the clients ticked here; leads and admins see every client.
          </SheetDescription>
        </SheetHeader>
        <div className="flex flex-col gap-3 px-4">
          {creating && (
            <div className="flex flex-col gap-1">
              <Label htmlFor="user-email">Email</Label>
              <Input
                id="user-email"
                type="email"
                value={draft.email}
                onChange={(e) => setDraft({ ...draft, email: e.target.value })}
              />
            </div>
          )}
          <div className="flex flex-col gap-1">
            <Label htmlFor="user-name">Display name</Label>
            <Input
              id="user-name"
              value={draft.display_name}
              onChange={(e) => setDraft({ ...draft, display_name: e.target.value })}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label>Role</Label>
            <Select
              value={draft.role}
              disabled={self}
              onValueChange={(v) => setDraft({ ...draft, role: v as UserRole })}
            >
              <SelectTrigger data-testid="user-role">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {ROLES.map((r) => (
                  <SelectItem key={r.value} value={r.value}>
                    {r.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {self && (
              <p className="text-xs text-muted-foreground">You cannot change your own role.</p>
            )}
          </div>
          {creating && (
            <div className="flex flex-col gap-1">
              <Label htmlFor="user-password">First password (12 characters or more)</Label>
              <Input
                id="user-password"
                type="password"
                autoComplete="new-password"
                value={draft.password}
                onChange={(e) => setDraft({ ...draft, password: e.target.value })}
              />
            </div>
          )}
          {!creating && (
            <label className="flex items-center gap-2 text-sm">
              <Switch
                checked={draft.active}
                disabled={self}
                onCheckedChange={(active) => setDraft({ ...draft, active })}
              />
              Active (an inactive user cannot sign in)
            </label>
          )}
          {draft.role === "coordinator" && (
            <div className="flex flex-col gap-1">
              <Label>Assigned clients</Label>
              <ClientChecks
                clients={clients}
                value={draft.client_ids}
                onChange={(client_ids) => setDraft({ ...draft, client_ids })}
              />
            </div>
          )}
          <FieldProblems problems={save.isError ? problemsOf(save.error) : []} />
        </div>
        <SheetFooter>
          <Button
            data-testid="user-save"
            disabled={!ready || save.isPending}
            onClick={() => save.mutate()}
          >
            {creating ? "Create user" : "Save"}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}

export function UsersView({ currentUserId }: { currentUserId: string }) {
  const users = useQuery({ queryKey: ["admin", "users"], queryFn: () => api.users() });
  const clients = useQuery({ queryKey: ["admin", "clients"], queryFn: () => api.clients() });
  const [editing, setEditing] = useState<UserInfo | null>(null);
  const [creating, setCreating] = useState(false);
  const error = users.error ?? clients.error;
  const clientName = (id: string) =>
    clients.data?.items.find((c) => c.client_id === id)?.name ?? id;
  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Users</h1>
          <p className="mt-1 text-sm text-muted-foreground">Roles and client assignments.</p>
        </div>
        <Button data-testid="user-new" onClick={() => setCreating(true)}>
          <Plus /> New user
        </Button>
      </div>
      {error && <p className="text-sm text-destructive">{problemText(error)}</p>}
      {users.isPending && <Skeleton className="h-40 w-full" />}
      {users.data && (
        <div className="rounded-lg border">
          <Table data-testid="users-table">
            <TableHeader>
              <TableRow>
                <TableHead>Name</TableHead>
                <TableHead>Email</TableHead>
                <TableHead>Role</TableHead>
                <TableHead>Clients</TableHead>
                <TableHead>Last sign-in</TableHead>
                <TableHead />
              </TableRow>
            </TableHeader>
            <TableBody>
              {users.data.items.map((u) => (
                <TableRow key={u.user_id} data-testid={`user-${u.email}`}>
                  <TableCell>
                    {u.display_name}
                    {!u.active && (
                      <ToneBadge tone="neutral" className="ml-2">
                        inactive
                      </ToneBadge>
                    )}
                  </TableCell>
                  <TableCell className="text-xs">{u.email}</TableCell>
                  <TableCell>{ROLES.find((r) => r.value === u.role)?.label}</TableCell>
                  <TableCell className="text-xs">
                    {u.role === "coordinator"
                      ? u.client_ids.map(clientName).join(", ") || "none"
                      : "all"}
                  </TableCell>
                  <TableCell className="text-xs">
                    {u.last_login_at ? new Date(u.last_login_at).toLocaleString("en-GB") : "never"}
                  </TableCell>
                  <TableCell>
                    <Button
                      size="sm"
                      variant="outline"
                      data-testid={`user-edit-${u.email}`}
                      onClick={() => setEditing(u)}
                    >
                      Edit
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {(editing || creating) && (
        <UserSheet
          key={editing?.user_id ?? "new"}
          user={editing}
          creating={creating}
          clients={clients.data?.items ?? []}
          self={editing?.user_id === currentUserId}
          onClose={() => {
            setEditing(null);
            setCreating(false);
          }}
        />
      )}
    </section>
  );
}
