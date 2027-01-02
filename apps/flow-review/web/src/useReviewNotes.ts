import { useEffect, useState, useSyncExternalStore } from "react";
import { type Inspection } from "./model";
import {
  at,
  encodeNotes,
  restoreNotes,
  reviewKey,
  type Anchor,
  type Notes,
  type Added,
} from "./reviewNotes";
import {
  ChangedReview,
  clearNotes,
  readNotes,
  writeNotes,
} from "./reviewStore";
import { t } from "./i18n";

type Failure =
  | "feedback.saveError"
  | "feedback.readError"
  | "feedback.conflict"
  | "feedback.deleteError";
type Page = Notes & {
  key: string;
  blank: Notes["draft"];
  saved?: string;
  issue?: Failure;
  dirty: boolean;
  writing: boolean;
};

// A single tab may compare several revisions. Keep their original anchors in
// memory together but save each comment only under the revision it belongs to.
export class ReviewSession {
  private pages = new Map<string, Page>();
  private current?: Page;
  private editing?: Page;
  private listeners = new Set<() => void>();
  private version = 0;
  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };
  snapshot = () => this.version;
  private changed() {
    this.version++;
    for (const listener of this.listeners) listener();
  }
  private get pagesInUse() {
    return Array.from(this.pages.values());
  }
  get draft() {
    return this.editing?.draft;
  }
  get comments() {
    return this.pagesInUse.flatMap((page) => page.comments);
  }
  get pending() {
    return this.pagesInUse.some((page) => page.writing);
  }
  get unsaved() {
    return this.deleting || this.pagesInUse.some((page) => page.dirty);
  }
  get hasUnfinished() {
    return this.pagesInUse.some((p) => p.draft.text.trim().length > 0);
  }
  get hasNotes() {
    return Boolean(this.current?.draft.text || this.current?.comments.length);
  }
  get issue() {
    return (
      this.pagesInUse.find((p) => p.dirty && p.issue)?.issue ??
      this.current?.issue
    );
  }
  get canRetry() {
    return this.pagesInUse.some(
      (p) => p.issue === "feedback.saveError" && p.dirty,
    );
  }
  deleting = false;
  deleted = false;
  deleteFailed = false;

  async open(doc: Inspection, local: boolean) {
    const key = reviewKey(local, doc);
    let page = this.pages.get(key);
    if (!page) {
      const blank = at(doc, ["package"]);
      page = {
        key,
        blank,
        draft: blank,
        comments: [],
        dirty: false,
        writing: false,
      };
      try {
        page.saved = await readNotes(key);
        if (page.saved !== undefined)
          Object.assign(page, restoreNotes(doc, page.saved));
      } catch {
        // Unknown contents must never be replaced on an unsuccessful read.
        page.issue = "feedback.readError";
      }
      this.pages.set(key, page);
    }
    this.current = page;
    // A different file must not silently retarget a comment in progress.
    // If both revisions already have drafts, show the one just reopened.
    // Each draft stays with its own revision and can be reopened again.
    if (page.draft.text || !this.editing?.draft.text) this.editing = page;
    this.deleted = this.deleteFailed = false;
    this.changed();
  }

  select(doc: Inspection, anchor: Anchor) {
    if (
      !this.current ||
      this.editing?.draft.text ||
      this.current.draft.text ||
      this.deleting
    )
      return;
    this.current.draft = at(doc, anchor);
    this.editing = this.current;
    this.changed();
  }

  edit(fields: Partial<Pick<Notes["draft"], "text" | "target">>) {
    const p = this.editing;
    if (!p || this.deleting) return;
    const hadText = Boolean(p.draft.text);
    p.draft = { ...p.draft, ...fields };
    if (p.draft.text || hadText) this.save(p);
    else this.changed();
  }
  finish(add: boolean) {
    const p = this.editing;
    if (!p || this.deleting) return;
    if (add && p.draft.text.trim()) {
      const id = Array.from(crypto.getRandomValues(new Uint32Array(4))).join(
        "-",
      );
      p.comments = [
        ...p.comments,
        { ...p.draft, id, text: p.draft.text.trim() },
      ];
    }
    p.draft = p.blank;
    this.editing = this.current;
    this.save(p);
  }
  remove(comment: Added) {
    if (this.deleting) return;
    const p = this.pagesInUse.find((page) => page.comments.includes(comment));
    if (!p) return;
    p.comments = p.comments.filter((c) => c !== comment);
    this.save(p);
  }

  // Start immediately, coalescing only edits made while a write is in flight.
  // Never mark an older completion as the successful save of a newer change.
  private save(p: Page) {
    this.deleted = false;
    // Discarding the sole in-memory note after a failed read or initial
    // write leaves no new data to protect and must not erase unknown data.
    if (
      !p.writing &&
      !p.draft.text &&
      !p.comments.length &&
      (p.saved === undefined || p.issue === "feedback.readError")
    ) {
      p.dirty = false;
      if (p.issue === "feedback.saveError") p.issue = undefined;
      this.changed();
      return;
    }
    p.dirty = true;
    if (
      !p.writing &&
      p.issue !== "feedback.conflict" &&
      p.issue !== "feedback.readError"
    ) {
      p.issue = undefined;
      p.writing = true;
      void this.flush(p);
    }
    this.changed();
  }
  private async flush(p: Page) {
    try {
      for (;;) {
        const { draft, comments } = p;
        const next = encodeNotes({ draft, comments });
        await writeNotes(p.key, p.saved, next);
        p.saved = next;
        if (draft === p.draft && comments === p.comments) {
          p.dirty = false;
          break;
        }
      }
    } catch (error) {
      p.issue =
        error instanceof ChangedReview
          ? "feedback.conflict"
          : "feedback.saveError";
    } finally {
      p.writing = false;
      this.changed();
    }
  }
  retry() {
    for (const p of this.pagesInUse)
      if (p.issue === "feedback.saveError") this.save(p);
  }

  // The welcome page also offers removal when the original files are gone.
  async erase(all: boolean) {
    const page = this.current;
    if (this.deleting || this.pending || (!all && !page)) return;
    if (
      !window.confirm(
        t(all ? "feedback.confirmClear" : "feedback.confirmDelete"),
      )
    )
      return;
    this.deleting = true;
    this.deleted = this.deleteFailed = false;
    this.changed();
    try {
      if (all) await clearNotes();
      else if (page) await writeNotes(page.key, page.saved, undefined);
      for (const p of this.pagesInUse) {
        if (all || p === page) {
          p.comments = [];
          p.draft = p.blank;
          p.dirty = false;
          p.issue = p.saved = undefined;
        }
      }
      if (all || this.editing === page) this.editing = this.current;
      this.deleted = true;
    } catch {
      this.deleteFailed = true;
    } finally {
      this.deleting = false;
      this.changed();
    }
  }
}

export function useReviewNotes() {
  const [session] = useState(() => new ReviewSession());
  useSyncExternalStore(session.subscribe, session.snapshot);
  const unsaved = session.unsaved;
  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [unsaved]);
  return session;
}
