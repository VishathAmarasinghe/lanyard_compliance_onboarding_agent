"use client";

// The document viewer (SPEC-17 commit 2, architecture section 18): pdf.js for PDFs, an <img> for
// photos, with the selected field's evidence box drawn on the page from its `bbox` (fractions of
// the page width and height). Files load only through a short-lived signed link from the API
// (R17-1); a new link is fetched when the document changes. A field without a box opens its page
// with no box drawn (R17-2). A document across photos (SPEC-37: a form photographed page by
// page) pages through its photos, each loaded by its own signed link, the photo's file name in
// the caption; a field's box opens on the photo its evidence is on.
import type { DocumentSummary } from "@lanyard/ts-common/contracts";
import { useQuery } from "@tanstack/react-query";
import { ChevronLeft, ChevronRight, FileWarning } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api/client";
import { documentLabel, documentName, firstPage, groupByFile, pageRange } from "@/lib/documents";
import type { BBox } from "@/lib/fields";

export interface Highlight {
  documentId: string;
  /** The file the evidence is on: one photo of a document across photos. */
  fileId?: string | null;
  page: number | null;
  bbox: BBox | null;
  label: string;
}

type PdfDocument = {
  numPages: number;
  getPage(n: number): Promise<{
    getViewport(o: { scale: number }): { width: number; height: number };
    render(o: { canvas: HTMLCanvasElement; viewport: unknown }): {
      promise: Promise<void>;
      cancel(): void;
    };
  }>;
};

/** What loadPdf returns: the document, and the loading task that owns its worker. Since pdf.js 6
 * the document has no destroy(); destroying the loading task releases the document and its
 * worker (calling a missing document.destroy() in an effect cleanup crashed the page on leave). */
type LoadedPdf = { doc: PdfDocument; destroy(): Promise<void> };

const IMAGE = /\.(png|jpe?g|webp|gif)$/i;

function kindOf(url: string): "pdf" | "image" {
  try {
    return IMAGE.test(new URL(url).pathname) ? "image" : "pdf";
  } catch {
    return "pdf";
  }
}

async function loadPdf(url: string): Promise<LoadedPdf> {
  const pdfjs = await import("pdfjs-dist");
  if (!pdfjs.GlobalWorkerOptions.workerSrc) {
    pdfjs.GlobalWorkerOptions.workerSrc = new URL(
      "pdfjs-dist/build/pdf.worker.min.mjs",
      import.meta.url,
    ).toString();
  }
  const task = pdfjs.getDocument({ url, enableXfa: false });
  const doc = (await task.promise) as unknown as PdfDocument;
  return { doc, destroy: () => task.destroy() };
}

function EvidenceBox({ bbox, label }: { bbox: BBox; label: string }) {
  const [x0, y0, x1, y1] = bbox;
  return (
    <div
      data-testid="evidence-box"
      aria-label={`Evidence for ${label}`}
      className="pointer-events-none absolute rounded-sm border-2 border-amber-500 bg-amber-300/25 shadow-[0_0_0_9999px_rgba(0,0,0,0.08)]"
      style={{
        left: `${x0 * 100}%`,
        top: `${y0 * 100}%`,
        width: `${(x1 - x0) * 100}%`,
        height: `${(y1 - y0) * 100}%`,
      }}
    />
  );
}

function PdfPage({
  url,
  page,
  onPages,
  children,
}: {
  url: string;
  page: number;
  onPages: (n: number) => void;
  children?: React.ReactNode;
}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [doc, setDoc] = useState<PdfDocument | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    let loaded: LoadedPdf | null = null;
    loadPdf(url)
      .then((found) => {
        loaded = found;
        if (!alive) return void found.destroy().catch(() => undefined);
        setDoc(found.doc);
        onPages(found.doc.numPages);
      })
      .catch(() => alive && setFailed("The document could not be opened."));
    return () => {
      alive = false;
      // A cleanup must never throw: an error here replaces the whole page.
      loaded?.destroy().catch(() => undefined);
    };
  }, [url, onPages]);

  useEffect(() => {
    if (!doc || !canvas.current) return;
    let task: { promise: Promise<void>; cancel(): void } | null = null;
    let alive = true;
    void doc.getPage(Math.min(Math.max(page, 1), doc.numPages)).then((p) => {
      if (!alive || !canvas.current) return;
      const width = canvas.current.parentElement?.clientWidth ?? 640;
      const base = p.getViewport({ scale: 1 });
      const viewport = p.getViewport({
        scale: (width / base.width) * (window.devicePixelRatio || 1),
      });
      canvas.current.width = viewport.width;
      canvas.current.height = viewport.height;
      canvas.current.style.width = "100%";
      task = p.render({ canvas: canvas.current, viewport });
      task.promise.catch(() => undefined);
    });
    return () => {
      alive = false;
      task?.cancel();
    };
  }, [doc, page]);

  if (failed) return <p className="p-6 text-sm text-destructive">{failed}</p>;
  return (
    <div className="relative w-full">
      {!doc && <Skeleton className="aspect-[1/1.4] w-full" />}
      <canvas ref={canvas} className={doc ? "block w-full" : "hidden"} data-testid="pdf-canvas" />
      {doc && children}
    </div>
  );
}

export function DocumentViewer({
  caseId,
  documents,
  selected,
  onSelect,
  highlight,
}: {
  caseId: string;
  documents: DocumentSummary[];
  selected: string | null;
  onSelect: (documentId: string) => void;
  highlight: Highlight | null;
}) {
  const document = documents.find((d) => d.document_id === selected) ?? documents[0] ?? null;
  const [page, setPage] = useState(document ? firstPage(document) : 1);
  const [pages, setPages] = useState(1);
  const photos = document?.parts && document.parts.length > 1 ? document.parts : null;
  const [photo, setPhoto] = useState(0);
  const shown = photos ? photos[Math.min(photo, photos.length - 1)] : null;
  const link = useQuery({
    queryKey: ["document-url", caseId, document?.document_id, shown?.file_id ?? null],
    queryFn: () =>
      api.documentUrl(
        caseId,
        document?.document_id ?? "",
        photo > 0 && shown ? shown.file_id : undefined,
      ),
    enabled: document !== null,
    // Links last minutes; fetch a fresh one well before expiry.
    staleTime: 60_000,
    refetchInterval: 4 * 60_000,
  });

  // Another document opens on its own first page (a document split from a merged PDF starts
  // part-way through the file); a new highlight jumps to its page. Adjusted while rendering
  // (React's "adjusting state when a prop changes"), not in an effect.
  const documentId = document?.document_id ?? null;
  const [seen, setSeen] = useState<{ documentId: string | null; highlight: Highlight | null }>({
    documentId,
    highlight,
  });
  if (seen.documentId !== documentId || seen.highlight !== highlight) {
    setSeen({ documentId, highlight });
    const onPhoto = photos?.findIndex((p) => p.file_id === highlight?.fileId) ?? -1;
    if (highlight && highlight.documentId === documentId && onPhoto >= 0) {
      setPhoto(onPhoto);
      setPage(highlight.page ?? 1);
    } else if (highlight && highlight.documentId === documentId && highlight.page) {
      setPage(highlight.page);
    } else if (seen.documentId !== documentId) {
      setPhoto(0);
      setPage(document ? firstPage(document) : 1);
    }
  }

  if (!document) {
    return (
      <div className="flex h-64 items-center justify-center rounded-lg border border-dashed text-sm text-muted-foreground">
        No documents passed the scan yet.
      </div>
    );
  }
  const box =
    highlight &&
    highlight.documentId === document.document_id &&
    highlight.bbox &&
    (highlight.page ?? 1) === page &&
    (!photos || !highlight.fileId || highlight.fileId === shown?.file_id)
      ? highlight
      : null;

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        {groupByFile(documents).map((file) =>
          file.documents.length === 1 ? (
            <Button
              key={file.fileId}
              size="sm"
              variant={
                file.documents[0]?.document_id === document.document_id ? "default" : "outline"
              }
              onClick={() => onSelect(file.documents[0]?.document_id ?? "")}
            >
              {file.filename}
            </Button>
          ) : (
            // One uploaded file split into several documents: the file once, then each document.
            <div
              key={file.fileId}
              role="group"
              aria-label={`${file.filename}: ${file.documents.length} documents`}
              className="flex flex-wrap items-center gap-1 rounded-lg border border-dashed p-1"
            >
              <span className="px-1 text-xs text-muted-foreground">
                {file.filename} · {file.documents.length} documents
              </span>
              {file.documents.map((d) => (
                <Button
                  key={d.document_id}
                  size="sm"
                  variant={d.document_id === document.document_id ? "default" : "outline"}
                  onClick={() => onSelect(d.document_id)}
                >
                  {documentLabel(d)}
                </Button>
              ))}
            </div>
          ),
        )}
      </div>
      <div className="flex items-center justify-between text-xs text-muted-foreground">
        <span>
          {documentName(document)}
          {photos && shown ? ` · ${shown.filename}` : ""}
          {!photos && documents.filter((d) => d.file_id === document.file_id).length > 1
            ? ` · ${new Set(document.pages).size === 1 ? "page" : "pages"} ${pageRange(document.pages)} of the file`
            : ""}
          {document.quality_notes?.length ? ` · ${document.quality_notes.join(", ")}` : ""}
          {document.name_mismatch ? " · file name does not match the content" : ""}
        </span>
        {photos ? (
          <span className="flex items-center gap-1">
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label="Previous photo"
              disabled={photo <= 0}
              onClick={() => {
                setPhoto(photo - 1);
                setPage(1);
              }}
            >
              <ChevronLeft />
            </Button>
            Photo {photo + 1} of {photos.length}
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label="Next photo"
              disabled={photo >= photos.length - 1}
              onClick={() => {
                setPhoto(photo + 1);
                setPage(1);
              }}
            >
              <ChevronRight />
            </Button>
          </span>
        ) : (
          <span className="flex items-center gap-1">
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label="Previous page"
              disabled={page <= 1}
              onClick={() => setPage(page - 1)}
            >
              <ChevronLeft />
            </Button>
            Page {page} of {pages}
            <Button
              size="icon-xs"
              variant="ghost"
              aria-label="Next page"
              disabled={page >= pages}
              onClick={() => setPage(page + 1)}
            >
              <ChevronRight />
            </Button>
          </span>
        )}
      </div>
      <div className="overflow-hidden rounded-lg border bg-muted/30" data-testid="document-viewer">
        {link.isError && (
          <p className="flex items-center gap-2 p-6 text-sm text-destructive">
            <FileWarning /> The document link could not be made.
          </p>
        )}
        {link.data && kindOf(link.data.url) === "image" && (
          <div className="relative w-full">
            {/* A signed, short-lived storage link; next/image would proxy and cache it. */}
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={link.data.url}
              alt={shown?.filename ?? document.filename}
              className="block w-full"
              onLoad={() => setPages(1)}
            />
            {box?.bbox && <EvidenceBox bbox={box.bbox} label={box.label} />}
          </div>
        )}
        {link.data && kindOf(link.data.url) === "pdf" && (
          <PdfPage key={link.data.url} url={link.data.url} page={page} onPages={setPages}>
            {box?.bbox && <EvidenceBox bbox={box.bbox} label={box.label} />}
          </PdfPage>
        )}
        {link.isPending && <Skeleton className="aspect-[1/1.4] w-full" />}
      </div>
      {highlight && highlight.documentId === document.document_id && !highlight.bbox && (
        <p className="text-xs text-muted-foreground">
          The reader gave no position for “{highlight.label}”; its page is shown without a box.
        </p>
      )}
    </div>
  );
}
