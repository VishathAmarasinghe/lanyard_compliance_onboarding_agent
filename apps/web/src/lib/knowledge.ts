// Helpers for the knowledge screen (policy viewer).

export type MarkdownBlock =
  | { kind: "heading"; level: number; text: string }
  | { kind: "list"; items: string[] }
  | { kind: "paragraph"; text: string };

/** A small, safe reading of Markdown for policy files: headings, bullet lists and paragraphs.
 * Inline marks (bold, links) are shown as plain text; nothing is ever rendered as HTML. */
export function markdownBlocks(source: string): MarkdownBlock[] {
  const blocks: MarkdownBlock[] = [];
  let paragraph: string[] = [];
  let list: string[] | null = null;
  const plain = (text: string) =>
    text
      .replace(/\*\*(.+?)\*\*|__(.+?)__/g, "$1$2")
      // Single emphasis only at word edges, so snake_case names such as onboarding_policy stay.
      .replace(/(^|[\s(])[_*]([^_*\n]+?)[_*](?=[\s).,;:!?]|$)/g, "$1$2")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/`([^`]+)`/g, "$1")
      .trim();
  const flush = () => {
    if (paragraph.length) blocks.push({ kind: "paragraph", text: plain(paragraph.join(" ")) });
    paragraph = [];
    if (list) blocks.push({ kind: "list", items: list });
    list = null;
  };
  for (const raw of source.replace(/\r\n?/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    const item = /^\s*(?:[-*+]|\d+[.)])\s+(.*)$/.exec(line);
    if (heading) {
      flush();
      blocks.push({ kind: "heading", level: heading[1]!.length, text: plain(heading[2]!) });
    } else if (item) {
      if (paragraph.length) {
        blocks.push({ kind: "paragraph", text: plain(paragraph.join(" ")) });
        paragraph = [];
      }
      (list ??= []).push(plain(item[1]!));
    } else if (line.trim() === "") {
      flush();
    } else if (list) {
      list[list.length - 1] = `${list[list.length - 1]} ${plain(line)}`;
    } else {
      paragraph.push(line.trim());
    }
  }
  flush();
  return blocks.filter((b) => (b.kind === "list" ? b.items.length > 0 : b.text.length > 0));
}
