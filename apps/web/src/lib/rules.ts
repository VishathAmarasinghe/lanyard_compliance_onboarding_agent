// The Rules page's model (architecture section 2 and §19; SPEC-20, SPEC-31, SPEC-36).
//
// A client's checklist is three layers: the country's legal rules, the agency's standard and the
// client's own items. Each layer is versioned; the version in force on a day is the newest one
// whose effective date has come (a version saved for a later date is scheduled, not in force).
// The same requirement ID in a higher layer replaces the lower item and may only be stricter.
// Everything here is pure, so the page and its tests share one definition of each rule.
import type {
  ContractType,
  Country,
  DocumentType,
  Requirement,
  RuleSet,
} from "@lanyard/ts-common/contracts";

export type LayerName = "country" | "agency" | "client";

export const LAYER_LABEL: Record<LayerName, string> = {
  country: "Country",
  agency: "Agency",
  client: "Client",
};
export const LAYER_TONE = { country: "warning", agency: "info", client: "success" } as const;

export const COUNTRY_NAME: Record<Country, string> = { LK: "Sri Lanka", GB: "United Kingdom" };

export const CONTRACT_TYPES: { value: ContractType; label: string }[] = [
  { value: "contractor", label: "Contractor" },
  { value: "fixed_term", label: "Fixed term" },
  { value: "permanent", label: "Permanent" },
];
export const CONTRACT_LABEL: Record<ContractType, string> = {
  contractor: "Contractor",
  fixed_term: "Fixed term",
  permanent: "Permanent",
};

export const DOCUMENT_LABEL: Record<string, string> = {
  passport: "Passport",
  nic: "National identity card (NIC)",
  brp: "Biometric residence permit",
  share_code_result: "Share code check result",
  right_to_work_evidence: "Right-to-work evidence",
  degree_certificate: "Degree certificate",
  police_clearance: "Police clearance",
  signed_nda: "Signed NDA",
  background_check_consent: "Background check consent",
  bank_details: "Bank details",
  offer_contract: "Signed contract or offer",
  emergency_contact: "Emergency contact",
};
export const DOCUMENT_TYPES = Object.keys(DOCUMENT_LABEL) as DocumentType[];
/** Document types the gate can date (an age limit counts from the issue date). */
export const DATED_TYPES = new Set<string>(["passport", "nic", "police_clearance"]);

export const CHECK_LABEL: Record<string, string> = {
  check_dates: "Dates (issue age and expiry)",
  check_passport_mrz: "Passport machine-readable zone",
  check_university: "University verification",
  compare_fields: "Values match across documents",
  compare_names: "Name matches the placement",
  validate_nic: "NIC number is valid",
};

export const documentLabel = (t: string): string => DOCUMENT_LABEL[t] ?? t.replaceAll("_", " ");
export const checkLabel = (c: string): string => CHECK_LABEL[c] ?? c.replaceAll("_", " ");

/** A label in the middle of a sentence: its first letter lowered, unless it starts with an
 * abbreviation ("NIC number is valid"). */
const sentenceCase = (label: string): string =>
  /^[A-Z]{2}/.test(label) ? label : label.charAt(0).toLowerCase() + label.slice(1);

/** What a requirement asks for, in plain words. */
export function conditionWords(r: Requirement): string[] {
  const c = r.conditions;
  const others = (c?.accepted_types ?? []).filter((t) => t !== r.document_type);
  return [
    others.length ? `or ${others.map(documentLabel).join(" or ")}` : null,
    c?.max_age_days ? `issued in the last ${c.max_age_days} days` : null,
    c?.pending_allowed_until_day ? `may arrive up to day ${c.pending_allowed_until_day}` : null,
    ...(r.required_checks ?? []).map((check) => `check: ${sentenceCase(checkLabel(check))}`),
    r.coordinator_verification ? "a coordinator verifies it" : null,
  ].filter((x): x is string => x !== null);
}

export const appliesTo = (r: Requirement, type: ContractType | "all"): boolean =>
  type === "all" || !(r.contract_types?.length ?? 0) || (r.contract_types ?? []).includes(type);

// ---------------------------------------------------------------------------- versions

/** YYYY-MM-DD today, in the browser's own day. */
export function today(now: Date = new Date()): string {
  const local = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
  return local.toISOString().slice(0, 10);
}

export interface VersionState {
  inForce: RuleSet | undefined;
  /** Saved with a later effective date: newest first. */
  scheduled: RuleSet[];
}

/** The version in force on `day` (the newest version effective by then) and the scheduled ones. */
export function versionState(sets: RuleSet[] | undefined, day: string): VersionState {
  const sorted = [...(sets ?? [])].sort((a, b) => b.version - a.version);
  return {
    inForce: sorted.find((s) => s.effective_date <= day),
    scheduled: sorted.filter((s) => s.effective_date > day),
  };
}

export type VersionStatus = "in_force" | "scheduled" | "replaced";

export function statusOf(set: RuleSet, state: VersionState): VersionStatus {
  if (state.inForce?.version === set.version) return "in_force";
  if (state.scheduled.some((s) => s.version === set.version)) return "scheduled";
  return "replaced";
}

// ---------------------------------------------------------------------------- the checklist

export interface ChecklistRow {
  requirement: Requirement;
  layer: LayerName;
  /** A higher layer replaces this item for this client (shown muted under its own layer). */
  replacedBy?: LayerName;
  /** This item replaces a lower layer's item with the same ID (it may only be stricter). */
  tightens?: LayerName;
}

export interface ChecklistGroup {
  layer: LayerName;
  version: number | undefined;
  effective: string | undefined;
  rows: ChecklistRow[];
}

/** The checklist grouped by layer, country first: what a case opened today must provide. */
export function checklist(
  layers: Partial<Record<LayerName, RuleSet | undefined>>,
): ChecklistGroup[] {
  const order: LayerName[] = ["country", "agency", "client"];
  const owner = new Map<string, LayerName>();
  for (const layer of order) {
    for (const r of layers[layer]?.requirements ?? []) owner.set(r.requirement_id, layer);
  }
  const groups: ChecklistGroup[] = [];
  for (const layer of order) {
    const set = layers[layer];
    if (!(layer in layers)) continue;
    const below = new Set(
      order
        .slice(0, order.indexOf(layer))
        .flatMap((l) => (layers[l]?.requirements ?? []).map((r) => r.requirement_id)),
    );
    groups.push({
      layer,
      version: set?.version,
      effective: set?.effective_date,
      rows: [...(set?.requirements ?? [])]
        .sort((a, b) => a.title.localeCompare(b.title))
        .map((requirement) => {
          const top = owner.get(requirement.requirement_id);
          const lowerLayer = order
            .slice(0, order.indexOf(layer))
            .reverse()
            .find((l) =>
              (layers[l]?.requirements ?? []).some(
                (r) => r.requirement_id === requirement.requirement_id,
              ),
            );
          return {
            requirement,
            layer,
            replacedBy: top !== layer ? top : undefined,
            tightens: below.has(requirement.requirement_id) ? lowerLayer : undefined,
          };
        }),
    });
  }
  return groups;
}

/** How many items apply to each contract type (replaced items not counted). */
export function contractCounts(groups: ChecklistGroup[]): Record<ContractType | "all", number> {
  const rows = groups.flatMap((g) => g.rows).filter((r) => !r.replacedBy);
  const count = (type: ContractType | "all") =>
    rows.filter((r) => appliesTo(r.requirement, type)).length;
  return {
    all: rows.length,
    contractor: count("contractor"),
    fixed_term: count("fixed_term"),
    permanent: count("permanent"),
  };
}

/** True when no item is limited to some contract types (the filter would change nothing). */
export function everyItemAppliesToAll(groups: ChecklistGroup[]): boolean {
  return groups.every((g) => g.rows.every((r) => !(r.requirement.contract_types?.length ?? 0)));
}

// ---------------------------------------------------------------------------- changes

export interface FieldChange {
  field: string;
  before: string;
  after: string;
}

export interface RequirementChange {
  id: string;
  title: string;
  kind: "added" | "removed" | "changed";
  fields: FieldChange[];
}

function describe(r: Requirement): Record<string, string> {
  const c = r.conditions;
  return {
    Title: r.title,
    Document: documentLabel(r.document_type),
    "Also accepted":
      (c?.accepted_types ?? [])
        .filter((t) => t !== r.document_type)
        .map(documentLabel)
        .join(", ") || "—",
    "Contract types": (r.contract_types ?? []).map((t) => CONTRACT_LABEL[t]).join(", ") || "All",
    "Maximum age": c?.max_age_days ? `${c.max_age_days} days` : "No limit",
    "May arrive by": c?.pending_allowed_until_day
      ? `day ${c.pending_allowed_until_day}`
      : "Before the start",
    Checks: (r.required_checks ?? []).map(checkLabel).join(", ") || "—",
    "Coordinator verifies": r.coordinator_verification ? "Yes" : "No",
  };
}

/** What changed between two versions of a layer, requirement by requirement. */
export function changesBetween(
  before: Requirement[] | undefined,
  after: Requirement[],
): RequirementChange[] {
  const old = new Map((before ?? []).map((r) => [r.requirement_id, r]));
  const now = new Map(after.map((r) => [r.requirement_id, r]));
  const out: RequirementChange[] = [];
  for (const r of after) {
    const prior = old.get(r.requirement_id);
    if (!prior) {
      out.push({ id: r.requirement_id, title: r.title, kind: "added", fields: [] });
      continue;
    }
    const a = describe(prior);
    const b = describe(r);
    const fields = Object.keys(b)
      .filter((k) => a[k] !== b[k])
      .map((field) => ({ field, before: a[field] ?? "", after: b[field] ?? "" }));
    if (fields.length) out.push({ id: r.requirement_id, title: r.title, kind: "changed", fields });
  }
  for (const r of before ?? []) {
    if (!now.has(r.requirement_id)) {
      out.push({ id: r.requirement_id, title: r.title, kind: "removed", fields: [] });
    }
  }
  return out;
}

/** "1 added, 2 changed" (or "no change", or "first version"). */
export function changeSummary(before: Requirement[] | undefined, after: Requirement[]): string {
  if (!before) return `first version · ${after.length} item${after.length === 1 ? "" : "s"}`;
  const changes = changesBetween(before, after);
  const parts = (["added", "changed", "removed"] as const)
    .map((kind) => [kind, changes.filter((c) => c.kind === kind).length] as const)
    .filter(([, n]) => n > 0)
    .map(([kind, n]) => `${n} ${kind}`);
  return parts.join(", ") || "no change";
}

/** Whether an edited list differs from the version it started from. */
export function isDirty(base: Requirement[], edited: Requirement[]): boolean {
  return changesBetween(base, edited).length > 0 || base.length !== edited.length;
}

// ---------------------------------------------------------------------------- selection

export type RuleSetKey =
  { kind: "client"; id: string } | { kind: "country"; country: Country } | { kind: "agency" };

/** `client:orbit`, `country:LK`, `agency`: the page's `?set=` value. */
export function keyToParam(key: RuleSetKey): string {
  if (key.kind === "client") return `client:${key.id}`;
  if (key.kind === "country") return `country:${key.country}`;
  return "agency";
}

export function paramToKey(value: string | null): RuleSetKey | null {
  if (!value) return null;
  if (value === "agency") return { kind: "agency" };
  const [kind, rest] = value.split(":", 2);
  if (kind === "client" && rest && /^[a-z][a-z0-9_-]{0,62}$/.test(rest)) {
    return { kind: "client", id: rest };
  }
  if (kind === "country" && (rest === "LK" || rest === "GB"))
    return { kind: "country", country: rest };
  return null;
}

export const sameKey = (a: RuleSetKey | null, b: RuleSetKey | null): boolean =>
  a !== null && b !== null && keyToParam(a) === keyToParam(b);

/** A new requirement ID's prefix for a layer: the client's ID, `agency` or the country. */
export function idPrefix(key: RuleSetKey): string {
  if (key.kind === "client") return key.id.replaceAll("-", "_");
  if (key.kind === "country") return key.country.toLowerCase();
  return "agency";
}
