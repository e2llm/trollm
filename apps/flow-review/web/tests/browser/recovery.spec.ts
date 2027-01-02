import { expect, test, type Page } from "@playwright/test";
import { resolve } from "node:path";
import { readFile } from "node:fs/promises";
import { fixture } from "../fixture";
import manifest from "../../../../web-ui/manifest.json" with { type: "json" };

const dbName = "trollm-review-notes";
const bundle = resolve(
  "../../android/app/src/main/assets/flows/check-total.tar",
);
const comment = (page: Page) => page.getByLabel("Comment", { exact: true });
const button = (page: Page, name: string) =>
  page.getByRole("button", { name, exact: true });
const saved = (page: Page) =>
  expect(page.locator(".feedback-storage")).toContainText(
    "Saved on this device",
  );
const deleted = (page: Page) =>
  expect(page.getByText("Review notes deleted.")).toBeVisible();

async function openLocal(page: Page) {
  await page.goto("/#review");
  await page.getByLabel("Open files or tar").setInputFiles(bundle);
  await expect(
    page.getByRole("button", { name: /Flow structure checked/ }),
  ).toBeVisible();
  await page.getByRole("tab", { name: /Feedback/ }).click();
}

async function rows(page: Page) {
  return page.evaluate(
    (name) =>
      new Promise<string[]>((resolve, reject) => {
        const db = indexedDB.open(name, 1);
        db.onerror = () => reject(db.error);
        db.onsuccess = () => {
          const request = db.result
            .transaction("revisions")
            .objectStore("revisions")
            .getAll();
          request.onsuccess = () => resolve(request.result);
          request.onerror = () => reject(request.error);
          db.result.close();
        };
      }),
    dbName,
  );
}

test("local review survives closing a tab, reopens only with matching files and never autosaves the source", async ({
  page,
  context,
}) => {
  const requests: string[] = [];
  context.on("request", (req) => {
    if (req.method() !== "GET" || new URL(req.url()).pathname.includes("/api/"))
      requests.push(req.method());
  });
  await page.goto("/");
  await button(page, "Make a copy").click();
  await page.getByLabel("Flow name").fill("A separate editor draft");
  await expect(page.getByText("Saved on this device")).toBeVisible();
  await openLocal(page);
  expect(await rows(page)).toEqual([]);
  await page.getByRole("tab", { name: "Node", exact: true }).click();
  await button(page, "Comment on node").click();
  await expect(page.getByLabel("Comment target")).toHaveValue(
    "node:check-total/sum",
  );
  await page.getByLabel("Comment target").fill("A custom heading");
  await comment(page).fill("First comment");
  await button(page, "Add comment").click();
  await comment(page).fill("Unfinished\nمثال");
  await saved(page);
  const stored = await rows(page);
  expect(stored).toHaveLength(1);
  expect(stored[0]).not.toMatch(
    /excerpt|sum-cart|taskRef|local\.calculate|user_input|A separate editor draft/i,
  );
  expect(stored[0]).toContain("First comment");
  expect(stored[0]).toContain("Unfinished");
  if (
    process.env.FLOW_REVIEW_PRODUCTION ||
    process.env.FLOW_REVIEW_BROWSER_URL
  ) {
    await page.waitForFunction(() =>
      Boolean(navigator.serviceWorker.controller),
    );
    await context.setOffline(true);
  }
  await page.close();

  const reopened = await context.newPage();
  await reopened.goto("/#review");
  await expect(reopened.getByText(/This browser saves comments/)).toBeVisible();
  await expect(reopened.getByText("First comment")).toHaveCount(0);
  await reopened
    .getByLabel("Open files or tar")
    .setInputFiles(
      resolve("../../android/app/src/main/assets/flows/text-summary.tar"),
    );
  await expect(
    reopened.getByRole("tab", { name: "Feedback (0)" }),
  ).toBeVisible();
  await openLocal(reopened);
  await expect(comment(reopened)).toHaveValue("Unfinished\nمثال");
  await expect(reopened.getByText("A custom heading")).toBeVisible();
  await expect(reopened.getByText("First comment")).toBeVisible();
  await expect(reopened.getByLabel("Comment target")).toHaveValue("package");
  const dialogs: string[] = [];
  reopened.once("dialog", async (d) => {
    dialogs.push(d.message());
    await d.dismiss();
  });
  await button(reopened, "Export feedback").click();
  expect(dialogs[0]).toContain("Export without the unfinished comment?");
  await expect(comment(reopened)).toHaveValue("Unfinished\nمثال");
  reopened.once("dialog", (d) => d.accept());
  const [file] = await Promise.all([
    reopened.waitForEvent("download"),
    button(reopened, "Export comments as Markdown (1)").click(),
  ]);
  const markdown = await readFile(await file.path(), "utf8");
  expect(markdown).toContain("## A custom heading");
  expect(markdown).toContain("First comment");
  expect(markdown).toContain("sum-cart");
  expect(markdown).not.toContain("Unfinished");
  await context.setOffline(false);
  await reopened.reload();
  reopened.once("dialog", (d) => d.accept());
  await button(reopened, "Delete all review notes").click();
  await deleted(reopened);
  expect(await rows(reopened)).toEqual([]);
  await reopened.goto("/#edit");
  await expect(
    reopened.getByRole("button", { name: /A separate editor draft/ }),
  ).toBeVisible();
  expect(requests).toEqual([]);
});

test("review deletion is scoped and stale tabs cannot overwrite or recreate notes", async ({
  page,
  context,
}) => {
  await openLocal(page);
  await comment(page).fill("Initial");
  await saved(page);
  await page
    .getByLabel("Open files or tar")
    .setInputFiles(
      resolve("../../android/app/src/main/assets/flows/text-summary.tar"),
    );
  await expect(
    page.getByRole("heading", { name: "Check a total", exact: true }),
  ).toHaveCount(0);
  await page.getByRole("tab", { name: /Feedback/ }).click();
  await button(page, "Add comment").click();
  await comment(page).fill("Other revision");
  await saved(page);
  expect(await rows(page)).toHaveLength(2);
  await openLocal(page);
  const stale = await context.newPage();
  await openLocal(stale);
  await expect(stale.getByText("Initial", { exact: true })).toBeVisible();
  page.once("dialog", (d) => d.dismiss());
  await button(page, "Delete notes for this revision").click();
  expect(await rows(page)).toHaveLength(2);
  page.once("dialog", (d) => d.accept());
  await button(page, "Delete notes for this revision").click();
  await deleted(page);
  await expect(page.getByText("Initial", { exact: true })).toHaveCount(0);
  await comment(stale).fill("Changes from the stale tab");
  await expect(stale.getByText(/Another tab changed/)).toBeVisible();
  await expect(stale.locator(".feedback-storage")).toContainText(
    "Unsaved changes",
  );
  const stored = await rows(page);
  expect(stored).toHaveLength(1);
  expect(stored[0]).toContain("Other revision");
  expect(stored[0]).not.toContain("stale tab");
});

test("a blocked read protects an unsaved catalogue note on reload and review-mode changes", async ({
  page,
}) => {
  await page.addInitScript((name) => {
    const open = IDBFactory.prototype.open;
    IDBFactory.prototype.open = function (request, ...args) {
      if (request === name) throw new DOMException("Denied", "SecurityError");
      return open.call(this, request, ...args);
    };
  }, dbName);
  await page.route("**/api/packages", (r) =>
    r.fulfill({ json: { packages: [] } }),
  );
  await page.route("**/api/inspect", (r) => r.fulfill({ json: fixture() }));
  await page.goto("/#catalog");
  await page.getByLabel("Open files or tar").setInputFiles({
    name: "main.flow.yaml",
    mimeType: "text/plain",
    buffer: Buffer.from("stub"),
  });
  await page.getByRole("tab", { name: /Feedback/ }).click();
  await expect(page.getByText(/Couldn’t open saved notes/)).toBeVisible();
  await comment(page).fill("Export me");
  await button(page, "Add comment").click();
  await expect(page.locator(".feedback-storage")).toContainText(
    "Unsaved changes",
  );
  const prompts: string[] = [];
  page.on("dialog", async (d) => {
    prompts.push(d.type());
    if (d.type() === "beforeunload") await d.accept();
    else await d.dismiss();
  });
  await page.getByRole("link", { name: "Review locally" }).click();
  await expect(page).toHaveURL(/#catalog$/);
  await expect(page.getByText("Export me")).toBeVisible();
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    button(page, "Export feedback").click(),
  ]);
  expect(await readFile(await download.path(), "utf8")).toContain("Export me");
  await page.reload();
  expect(prompts).toEqual(["confirm", "beforeunload"]);
});

test("a failed write can be retried and no longer triggers a leave warning", async ({
  page,
}) => {
  await openLocal(page);
  await page.evaluate(() => {
    const add = IDBObjectStore.prototype.add;
    IDBObjectStore.prototype.add = function (...args) {
      if (this.name !== "revisions") return add.call(this, ...args);
      IDBObjectStore.prototype.add = add;
      const request = add.call(this, ...args);
      this.transaction.abort();
      return request;
    };
  });
  await comment(page).fill("Try again");
  await expect(
    page.getByText(/Changes to your notes aren’t saved/),
  ).toBeVisible();
  await button(page, "Retry saving").click();
  await saved(page);
  const prompts: string[] = [];
  page.on("dialog", async (d) => {
    prompts.push(d.type());
    await d.accept();
  });
  await page.reload();
  await openLocal(page);
  await expect(comment(page)).toHaveValue("Try again");
  expect(prompts).toEqual([]);
});

test("a review note survives all language choices without widening the phone layout", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 760 });
  await openLocal(page);
  const text = "הערה · café {revision} · 日本語";
  await comment(page).fill(text);
  await saved(page);
  const before = await rows(page);
  const picker = page.locator(".language-picker:visible");
  for (const { code, dir } of manifest.locales) {
    const messages = JSON.parse(
      await readFile("src/locales/" + code + ".json", "utf8"),
    );
    await picker.locator("summary").click();
    await picker.locator('[data-language-choice="' + code + '"]').click();
    await expect(page.locator("html")).toHaveAttribute("lang", code);
    await expect(page.locator("html")).toHaveAttribute("dir", dir);
    await expect(page.locator(".feedback textarea")).toHaveValue(text);
    await expect(page.locator(".feedback-storage")).toContainText(
      messages["editor.saved"],
    );
    await expect(button(page, messages["feedback.delete"])).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
      code,
    ).toBe(320);
  }
  expect(await rows(page)).toEqual(before);
});

test("a full notes store keeps every other revision and allows saving after space is freed", async ({
  page,
}) => {
  await openLocal(page);
  const fillStorage = (fill: boolean) =>
    page.evaluate(
      ({ name, fill }) =>
        new Promise<void>((resolve, reject) => {
          const db = indexedDB.open(name, 1);
          db.onerror = () => reject(db.error);
          db.onsuccess = () => {
            const tx = db.result.transaction("revisions", "readwrite");
            tx.oncomplete = () => resolve();
            tx.onabort = () => reject(tx.error);
            const store = tx.objectStore("revisions");
            if (fill)
              for (let i = 0; i < 128; i++)
                store.add("older-" + i, "revision-" + i);
            else store.delete("revision-0");
            db.result.close();
          };
        }),
      { name: dbName, fill },
    );
  await fillStorage(true);
  const before = await rows(page);
  await comment(page).fill("My work");
  await expect(button(page, "Retry saving")).toBeVisible();
  expect(await rows(page)).toEqual(before);
  await fillStorage(false);
  await button(page, "Retry saving").click();
  await saved(page);
  const stored = await rows(page);
  expect(stored).toHaveLength(128);
  expect(stored).toEqual(
    expect.arrayContaining(before.filter((s) => s !== "older-0")),
  );
  expect(stored.some((s) => s.includes("My work"))).toBe(true);
});
