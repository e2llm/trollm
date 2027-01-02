import { pretty, type Comment, type Inspection } from "./model";
import { t } from "./i18n";
import { MAX_BYTES } from "./reviewStore";

// Keep the machine-readable anchor separate from the user's editable label.
// Rebuild excerpts from the reopened inspection. A file excerpt can be the
// entire prompt, which must never become a side effect of saving a note.
export type Anchor =
  | ["package" | "unassigned"]
  | ["task" | "limits" | "prompt" | "file" | "phase", string]
  | ["node" | "supplement", string, string];

export type Draft = Omit<Comment, "id"> & { anchor: Anchor };
export type Added = Draft & { id: string };
export type Notes = { comments: Added[]; draft: Draft };

export function reviewKey(local: boolean, doc: Inspection) {
  return JSON.stringify([
    local ? "local" : "catalogue",
    doc.packageId,
    doc.entryFlow,
    doc.taskRegistry,
  ]);
}

export function at(doc: Inspection, anchor: Anchor): Draft {
  const [kind, id, node] = anchor;
  const plan = () => doc.plans.find((p) => p.id === id);
  function make(target: string, value: unknown): Draft {
    return {
      revision: doc.packageId,
      anchor,
      target,
      excerpt: typeof value === "string" ? value : pretty(value),
      text: "",
    };
  }
  switch (kind) {
    case "package":
      return make("package", doc.name);
    case "unassigned":
      return make("unassigned-nodes", doc.unassignedNodes);
    case "phase":
      return make(
        "phase:" + id,
        doc.presentation?.phases.find((p) => p.id === id),
      );
    case "limits":
      return make("field:" + id + ".limits", plan()?.limits);
    case "node":
      return make("node:" + id + "/" + node, plan()?.nodes[node]);
    case "supplement":
      return make(
        "field:" + id + "/" + node + ".promptSupplement",
        plan()?.nodes[node]?.promptSupplement,
      );
    case "task":
      return make("task:" + id, doc.registry?.tasks[id]);
    case "file":
      return make("file:" + id, doc.files.find((f) => f.path === id)?.content);
    case "prompt":
      return make(
        "prompt:" + id,
        doc.files.find((f) => f.path === id)?.content ?? t("node.missing"),
      );
  }
}

function validAnchor(value: unknown): value is Anchor {
  if (!Array.isArray(value) || !value.every((x) => typeof x === "string"))
    return false;
  switch (value.length) {
    case 1:
      return ["package", "unassigned"].includes(value[0]);
    case 2:
      return ["task", "limits", "prompt", "file", "phase"].includes(value[0]);
    case 3:
      return ["node", "supplement"].includes(value[0]);
    default:
      return false;
  }
}

function stored({ anchor, target, text }: Draft) {
  return { anchor, target, text };
}

export function encodeNotes({ comments, draft }: Notes) {
  if (!comments.length && !draft.text) return undefined;
  const json = JSON.stringify({
    version: 1,
    comments: comments.map((c) => ({ id: c.id, ...stored(c) })),
    draft: draft.text ? stored(draft) : null,
  });
  if (
    comments.length > 256 ||
    new TextEncoder().encode(json).length > MAX_BYTES
  )
    throw new Error("Review too large");
  return json;
}

export function restoreNotes(doc: Inspection, raw: string): Notes {
  if (
    typeof raw !== "string" ||
    raw.length > MAX_BYTES ||
    new TextEncoder().encode(raw).length > MAX_BYTES
  )
    throw new Error("Invalid review");
  const row: unknown = JSON.parse(raw);
  if (
    !row ||
    typeof row !== "object" ||
    !("version" in row) ||
    row.version !== 1 ||
    !("draft" in row) ||
    !("comments" in row) ||
    !Array.isArray(row.comments) ||
    row.comments.length > 256
  )
    throw new Error("Invalid review");
  function restore(item: unknown) {
    if (
      !item ||
      typeof item !== "object" ||
      !("target" in item) ||
      typeof item.target !== "string" ||
      !("text" in item) ||
      typeof item.text !== "string" ||
      !("anchor" in item) ||
      !validAnchor(item.anchor)
    )
      throw new Error("Invalid note");
    return { ...at(doc, item.anchor), text: item.text, target: item.target };
  }
  const ids = new Set<string>();
  const comments = row.comments.map((item): Added => {
    const note = restore(item);
    if (typeof item.id !== "string" || !item.id || ids.has(item.id))
      throw new Error("Invalid comment ID");
    ids.add(item.id);
    return { ...note, id: item.id };
  });
  return {
    comments,
    draft: row.draft === null ? at(doc, ["package"]) : restore(row.draft),
  };
}
