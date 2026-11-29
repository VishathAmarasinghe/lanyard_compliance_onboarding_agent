// Opening a policy version (knowledge screen): the original file and the indexed text the agent
// searches, side by side in tabs. PDFs open in the browser's own viewer (scroll, zoom, find);
// Markdown is shown as formatted text; Word files can be downloaded, and their text is always in
// the "Indexed text" tab. The file link is signed and short-lived (GET .../content). Rendered
// by the knowledge screen's client view, so it takes function props.
import type { KnowledgeChunkView, KnowledgeDocumentContent } from "@lanyard/ts-common/contracts";
import { useQuery } from "@tanstack/react-query";
import { Download, ExternalLink, FileText, FileWarning } from "lucide-react";
import { Fragment, useState, type ReactNode } from "react";

import { ToneBadge } from "@/components/state-badge";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api } from "@/lib/api/client";
import { problemText } from "@/lib/api/errors";
import { markdownBlocks } from "@/lib/knowledge";

function Markdown({ source }: { source: string }) {
  return (
    <div className="space-y-3 text-sm leading-relaxed">
      {markdownBlocks(source).map((block, index) => {
        if (block.kind === "heading") {
          const size = block.level <= 1 ? "text-xl" : block.level === 2 ? "text-lg" : "text-base";
          return (
            <p key={index} className={`${size} pt-2 font-semibold`}>
              {block.text}
            </p>
          );
        }
        if (block.kind === "list") {
          return (
            <ul key={index} className="list-disc space-y-1 pl-6">
              {block.items.map((item, i) => (
                <li key={i}>{item}</li>
              ))}
            </ul>
          );
        }
        return (
          <p key={index} className="whitespace-pre-wrap">
            {block.text}
          </p>
        );
      })}
    </div>
  );
}

function MarkdownFile({ url }: { url: string }) {
  const text = useQuery({
    queryKey: ["policy-file-text", url],
    queryFn: async () => {
      const response = await fetch(url, { credentials: "omit" });
      if (!response.ok) throw new Error(`the file answered ${response.status}`);
      return response.text();
    },
    staleTime: Infinity,
  });
  if (text.isPending) return <Skeleton className="h-96 w-full" />;
  if (text.isError)
    return <Notice>The file could not be loaded; its text is in the Indexed text tab.</Notice>;
  return (
    <div className="rounded-lg border bg-card p-6">
      <Markdown source={text.data} />
    </div>
  );
}

function Notice({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-3 rounded-lg border border-dashed px-6 py-12 text-center text-sm text-muted-foreground">
      <FileWarning className="size-6" />
      <p className="max-w-md">{children}</p>
      {action}
    </div>
  );
}

function Original({ content }: { content: KnowledgeDocumentContent }) {
  const file = content.file;
  if (!file) {
    return (
      <Notice>
        The original file of this version is not stored (it was indexed before originals were kept).
        Its full indexed text is in the next tab; upload the file again to keep the original.
      </Notice>
    );
  }
  if (file.media_type === "application/pdf") {
    return (
      <iframe
        title={file.filename}
        src={file.url}
        className="h-[calc(100svh-15rem)] min-h-[32rem] w-full rounded-lg border bg-white"
        data-testid="policy-pdf"
      />
    );
  }
  if (file.media_type.startsWith("text/")) return <MarkdownFile url={file.url} />;
  return (
    <Notice
      action={
        <Button asChild variant="outline">
          <a href={file.url} download={file.filename}>
            <Download /> Download {file.filename}
          </a>
        </Button>
      }
    >
      Browsers cannot display this kind of file. Download it, or read its text in the Indexed text
      tab.
    </Notice>
  );
}

function ChunkCard({ chunk, focused }: { chunk: KnowledgeChunkView; focused?: boolean }) {
  const sections = chunk.section_path ?? [];
  return (
    <article
      className={`rounded-lg border bg-card p-4 ${focused ? "ring-2 ring-primary" : ""}`}
      data-testid="policy-chunk"
      data-focused={focused ? "true" : undefined}
      ref={(node) => {
        if (focused && node) node.scrollIntoView({ block: "center" });
      }}
    >
      <header className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span className="font-mono">#{chunk.index + 1}</span>
        {sections.length > 0 && (
          <span className="font-medium text-foreground">
            {sections.map((part, i) => (
              <Fragment key={i}>
                {i > 0 && <span className="mx-1 text-muted-foreground">›</span>}
                {part}
              </Fragment>
            ))}
          </span>
        )}
        {chunk.clause && <ToneBadge tone="info">clause {chunk.clause}</ToneBadge>}
        {chunk.page && <span>page {chunk.page}</span>}
      </header>
      <p className="text-sm leading-relaxed whitespace-pre-wrap">{chunk.text}</p>
    </article>
  );
}

export function PolicyViewer({
  documentId,
  onClose,
  focusChunk = null,
}: {
  documentId: string | null;
  onClose: () => void;
  /** A cited passage (its index): opens the Indexed text tab on it (SPEC-31 citations). */
  focusChunk?: number | null;
}) {
  const [tab, setTab] = useState<string | null>(null);
  const content = useQuery({
    queryKey: ["knowledge-content", documentId],
    queryFn: () => api.knowledgeContent(documentId!),
    enabled: documentId !== null,
    // The file link lasts minutes: refresh it well before it expires.
    staleTime: 60_000,
    refetchInterval: 4 * 60_000,
  });
  const data = content.data;
  const current = tab ?? (focusChunk !== null || (data && !data.file) ? "text" : "file");
  return (
    <Sheet
      open={documentId !== null}
      onOpenChange={(open) => {
        if (!open) {
          setTab(null);
          onClose();
        }
      }}
    >
      <SheetContent
        className="flex w-full flex-col gap-0 p-0 data-[side=right]:w-full data-[side=right]:sm:max-w-4xl"
        data-testid="policy-viewer"
      >
        <SheetHeader className="border-b px-6 py-4">
          <SheetTitle className="flex flex-wrap items-center gap-2 pr-8">
            <FileText className="size-4 text-primary" />
            {data?.title ?? "Policy"}
            {data && <ToneBadge tone="neutral">version {data.version}</ToneBadge>}
            {data && <ToneBadge tone="info">{data.scope}</ToneBadge>}
          </SheetTitle>
          <SheetDescription className="flex flex-wrap items-center gap-3">
            {data
              ? `${data.chunks.length} indexed passage${data.chunks.length === 1 ? "" : "s"}${data.file ? ` · ${data.file.filename}` : ""}`
              : "Loading…"}
            {data?.file && (
              <a
                href={data.file.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 font-medium text-primary hover:underline"
              >
                Open in a new tab <ExternalLink className="size-3" />
              </a>
            )}
          </SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-4">
          {content.isError && <Notice>{problemText(content.error)}</Notice>}
          {content.isPending && documentId && <Skeleton className="h-96 w-full" />}
          {data && (
            <Tabs value={current} onValueChange={setTab}>
              <TabsList>
                <TabsTrigger value="file">Original file</TabsTrigger>
                <TabsTrigger value="text">Indexed text ({data.chunks.length})</TabsTrigger>
              </TabsList>
              <TabsContent value="file" className="pt-4">
                <Original content={data} />
              </TabsContent>
              <TabsContent value="text" className="space-y-3 pt-4">
                <p className="text-xs text-muted-foreground">
                  What the agent&apos;s policy search reads: the document split into passages, each
                  with its section and clause, in document order. Citations in case decisions point
                  at these passages.
                </p>
                {data.chunks.length === 0 ? (
                  <Notice>
                    No indexed text: this version is still being scanned or indexed, or failed.
                  </Notice>
                ) : (
                  data.chunks.map((chunk) => (
                    <ChunkCard
                      key={chunk.index}
                      chunk={chunk}
                      focused={focusChunk === chunk.index}
                    />
                  ))
                )}
              </TabsContent>
            </Tabs>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}
