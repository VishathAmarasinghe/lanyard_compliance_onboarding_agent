// The Rules page's list of every rule set: the shared layers (each country's legal rules and the
// agency standard) and each client. One list for both, so shared and client rules are read and
// edited the same way. A select replaces it on narrow screens. Rendered by the Rules page's view.
import type { ClientInfo, Country } from "@lanyard/ts-common/contracts";
import { Building2, Globe2, Landmark, Search } from "lucide-react";
import { useState, type ReactNode } from "react";

import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { COUNTRY_NAME, keyToParam, paramToKey, sameKey, type RuleSetKey } from "@/lib/rules";
import { cn } from "@/lib/utils";

const COUNTRIES: Country[] = ["LK", "GB"];

function Item({
  selected,
  icon,
  label,
  hint,
  onClick,
  testId,
}: {
  selected: boolean;
  icon: ReactNode;
  label: string;
  hint?: string;
  onClick: () => void;
  testId?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={selected ? "page" : undefined}
      data-testid={testId}
      className={cn(
        "flex w-full items-center gap-2 rounded-lg px-2.5 py-1.5 text-left text-sm transition-colors",
        selected ? "bg-primary/10 font-medium text-primary" : "hover:bg-muted",
      )}
    >
      <span className="text-muted-foreground [&_svg]:size-4">{icon}</span>
      <span className="min-w-0 flex-1 truncate">{label}</span>
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
    </button>
  );
}

export function RuleSetNav({
  clients,
  selected,
  onSelect,
}: {
  clients: ClientInfo[];
  selected: RuleSetKey | null;
  onSelect: (key: RuleSetKey) => void;
}) {
  const [filter, setFilter] = useState("");
  const shown = clients.filter((c) => c.name.toLowerCase().includes(filter.trim().toLowerCase()));
  // Two clients with one name are told apart by their IDs.
  const repeated = new Set(
    clients.map((c) => c.name).filter((name, i, all) => all.indexOf(name) !== i),
  );
  return (
    <>
      <div className="md:hidden">
        <Select
          value={selected ? keyToParam(selected) : undefined}
          onValueChange={(v) => {
            const key = paramToKey(v);
            if (key) onSelect(key);
          }}
        >
          <SelectTrigger className="w-full" data-testid="rules-set-select">
            <SelectValue placeholder="Choose rules" />
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              <SelectLabel>Clients</SelectLabel>
              {clients.map((c) => (
                <SelectItem key={c.client_id} value={`client:${c.client_id}`}>
                  {repeated.has(c.name) ? `${c.name} (${c.client_id})` : c.name}
                </SelectItem>
              ))}
            </SelectGroup>
            <SelectGroup>
              <SelectLabel>Shared layers</SelectLabel>
              {COUNTRIES.map((c) => (
                <SelectItem key={c} value={`country:${c}`}>
                  {COUNTRY_NAME[c]} legal rules
                </SelectItem>
              ))}
              <SelectItem value="agency">Agency standard</SelectItem>
            </SelectGroup>
          </SelectContent>
        </Select>
      </div>
      <nav className="hidden flex-col gap-4 md:flex" aria-label="Rule sets" data-testid="rules-nav">
        <div className="flex flex-col gap-0.5">
          <p className="px-2.5 pb-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Clients
          </p>
          {clients.length > 8 && (
            <div className="relative mb-1">
              <Search className="absolute top-2 left-2 size-3.5 text-muted-foreground" />
              <Input
                className="h-8 pl-7 text-sm"
                placeholder="Find a client"
                value={filter}
                onChange={(e) => setFilter(e.target.value)}
              />
            </div>
          )}
          {clients.length === 0 && (
            <p className="px-2.5 text-xs text-muted-foreground">No clients yet.</p>
          )}
          {shown.map((c) => (
            <Item
              key={c.client_id}
              testId={`rules-nav-client-${c.client_id}`}
              selected={sameKey(selected, { kind: "client", id: c.client_id })}
              icon={<Building2 />}
              label={repeated.has(c.name) ? `${c.name} (${c.client_id})` : c.name}
              hint={c.country}
              onClick={() => onSelect({ kind: "client", id: c.client_id })}
            />
          ))}
        </div>
        <div className="flex flex-col gap-0.5">
          <p className="px-2.5 pb-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">
            Shared layers
          </p>
          {COUNTRIES.map((country) => (
            <Item
              key={country}
              testId={`rules-nav-country-${country}`}
              selected={sameKey(selected, { kind: "country", country })}
              icon={<Globe2 />}
              label={`${COUNTRY_NAME[country]} legal rules`}
              onClick={() => onSelect({ kind: "country", country })}
            />
          ))}
          <Item
            testId="rules-nav-agency"
            selected={sameKey(selected, { kind: "agency" })}
            icon={<Landmark />}
            label="Agency standard"
            onClick={() => onSelect({ kind: "agency" })}
          />
        </div>
      </nav>
    </>
  );
}
