// Which files of an email or upload go to the scanner (SPEC-06 R06-3, R06-5).
//
// - A file over the per-file limit is not stored; it is recorded as rejected `too_large`.
// - Once the per-email file count is reached, further files are rejected (`rejected_at_intake`).
// - A file that would push the email over its total size limit is rejected `too_large`.
// - Inline images under the size and dimension floor (logos, signatures, tracking pixels) are
//   ignored, recorded but not scanned. Images attached as files are never ignored.
// - The same bytes twice in one email are stored and scanned once.
// Every rejected file is kept on the upload, so the case asks for smaller or fewer files.
import { imageSize } from "image-size";

import type { IntakeLimits } from "../config.js";
import { sha256Hex, uuidv7 } from "../ids.js";
import type { IncomingFile } from "./types.js";

export type IntakeRejection = "too_large" | "rejected_at_intake";

export interface PlannedFile {
  fileId: string;
  filename: string;
  declaredType: string;
  size: number;
  sha256: string;
  source: IncomingFile["source"];
  data: Buffer;
}

export interface RejectedFile extends Omit<PlannedFile, "data"> {
  reason: IntakeRejection;
}

export interface IgnoredPart {
  filename: string;
  content_type: string;
  size: number;
  reason: "below_inline_image_floor" | "duplicate";
}

export interface IntakePlan {
  accepted: PlannedFile[];
  rejected: RejectedFile[];
  ignored: IgnoredPart[];
}

const MIME = /^[a-z0-9][a-z0-9!#$&^_.+-]*\/[a-z0-9][a-z0-9!#$&^_.+-]*$/;

const EXTENSIONS: Record<string, string> = {
  "application/pdf": "pdf",
  "image/jpeg": "jpg",
  "image/png": "png",
  "image/heic": "heic",
  "image/heif": "heif",
  "text/csv": "csv",
  "application/zip": "zip",
};

export function declaredType(contentType: string): string {
  const base = contentType.split(";")[0]?.trim().toLowerCase() ?? "";
  return MIME.test(base) && base.length <= 255 ? base : "application/octet-stream";
}

/** A safe display name: no path, no control characters, at most 255 characters. */
export function safeFilename(name: string, contentType: string, index: number): string {
  const base = (name.split(/[\\/]/).pop() ?? "")
    .normalize("NFC")
    // Control characters in a file name are never legitimate: strip them.
    // eslint-disable-next-line no-control-regex
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .replace(/^\.+/, "")
    .trim();
  if (base) return base.length > 255 ? base.slice(base.length - 255) : base;
  return `attachment-${index + 1}.${EXTENSIONS[declaredType(contentType)] ?? "bin"}`;
}

function belowInlineFloor(file: IncomingFile, limits: IntakeLimits): boolean {
  if (!file.inline || !file.contentType.startsWith("image/")) return false;
  if (file.data.byteLength < limits.inlineImageMinBytes) return true;
  try {
    const { width, height } = imageSize(file.data);
    if (width && height) return Math.min(width, height) < limits.inlineImageMinShortSidePx;
  } catch {
    // Dimensions unreadable: big enough to matter, so the scanner decides.
  }
  return false;
}

export function planFiles(files: IncomingFile[], limits: IntakeLimits): IntakePlan {
  const plan: IntakePlan = { accepted: [], rejected: [], ignored: [] };
  const seen = new Set<string>();
  let total = 0;
  files.forEach((file, index) => {
    const filename = safeFilename(file.filename, file.contentType, index);
    const type = declaredType(file.contentType);
    const size = file.data.byteLength;
    if (belowInlineFloor(file, limits)) {
      plan.ignored.push({ filename, content_type: type, size, reason: "below_inline_image_floor" });
      return;
    }
    const sha256 = sha256Hex(file.data);
    if (seen.has(sha256)) {
      plan.ignored.push({ filename, content_type: type, size, reason: "duplicate" });
      return;
    }
    seen.add(sha256);
    const base = {
      fileId: uuidv7(),
      filename,
      declaredType: type,
      size,
      sha256,
      source: file.source,
    };
    if (file.truncated || size > limits.maxFileBytes) {
      plan.rejected.push({ ...base, reason: "too_large" });
    } else if (plan.accepted.length >= limits.maxFiles) {
      plan.rejected.push({ ...base, reason: "rejected_at_intake" });
    } else if (total + size > limits.maxEmailBytes) {
      plan.rejected.push({ ...base, reason: "too_large" });
    } else {
      total += size;
      plan.accepted.push({ ...base, data: file.data });
    }
  });
  return plan;
}
