// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from "vitest";
import { fixture } from "./fixture";
import {
  at,
  encodeNotes,
  restoreNotes,
  reviewKey,
  type Anchor,
} from "../src/reviewNotes";
import { ReviewSession } from "../src/useReviewNotes";
import * as store from "../src/reviewStore";
import { feedback } from "../src/model";

afterEach(() => vi.restoreAllMocks());

describe("review note records", () => {
  it("separates files, explicit roots and review modes without depending on display names", () => {
    const doc = fixture();
    const key = reviewKey(true, doc);
    expect(key).toEqual(reviewKey(true, { ...doc, name: "New label" }));
    const keys = new Set([
      key,
      reviewKey(false, doc),
      reviewKey(true, { ...doc, packageId: "revision-2" }),
      reviewKey(true, { ...doc, entryFlow: null }),
      reviewKey(true, { ...doc, taskRegistry: null }),
    ]);
    expect(keys.size).toBe(5);
  });

  it("rebuilds every kind of excerpt from the exact inspection, never from persisted source", () => {
    const doc = fixture();
    doc.plans[0].nodes.start.promptSupplement = "Supplier detail";
    const anchors: Anchor[] = [
      ["package"],
      ["task", "shared"],
      ["node", "main", "start"],
      ["supplement", "main", "start"],
      ["file", "prompts/shared.md"],
      ["phase", "phase"],
      ["limits", "main"],
      ["unassigned"],
      ["prompt", "prompts/shared.md"],
    ];
    const comments = anchors.map((anchor, id) => ({
      ...at(doc, anchor),
      id: String(id),
      target: "Label " + id,
      text: "Check " + id,
    }));
    const draft = {
      ...at(doc, ["node", "main", "start"]),
      text: "  a note\nwith a line break  ",
    };
    const raw = encodeNotes({ comments, draft })!;
    expect(raw).not.toMatch(
      /Supplier detail|excerpt|user_input|flow\.choose|Human description|maxSteps|again|Example/,
    );
    expect(restoreNotes(doc, raw)).toEqual({ comments, draft });
    const record = JSON.parse(raw);
    record.comments[4].excerpt = "Injected text";
    const restored = restoreNotes(doc, JSON.stringify(record));
    expect(restored.comments[4].excerpt).toBe(doc.files[0].content);
    expect(feedback(doc, restored.comments)).toContain("Supplier detail");
    expect(feedback(doc, restored.comments)).not.toMatch(
      /Injected text|a note/,
    );
  });

  it("does not persist an empty review and rejects corrupt, ambiguous or oversized values", () => {
    const doc = fixture();
    const blank = at(doc, ["package"]);
    expect(encodeNotes({ draft: blank, comments: [] })).toBeUndefined();
    const draft = { ...blank, text: "ok" };
    const added = { ...draft, id: "same" };
    const valid = { version: 1, comments: [], draft };
    for (const bad of [
      "{",
      "null",
      JSON.stringify({ ...valid, version: 2 }),
      JSON.stringify({ ...valid, draft: { ...draft, text: 9 } }),
      JSON.stringify({ ...valid, comments: [added, added] }),
      ...[
        ["file"],
        ["constructor"],
        ["node", "main", 8],
        ["node", "main"],
        {},
      ].map((anchor) =>
        JSON.stringify({ ...valid, draft: { ...draft, anchor } }),
      ),
    ]) {
      expect(() => restoreNotes(doc, bad)).toThrow();
    }
    const many = Array.from({ length: 257 }, (_, id) => ({
      ...added,
      id: String(id),
    }));
    expect(() => encodeNotes({ draft, comments: many })).toThrow();
    expect(() =>
      restoreNotes(doc, JSON.stringify({ ...valid, comments: many })),
    ).toThrow();
    const large = { ...draft, text: "漢".repeat(store.MAX_BYTES / 2) };
    expect(() => encodeNotes({ draft: large, comments: [] })).toThrow();
    expect(() =>
      restoreNotes(doc, JSON.stringify({ ...valid, draft: large })),
    ).toThrow();
  });
});

function mockStore() {
  const rows = new Map<string, string>();
  vi.spyOn(store, "readNotes").mockImplementation(async (k) => rows.get(k));
  vi.spyOn(store, "writeNotes").mockImplementation(
    async (k, expected, value) => {
      if (rows.get(k) !== expected) throw new store.ChangedReview();
      if (value === undefined) rows.delete(k);
      else rows.set(k, value);
    },
  );
  vi.spyOn(store, "clearNotes").mockImplementation(async () => {
    rows.clear();
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  return rows;
}

async function settled(session: ReviewSession) {
  await vi.waitFor(() => expect(session.pending).toBe(false), { interval: 2 });
}
describe("same-tab review recovery", () => {
  it("coalesces rapid edits and does not announce a save while a newer edit is pending", async () => {
    mockStore();
    let release!: () => void;
    const write = vi.mocked(store.writeNotes);
    write.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    write.mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          release = resolve;
        }),
    );
    const notes = new ReviewSession();
    await notes.open(fixture(), true);
    notes.edit({ text: "first" });
    notes.edit({ text: "second" });
    notes.edit({ text: "latest" });
    expect(notes.pending).toBe(true);
    expect(write).toHaveBeenCalledTimes(1);
    release();
    await vi.waitFor(() => expect(write).toHaveBeenCalledTimes(2), {
      interval: 2,
    });
    expect(notes.unsaved).toBe(true);
    expect(write.mock.calls[1][1]).toEqual(write.mock.calls[0][2]);
    expect(write.mock.calls[1][2]).toContain("latest");
    release();
    await settled(notes);
    expect(notes.unsaved).toBe(false);
  });

  it("keeps two existing drafts distinct and leaves earlier comments at their own revision", async () => {
    const rows = mockStore();
    const a = fixture(),
      b = { ...a, packageId: "revision-b" };
    for (const doc of [a, b]) {
      const writer = new ReviewSession();
      await writer.open(doc, true);
      writer.select(doc, ["prompt", "prompts/shared.md"]);
      writer.edit({ text: "draft for " + doc.packageId });
      await settled(writer);
    }
    const notes = new ReviewSession();
    await notes.open(a, true);
    await notes.open(b, true);
    expect(notes.draft?.text).toBe("draft for revision-b");
    notes.select(b, ["package"]);
    expect(notes.draft?.target).toBe("prompt:prompts/shared.md");
    notes.finish(true);
    await settled(notes);
    expect(notes.hasUnfinished).toBe(true);
    await notes.open(a, true);
    expect(notes.draft?.text).toBe("draft for revision-1");
    expect(notes.comments[0].revision).toBe(b.packageId);
    notes.finish(false);
    await settled(notes);
    expect(rows.has(reviewKey(true, a))).toBe(false);
    expect(rows.has(reviewKey(true, b))).toBe(true);
    notes.remove(notes.comments[0]);
    await settled(notes);
    expect(rows.size).toBe(0);
  });

  it("preserves the original saved data on unreadable records, warns only for edits, and allows confirmed removal", async () => {
    const rows = mockStore();
    const key = reviewKey(true, fixture());
    rows.set(key, "unrecognized");
    const notes = new ReviewSession();
    await notes.open(fixture(), true);
    expect(notes.issue).toBe("feedback.readError");
    expect(notes.unsaved).toBe(false);
    notes.edit({ text: "Still exportable" });
    expect(notes.unsaved).toBe(true);
    notes.finish(false);
    expect(notes.unsaved).toBe(false);
    notes.edit({ text: "Keep this" });
    notes.finish(true);
    expect(feedback(fixture(), notes.comments)).toContain("Keep this");
    expect(rows.get(key)).toBe("unrecognized");
    expect(store.writeNotes).not.toHaveBeenCalled();
    vi.mocked(window.confirm).mockReturnValueOnce(false);
    await notes.erase(true);
    expect(rows.get(key)).toBe("unrecognized");
    vi.mocked(store.clearNotes).mockRejectedValueOnce(new Error("Blocked"));
    await notes.erase(true);
    expect(notes.deleteFailed).toBe(true);
    expect(notes.comments).toHaveLength(1);
    await notes.erase(true);
    expect(notes.deleted).toBe(true);
    expect(rows.size).toBe(0);
    expect(notes.unsaved).toBe(false);
  });

  it("can retry a failed save, then detects a stale tab and keeps its private export", async () => {
    const rows = mockStore();
    const a = new ReviewSession(),
      b = new ReviewSession();
    await a.open(fixture(), true);
    await b.open(fixture(), true);
    vi.mocked(store.writeNotes).mockRejectedValueOnce(new Error("Quota"));
    a.edit({ text: "first" });
    await settled(a);
    expect(a.issue).toBe("feedback.saveError");
    expect(a.canRetry).toBe(true);
    a.retry();
    await settled(a);
    expect(a.unsaved).toBe(false);
    b.edit({ text: "later" });
    b.finish(true);
    await settled(b);
    expect(b.issue).toBe("feedback.conflict");
    expect(b.canRetry).toBe(false);
    expect(b.unsaved).toBe(true);
    expect(b.comments[0].text).toBe("later");
    await b.erase(false);
    expect(b.deleteFailed).toBe(true);
    expect(rows.get(reviewKey(true, fixture()))).toContain("first");
    await a.erase(false);
    expect(rows.size).toBe(0);
  });
});
