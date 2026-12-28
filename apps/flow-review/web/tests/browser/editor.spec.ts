import { checkEditorIntroduction } from "./editor-layout";
import { expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";

function localOnly(page: Page) {
  const forbidden: string[] = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (
      !["blob:", "data:"].includes(url.protocol) &&
      (url.origin !==
        new URL(page.url() === "about:blank" ? request.url() : page.url())
          .origin ||
        url.pathname.includes("/api/") ||
        request.method() === "POST")
    )
      forbidden.push(url.pathname);
  });
  return forbidden;
}

async function save(page: Page) {
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download bundle" }).click();
  const file = await download;
  return readFile((await file.path())!);
}

test("phone editing, local drafts, preview, model switch and immutable bundle revisions", async ({
  page,
}) => {
  const requests = localOnly(page);
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto("/");
  const fits = async () =>
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(360);
  await fits();
  await checkEditorIntroduction(page);
  await page.getByRole("button", { name: "Make a copy" }).click();
  await page.getByLabel("Flow name").fill("Meeting action items");
  await page.getByLabel("Input label").fill("Meeting note");
  await page.getByLabel("Placeholder").fill("Paste notes");
  await page.getByRole("button", { name: "Instructions", exact: true }).click();
  await page
    .getByLabel("Instructions before the input")
    .fill("Who does what? Mark missing deadlines as unspecified.\n");
  await page
    .getByLabel("Sample input")
    .fill("Alice owns the report. {{ private }}");
  await expect(page.getByLabel("Rendered instructions")).toContainText(
    "Alice owns the report. {{ private }}",
  );
  await fits();
  await page.getByRole("button", { name: "Model", exact: true }).click();
  await page.getByRole("radio", { name: /Gemma 4/ }).check();
  await expect(page.locator(".model-summary")).toContainText("3.11 GB");
  await expect(page.getByText("Saved on this device")).toBeVisible();
  await fits();
  await page.reload();
  await page.getByRole("button", { name: /Meeting action items/ }).click();
  await expect(page.getByLabel("Sample input")).toHaveValue("");
  await expect(page.getByLabel("Rendered instructions")).toContainText(
    "Mark missing deadlines",
  );
  const first = await save(page);
  expect(first.toString()).toContain("Gemma 4");
  expect(first.toString()).not.toContain("Alice owns");
  expect(first.equals(await save(page))).toBeTruthy();
  await page.getByRole("button", { name: "Instructions", exact: true }).click();
  await page
    .getByLabel("Instructions before the input")
    .fill("Summarize the blockers.\n");
  expect(first.equals(await save(page))).toBeFalsy();
  await expect(
    page.getByRole("status").filter({ hasText: "Version 2" }),
  ).toBeVisible();
  await page.getByRole("button", { name: /All drafts/ }).click();
  await page.getByLabel("Choose flow bundle").setInputFiles({
    name: "personal.tar",
    mimeType: "application/x-tar",
    buffer: first,
  });
  await expect(page.getByLabel("Rendered instructions")).toContainText(
    "Who does what?",
  );
  expect(first.equals(await save(page))).toBeTruthy();
  expect(requests).toEqual([]);
});

test("complex flows stay reviewable without sending files or silently editing grants", async ({
  page,
}) => {
  const requests = localOnly(page);
  await page.goto("/");
  const file = resolve(
    "../../android/app/src/main/assets/flows/check-total.tar",
  );
  await page.getByLabel("Choose flow bundle").setInputFiles(file);
  await expect(page.getByRole("alert")).toContainText("Review only");
  await page
    .getByRole("navigation", { name: "Workspace" })
    .getByRole("link", { name: "Review", exact: true })
    .click();
  await page.getByLabel("Open files or tar").setInputFiles(file);
  await expect(
    page.getByRole("button", { name: /Flow structure checked/ }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: /All nodes/ })).toBeVisible();
  expect(requests).toEqual([]);
});

test("a storage failure preserves the download path", async ({ page }) => {
  await page.addInitScript(() =>
    Object.defineProperty(window, "indexedDB", {
      get() {
        throw new Error("blocked");
      },
    }),
  );
  await page.goto("/");
  await page.getByRole("button", { name: "Make a copy" }).click();
  await expect(page.getByText("Unsaved changes")).toBeVisible();
  expect((await save(page)).toString()).toContain("trollm.flow-bundle.v1");
});

test("retrying a failed validator download reuses the open editor", async ({
  page,
  context,
}) => {
  await context.route("**/editor/trollm-flow.wasm", (route) =>
    route.fulfill({ status: 503 }),
  );
  await page.goto("/");
  const start = page.getByRole("button", { name: "Make a copy" });
  await start.click();
  await expect(page.getByRole("alert")).toContainText(
    "Reconnect and try again",
  );
  const worker = page.workers()[0];
  expect(worker).toBeDefined();
  await context.unroute("**/editor/trollm-flow.wasm");
  await start.click();
  await expect(page.getByLabel("Rendered instructions")).not.toBeEmpty();
  expect(page.workers()[0]).toBe(worker);
  await expect(page.getByRole("alert")).toHaveCount(0);
});

test("a missing Wasm runtime leaves the starter available", async ({
  page,
}) => {
  await page.addInitScript(() =>
    Object.defineProperty(window, "WebAssembly", { value: undefined }),
  );
  await page.goto("/");
  await page.getByRole("button", { name: "Make a copy" }).click();
  await expect(
    page.getByRole("link", { name: "Download the starter" }),
  ).toHaveAttribute("download", "");
});

async function cachedTraces(page: Page) {
  return page.evaluate(async () => {
    const traces: string[] = [];
    for (const key of await caches.keys()) {
      const cache = await caches.open(key);
      for (const request of await cache.keys()) {
        const path = new URL(request.url).pathname;
        if (
          key === "cached_traces" ||
          path.includes("/_cached_traces/") ||
          path.endsWith(".pftrace")
        )
          traces.push(path);
      }
    }
    return traces;
  });
}

test("on-demand local Perfetto renders a selected run without contacting a remote host", async ({
  page,
  context,
}) => {
  test.skip(
    !process.env.TROLLM_TEST_PFTRACE,
    "Supply a synthetic bridge trace for the viewer acceptance run",
  );
  const forbidden = localOnly(page);
  const viewer: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes("/perfetto/")) viewer.push(r.url());
  });
  await page.goto("/");
  const production =
    process.env.FLOW_REVIEW_BROWSER_URL || process.env.FLOW_REVIEW_PRODUCTION;
  if (production)
    await page.waitForFunction(() =>
      Boolean(navigator.serviceWorker.controller),
    );
  await page.getByRole("link", { name: "Traces" }).click();
  expect(viewer).toHaveLength(0);
  await page
    .getByLabel("Open trace file")
    .setInputFiles(process.env.TROLLM_TEST_PFTRACE!);
  const viewerFrame = page.frameLocator("iframe");
  const tracks = viewerFrame.locator(".pf-timeline-page__scrolling-track-tree");
  await expect(tracks.getByText(/^trollm run /).first()).toBeVisible({
    timeout: 24000,
  });
  const worker = tracks.getByText(/^Worker 1 · boot segment/).first();
  await expect(worker).toBeInViewport();
  await expect(tracks.getByText("node", { exact: true })).toBeVisible();
  expect(viewer.some((url) => url.includes("trace_processor"))).toBeTruthy();
  await page.setViewportSize({ width: 844, height: 390 });
  await expect(
    page.getByRole("navigation", { name: "Workspace" }),
  ).toBeHidden();
  const area = await page.locator("iframe").boundingBox();
  expect(area?.height).toBeGreaterThan(320);
  // Match landscape Chrome with the address and system bars visible.
  // Measure the actual tracks, since a tall iframe can still clip them.
  await page.setViewportSize({ width: 914, height: 286 });
  await expect
    .poll(async () => (await tracks.boundingBox())?.height ?? 0)
    .toBeGreaterThanOrEqual(96);
  // The run and its worker should already be expanded, including on
  // narrow landscape screens. No toolbar or track click should be needed.
  await expect(worker).toBeInViewport();
  await expect(tracks.getByText("executor", { exact: true })).toBeInViewport();
  await page.setViewportSize({ width: 411, height: 788 });
  await expect(
    viewerFrame.locator(".pf-timeline-page__overview"),
  ).toBeVisible();
  await expect(viewerFrame.locator(".pf-statusbar")).toBeVisible();
  expect(forbidden).toEqual([]);
  expect(await cachedTraces(page)).toEqual([]);
  await page.getByRole("button", { name: /Close trace/ }).click();
  await expect(page.locator("iframe")).toHaveCount(0);
  await expect(
    page.getByRole("navigation", { name: "Workspace" }),
  ).toBeVisible();
  if (production) {
    // The directory URL of the iframe must survive an HTTP cache eviction.
    expect(
      await page.evaluate(async () =>
        Boolean(
          await caches.match(new URL("./perfetto/index.html", location.href)),
        ),
      ),
    ).toBe(true);
    await context.setOffline(true);
    try {
      await page.reload({ waitUntil: "domcontentloaded" });
      await page
        .getByLabel("Open trace file")
        .setInputFiles(process.env.TROLLM_TEST_PFTRACE!);
      await expect(page.frameLocator("iframe").locator("body")).toContainText(
        "trollm run",
        { timeout: 24000 },
      );
      expect(await cachedTraces(page)).toEqual([]);
    } finally {
      await context.setOffline(false);
    }
  }
});

test("Perfetto keeps a buffered recording out of the trace cache", async ({
  page,
}) => {
  test.skip(
    !process.env.TROLLM_TEST_PFTRACE,
    "Supply a synthetic bridge trace",
  );
  const forbidden = localOnly(page);
  await page.addInitScript(() => {
    window.addEventListener("message", (event) => {
      if (
        event.source === parent &&
        event.data?.perfetto?.buffer instanceof ArrayBuffer
      )
        document.documentElement.dataset.bufferReceived = "true";
    });
  });
  await page.goto("/#traces");
  // Emulate a browser without transferable streams in the sender only.
  await page.evaluate(() => {
    Object.defineProperty(window, "ReadableStream", { value: undefined });
  });
  await page
    .getByLabel("Open trace file")
    .setInputFiles(process.env.TROLLM_TEST_PFTRACE!);
  const frame = page.frameLocator("iframe");
  await expect(frame.locator("body")).toContainText("trollm run", {
    timeout: 24000,
  });
  await expect(frame.locator("html")).toHaveAttribute(
    "data-buffer-received",
    "true",
  );
  expect(await cachedTraces(page)).toEqual([]);
  await page.getByRole("button", { name: /Close trace/ }).click();
  expect(await cachedTraces(page)).toEqual([]);
  expect(forbidden).toEqual([]);
});

test("a viewer load failure leaves unrelated site storage private and intact", async ({
  page,
}) => {
  await page.addInitScript(() =>
    localStorage.setItem("test-setting", "private-example-123"),
  );
  await page.route("**/frontend_bundle.js", (route) => route.abort());
  await page.goto("/perfetto/index.html");
  await expect(page.locator("#app_load_failure_err")).toContainText(
    "Failed to load",
  );
  await expect(page.locator("#app_load_failure")).toContainText(
    "Your saved trace is unchanged",
  );
  await expect(page.locator("body")).not.toContainText("private-example-123");
  await expect(page.locator("a[href^='javascript:']")).toHaveCount(0);
  expect(await page.evaluate(() => localStorage.getItem("test-setting"))).toBe(
    "private-example-123",
  );
});

test("an installed editor reopens a local draft offline without caching private data", async ({
  page,
  context,
}) => {
  test.skip(
    !process.env.FLOW_REVIEW_BROWSER_URL && !process.env.FLOW_REVIEW_PRODUCTION,
    "Production service worker test",
  );
  await page.goto("/");
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  await page.getByRole("button", { name: "Make a copy" }).click();
  await page.getByLabel("Flow name").fill("Offline briefing");
  await expect(page.getByText("Saved on this device")).toBeVisible();
  await context.setOffline(true);
  try {
    await page.reload({ waitUntil: "domcontentloaded" });
    await page.getByRole("button", { name: /Offline briefing/ }).click();
    await expect(page.getByLabel("Flow name")).toHaveValue("Offline briefing");
    const bundle = await save(page);
    expect(bundle.toString()).toContain("Offline briefing");
    await page.locator(".language-picker summary").click();
    await page.locator('[data-language-choice="he"]').click();
    await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
    await page.locator(".language-picker summary").click();
    await page.locator('[data-language-choice="en"]').click();
    expect((await save(page)).equals(bundle)).toBe(true);
    const paths = await page.evaluate(async () => {
      const keys = await caches.keys();
      const urls = await Promise.all(
        keys.map(async (key) =>
          (await (await caches.open(key)).keys()).map(
            (r) => new URL(r.url).pathname,
          ),
        ),
      );
      return urls.flat();
    });
    expect(
      paths.some((p) => p.endsWith("/editor/trollm-flow.wasm")),
    ).toBeTruthy();
    expect(
      paths.filter(
        (p) =>
          p.includes("/api/") ||
          p.includes("/perfetto/") ||
          p.endsWith(".pftrace"),
      ),
    ).toEqual([]);
  } finally {
    await context.setOffline(false);
  }
});

test("a static site with no catalogue cannot submit an inspection", async ({
  page,
}) => {
  await page.route("**/api/packages", (route) =>
    route.fulfill({ status: 404, body: "" }),
  );
  await page.goto("/#catalog");
  await expect(page.getByRole("alert")).toContainText("unavailable");
  await expect(page.getByLabel("Open files or tar")).toBeDisabled();
  await expect(page.getByLabel("Open folder")).toBeDisabled();
  await page.getByRole("link", { name: "Review locally" }).click();
  await expect(page.getByLabel("Open files or tar")).toBeEnabled();
});
