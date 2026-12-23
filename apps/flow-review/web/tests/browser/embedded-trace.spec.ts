import {
  test,
  expect,
  type BrowserContext,
  type Route,
} from "@playwright/test";
import { readFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

const traceOrigin = "https://trace.trollm.invalid";
const editorOrigin = "https://editor.trollm.invalid";
const shell = fileURLToPath(
  new URL(
    "../../../../android/app/src/main/assets/embedded/trace-shell/",
    import.meta.url,
  ),
);
const dist = fileURLToPath(new URL("../../dist/", import.meta.url));
const mimeTypes: Record<string, string> = {
  html: "text/html",
  js: "text/javascript",
  css: "text/css",
  json: "application/json",
  wasm: "application/wasm",
  woff2: "font/woff2",
  png: "image/png",
  webp: "image/webp",
  svg: "image/svg+xml",
  tar: "application/x-tar",
  txt: "text/plain",
};
const mime = (name: string) =>
  mimeTypes[name.split(".").at(-1)!] || "application/octet-stream";

async function file(route: Route, root: string, name: string) {
  if (!/^[a-zA-Z0-9_-][a-zA-Z0-9_./-]*$/.test(name) || name.includes(".."))
    return route.fulfill({ status: 403 });
  try {
    await route.fulfill({
      body: await readFile(resolve(root, name)),
      contentType: mime(name),
      headers: { "Cache-Control": "no-store" },
    });
  } catch {
    await route.fulfill({ status: 404 });
  }
}

// The synthetic frame reproduces the pinned loader's invisible full-height
// failure overlay. Only the actual shell runs the stream handshake and timers.
function fixture(mode: "slow" | "opacity" | "detail") {
  return `<!doctype html><style>html,body{height:100%}#app_load_failure{position:absolute;inset:0;opacity:0}</style>
    <div id="app_load_failure"><pre><div id="app_load_failure_err"></div></pre></div>
    <output id="result"></output><script>
    setTimeout(() => {
      if (${JSON.stringify(mode)} === 'opacity') document.getElementById('app_load_failure').style.opacity = '1';
      else if (${JSON.stringify(mode)} === 'detail') document.getElementById('app_load_failure_err').textContent = 'Load failed';
      else addEventListener('message', async e => {
        if (e.origin !== location.origin || e.source !== parent) return;
        if (e.data === 'PING') parent.postMessage('PONG', location.origin);
        const p = e.data?.perfetto;
        if (p) {
          const bytes = p.buffer || await new Response(p.stream).arrayBuffer();
          document.getElementById('result').textContent = new TextDecoder().decode(bytes) + ' · ' + p.localOnly + ' · ' + p.shareable;
        }
      });
    }, 1500);
    </script>`;
}

async function host(context: BrowserContext, input: Buffer, frame?: string) {
  const calls = { input: 0, cancel: 0, external: 0 };
  await context.route("**/*", async (route) => {
    const request = route.request(),
      url = new URL(request.url());
    if (url.origin === editorOrigin) {
      const name = url.pathname === "/" ? "index.html" : url.pathname.slice(1);
      return file(route, dist, name);
    }
    if (url.origin !== traceOrigin) {
      calls.external++;
      return route.abort("blockedbyclient");
    }
    if (url.pathname.startsWith("/shell/"))
      return file(route, shell, url.pathname.slice(7));
    if (url.pathname === "/input") {
      expect(request.method()).toBe("GET");
      calls.input++;
      return route.fulfill({
        body: input,
        contentType: "application/octet-stream",
      });
    }
    if (url.pathname === "/cancel") {
      expect(request.method()).toBe("POST");
      calls.cancel++;
      return route.fulfill({ body: "" });
    }
    if (frame && url.pathname === "/perfetto/")
      return route.fulfill({ body: frame, contentType: "text/html" });
    if (!frame && url.pathname.startsWith("/perfetto/")) {
      if (url.pathname.endsWith("/frontend_bundle.js")) await delay(1500);
      const name =
        url.pathname.slice(1) +
        (url.pathname.endsWith("/") ? "index.html" : "");
      return file(route, dist, name);
    }
    return route.fulfill({ status: 403 });
  });
  return calls;
}

test.use({ serviceWorkers: "block" });

test("embedded shell waits through an invisible failure overlay and streams after a delayed bootstrap", async ({
  context,
  page,
}) => {
  const calls = await host(
    context,
    Buffer.from("trace bytes"),
    fixture("slow"),
  );
  await page.goto(traceOrigin + "/shell/index.html");
  await expect(page.frameLocator("iframe").locator("#result")).toHaveText(
    "trace bytes · true · false",
  );
  await expect(page.locator("#status")).toBeHidden();
  expect(calls).toEqual({ input: 1, cancel: 0, external: 0 });
});

for (const marker of ["opacity", "detail"] as const) {
  test(`embedded shell stops its timers and cancels on actual loader ${marker} failure`, async ({
    context,
    page,
  }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    const calls = await host(context, Buffer.from("unused"), fixture(marker));
    await page.goto(traceOrigin + "/shell/index.html");
    await expect(page.locator("#status")).toContainText(
      "Perfetto could not load",
    );
    await expect(page.locator("iframe")).toHaveCount(0);
    await expect.poll(() => calls.cancel).toBe(1);
    await delay(1200); // One more watchdog interval and several ping intervals.
    expect(calls).toEqual({ input: 0, cancel: 1, external: 0 });
    expect(errors).toEqual([]);
  });
}

test("embedded shell loads the pinned viewer after a delayed real bootstrap with isolated storage", async ({
  context,
  page,
}) => {
  test.skip(
    !process.env.TROLLM_TEST_PFTRACE,
    "Supply the synthetic bridge trace used by the viewer acceptance checks",
  );
  test.setTimeout(90000);
  const calls = await host(
    context,
    await readFile(process.env.TROLLM_TEST_PFTRACE!),
  );
  const editor = await context.newPage();
  await editor.goto(editorOrigin + "/index.html");
  await editor.getByRole("button", { name: "Make a copy" }).click();
  await editor.getByLabel("Flow name").fill("Retained editor draft");
  await expect(editor.getByText("Saved on this device")).toBeVisible();
  const openTrace = async () => {
    await page.goto(traceOrigin + "/shell/index.html");
    await expect(
      page
        .frameLocator("iframe")
        .getByText(/trollm run/i)
        .first(),
    ).toBeVisible({ timeout: 45000 });
    await expect(page.locator("#status")).toBeHidden();
    await expect(worker).toBeVisible();
    await expect(node).toBeVisible();
  };
  const tracks = page
    .frameLocator("iframe")
    .locator(".pf-timeline-page__scrolling-track-tree");
  const worker = tracks.getByText(/^Worker 1 · boot segment/).first();
  const node = tracks.getByText("node", { exact: true });
  await page.setViewportSize({ width: 411, height: 788 });
  await openTrace();
  // A resize must not undo a manual collapse or ask for another stream.
  await worker.click();
  await expect(node).toBeHidden();
  await page.setViewportSize({ width: 844, height: 390 });
  await expect(worker).toBeVisible();
  await expect(node).toBeHidden();
  await page.setViewportSize({ width: 411, height: 788 });
  await expect(node).toBeHidden();
  expect(calls.input).toBe(1);
  const frame = page
    .frames()
    .find((f) => f.url().startsWith(traceOrigin + "/perfetto/"))!;
  expect(
    await frame.evaluate(
      () =>
        JSON.parse(localStorage.getItem("perfettoFeatureFlags") ?? "{}")
          .webglRendering,
    ),
  ).toBeUndefined();
  await frame.evaluate(() => {
    localStorage.setItem("test-private-query", "private query sentinel");
    sessionStorage.setItem("test-private-query", "private query sentinel");
  });
  await openTrace();
  const reopened = page
    .frames()
    .find((f) => f.url().startsWith(traceOrigin + "/perfetto/"))!;
  expect(
    await reopened.evaluate(() => [
      localStorage.getItem("test-private-query"),
      sessionStorage.getItem("test-private-query"),
    ]),
  ).toEqual([null, null]);
  await editor.reload();
  await expect(
    editor.getByRole("button", { name: /Retained editor draft/ }),
  ).toBeVisible();
  expect(calls).toEqual({ input: 2, cancel: 0, external: 0 });
});

test("the Android emulator can use Canvas 2D without changing the next viewer", async ({
  context,
  page,
}) => {
  test.skip(!process.env.TROLLM_TEST_PFTRACE, "Requires a bridge trace");
  test.setTimeout(90000);
  const calls = await host(
    context,
    await readFile(process.env.TROLLM_TEST_PFTRACE!),
  );
  for (const fallback of [true, false]) {
    await page.goto("about:blank");
    await page.goto(
      traceOrigin + "/shell/index.html" + (fallback ? "#canvas2d" : ""),
    );
    const tracks = page
      .frameLocator("iframe")
      .locator(".pf-timeline-page__scrolling-track-tree");
    await expect(tracks.getByText("node", { exact: true })).toBeVisible({
      timeout: 30000,
    });
    const frame = page
      .frames()
      .find((f) => f.url().startsWith(traceOrigin + "/perfetto/"))!;
    const renderer = await frame.evaluate(
      () =>
        JSON.parse(localStorage.getItem("perfettoFeatureFlags") ?? "{}")
          .webglRendering,
    );
    expect(renderer).toBe(fallback ? "OVERRIDE_FALSE" : undefined);
    expect(
      await page.evaluate(() => localStorage.getItem("perfettoFeatureFlags")),
    ).toBeNull();
  }
  expect(calls).toEqual({ input: 2, cancel: 0, external: 0 });
});

test("other recordings keep Perfetto's own initial groups", async ({
  context,
  page,
}) => {
  test.skip(!process.env.TROLLM_TEST_PFTRACE, "Requires a bridge trace");
  const data = await readFile(process.env.TROLLM_TEST_PFTRACE!);
  // A same-size replacement preserves protobuf field lengths and the worker
  // hierarchy while removing the trollm marker on the root track.
  const at = data.indexOf("trollm run ");
  expect(at).toBeGreaterThanOrEqual(0);
  data.write("sample run ", at, "ascii");
  const calls = await host(context, data);
  await page.goto(traceOrigin + "/shell/index.html");
  const tracks = page
    .frameLocator("iframe")
    .locator(".pf-timeline-page__scrolling-track-tree");
  const root = tracks.getByText(/^sample run /).first();
  await expect(root).toBeVisible({ timeout: 24000 });
  const worker = tracks.getByText(/^Worker 1 · boot segment/).first();
  await expect(worker).toBeHidden();
  await root.click();
  await expect(worker).toBeVisible();
  await expect(tracks.getByText("node", { exact: true })).toBeHidden();
  expect(calls).toEqual({ input: 1, cancel: 0, external: 0 });
});
