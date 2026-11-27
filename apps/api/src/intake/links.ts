// File-sharing links in an email body (SPEC-06 R06-6, architecture section 20).
//
// Links are detected and recorded by host and kind only; the full URL is never stored or logged,
// and nothing here ever fetches a link (that would let an email make our servers call any
// address). The case then asks the candidate to attach the files instead.
import type { LinkFound, LinkKind } from "@lanyard/ts-common/contracts";

const HOSTS: ReadonlyArray<readonly [RegExp, LinkKind]> = [
  [
    /(^|\.)drive\.google\.com$|(^|\.)docs\.google\.com$|(^|\.)drive\.usercontent\.google\.com$/,
    "google_drive",
  ],
  [
    /(^|\.)onedrive\.live\.com$|(^|\.)1drv\.ms$|(^|\.)sharepoint\.com$|(^|\.)onedrive\.com$/,
    "onedrive",
  ],
  [/(^|\.)dropbox\.com$|(^|\.)dropboxusercontent\.com$|(^|\.)db\.tt$/, "dropbox"],
  [/(^|\.)wetransfer\.com$|(^|\.)we\.tl$/, "wetransfer"],
  [
    /(^|\.)(box\.com|mega\.nz|mega\.io|mediafire\.com|icloud\.com|pcloud\.com|pcloud\.link|sendspace\.com|transfernow\.net|smash\.gg|fromsmash\.com|swisstransfer\.com|filetransfer\.io|gofile\.io|terabox\.com|send\.firefox\.com|jumpshare\.com|zippyshare\.com|4shared\.com)$/,
    "other_file_sharing",
  ],
];

// Absolute URLs, and bare links to known sharing hosts typed without a scheme.
const URL_PATTERN = /\bhttps?:\/\/[^\s<>"'`)\]}]+/gi;
const BARE_PATTERN =
  /(?<![\w.@/-])(?:www\.)?(?:drive\.google\.com|docs\.google\.com|1drv\.ms|onedrive\.live\.com|dropbox\.com|we\.tl|wetransfer\.com)\/[^\s<>"'`)\]}]*/gi;
const HREF_PATTERN = /href\s*=\s*["']([^"']+)["']/gi;
const HOSTNAME = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$/;

export function classifyHost(host: string): LinkKind | null {
  for (const [pattern, kind] of HOSTS) if (pattern.test(host)) return kind;
  return null;
}

function hostOf(candidate: string): string | null {
  try {
    const url = new URL(/^https?:\/\//i.test(candidate) ? candidate : `https://${candidate}`);
    const host = url.hostname.toLowerCase().replace(/\.$/, "");
    return HOSTNAME.test(host) && host.length <= 253 ? host : null;
  } catch {
    return null;
  }
}

/** File-sharing links in the text and HTML bodies, one entry per host, at most 50. */
export function findFileSharingLinks(text: string, html?: string | null): LinkFound[] {
  const candidates = [
    ...(text.match(URL_PATTERN) ?? []),
    ...(text.match(BARE_PATTERN) ?? []),
    ...[...(html ?? "").matchAll(HREF_PATTERN)].map((match) => match[1] ?? ""),
  ];
  const found = new Map<string, LinkFound>();
  for (const candidate of candidates) {
    const host = hostOf(candidate);
    if (!host || found.has(host)) continue;
    const kind = classifyHost(host);
    if (kind) found.set(host, { host, kind });
    if (found.size >= 50) break;
  }
  return [...found.values()];
}
