// Mask personal data at the source (RULES rule 12). The same rules as the Python platform
// (packages/py-common/src/py_common/masking.py), so a NIC, passport number, bank account, date of
// birth, email address or phone number never reaches an API log line. The collector redaction in
// SPEC-21 is the second layer, not the first.

export const REDACTED = "[REDACTED]";

const BIRTH_YEAR = String.raw`(?:19\d{2}|200\d|201[0-2])`;
const MONTHS = String.raw`(?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|SEPT|OCT|NOV|DEC)[A-Z]*`;

type Replacement = string | ((match: string, ...groups: string[]) => string);

// Order matters: the most specific patterns run first.
const PATTERNS: ReadonlyArray<readonly [RegExp, Replacement]> = [
  // Email: keep the domain, which helps debugging and is not personal.
  [/[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)/g, (_m, domain) => `***@${domain}`],
  // International phone numbers (+94 77 123 4567, +44 7700 900101).
  [/(?<![\w+])\+\d{1,3}(?:[\s-]?\d){7,14}(?!\w)/g, "[PHONE]"],
  // Sri Lankan NIC, old format: 9 digits and V or X.
  [/(?<!\w)\d{9}[VvXx](?!\w)/g, "[NIC]"],
  // Dates of birth: 1991-04-17, 17/04/1991, 17.04.1991, 17 APR 1991.
  [new RegExp(String.raw`(?<!\d)${BIRTH_YEAR}[-/.]\d{1,2}[-/.]\d{1,2}(?!\d)`, "g"), "[DOB]"],
  [new RegExp(String.raw`(?<!\d)\d{1,2}[-/.]\d{1,2}[-/.]${BIRTH_YEAR}(?!\d)`, "g"), "[DOB]"],
  [new RegExp(String.raw`(?<!\d)\d{1,2}\s+${MONTHS}\s+${BIRTH_YEAR}(?!\d)`, "gi"), "[DOB]"],
  // Passport numbers: one or two capitals and 6 to 8 digits.
  [/(?<![\w-])[A-Z]{1,2}\d{6,8}(?![\w-])/g, "[PASSPORT]"],
  // Long digit runs: new NIC numbers and bank account numbers, also grouped with spaces or dashes.
  [/(?<![\w-])\d{8,18}(?![\w-])/g, "[NUMBER]"],
  [
    /(?<![\w-])\d{3,6}(?:[ -]\d{3,6}){1,4}(?![\w-])/g,
    (match) => ([...match].filter((c) => c >= "0" && c <= "9").length >= 8 ? "[NUMBER]" : match),
  ],
  // Local phone numbers (077 123 4567, 0771234567).
  [/(?<!\w)0\d{2}[\s-]?\d{3}[\s-]?\d{4}(?!\w)/g, "[PHONE]"],
];

// Keys whose whole value is hidden, compared in lower case without - and _.
const SENSITIVE_KEYS = new Set([
  "password",
  "passwordhash",
  "secret",
  "secretkey",
  "token",
  "accesstoken",
  "refreshtoken",
  "idtoken",
  "authorization",
  "cookie",
  "setcookie",
  "apikey",
  "csrftoken",
  "xcsrftoken",
  "nic",
  "nicnumber",
  "passport",
  "passportnumber",
  "identitynumber",
  "accountnumber",
  "dateofbirth",
  "dob",
  "phone",
  "email",
  "pay",
  "salary",
  "raw",
  "bodytext",
]);

/** Return `text` with personal data replaced by placeholders such as [NIC] or [DOB]. */
export function mask(text: string): string {
  let result = text;
  for (const [pattern, replacement] of PATTERNS) {
    result =
      typeof replacement === "string"
        ? result.replace(pattern, replacement)
        : result.replace(pattern, replacement as (match: string, ...groups: string[]) => string);
  }
  return result;
}

export function isSensitiveKey(key: string): boolean {
  return SENSITIVE_KEYS.has(key.toLowerCase().replaceAll("_", "").replaceAll("-", ""));
}

/** Mask a structured value: sensitive keys are redacted and every string is masked. */
export function maskValue(value: unknown, depth = 0): unknown {
  if (typeof value === "string") return mask(value);
  if (depth > 8 || value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map((item) => maskValue(item, depth + 1));
  if (value instanceof Error) {
    return { type: value.name, message: mask(value.message), stack: mask(value.stack ?? "") };
  }
  // Class instances (a request, a reply) are left to the logger's serializers, which pick only
  // safe fields; flattening them here would lose their getters.
  const prototype: unknown = Object.getPrototypeOf(value);
  if (prototype !== Object.prototype && prototype !== null) return value;
  const out: Record<string, unknown> = {};
  for (const [key, item] of Object.entries(value)) {
    out[key] = isSensitiveKey(key) ? REDACTED : maskValue(item, depth + 1);
  }
  return out;
}
