import { expect, test, type Page } from "@playwright/test";
import manifest from "../../../../web-ui/manifest.json" with { type: "json" };
import { readFile } from "node:fs/promises";
import { extname, resolve, sep } from "node:path";
import type { Bootstrap, ConnectionStatus, Flow, ModelStatus, PerfettoInfo, Run } from "../../src/api";

const flow: Flow = {
  sha256: "a".repeat(64),
  id: "text-summary",
  title: "Summarize text",
  description: "Write a short summary using a local model.",
  version: 1,
  setup: { input: { label: "Short text to summarize" }, connections: {} },
};
const browserFlow: Flow = {
  sha256: "b".repeat(64),
  id: "browser-summary",
  title: "Browse and summarize",
  description: "Read a page in a connected browser.",
  version: 1,
  setup: {
    input: {
      label: "Browser request",
      fields: [
        { key: "url", label: "Page URL", required: true, kind: "url", maxLength: 2048 },
        { key: "question", label: "Question", required: false, kind: "text", maxLength: 80 },
      ],
    },
    connections: {},
  },
};
const runId = "11111111-2222-4333-8444-555555555555";
const report = "The supplied passage describes a locally run workflow.\n<img src=x onerror=alert(1)>";
const simulatedToken = "simulated-session";
const model: ModelStatus = {
  slot: "coder", name: "Example model", url: "https://models.example.org/weights",
  sha256: "c".repeat(64), sizeBytes: 104857600, downloadedBytes: 104857600, status: "ready",
};
const available: ConnectionStatus = {
  name: "browser", url: "https://mcp.example.org/mcp", mode: "unavailable",
  connected: false, pending: false, status: "Sign in or add a token.",
};

async function simulate(page: Page, backend: Bootstrap["backend"] = "stub", connectedFlow = browserFlow) {
  const state = {
    needsSetup: true,
    models: [{ ...model }],
    connection: { ...available },
    toolCheckId: undefined as string | undefined,
    checks: [] as { name: string; selection: string }[],
    run: undefined as Run | undefined,
    trace: undefined as PerfettoInfo | undefined,
    traceDeletes: 0,
    traceReads: 0,
    traceBytes: undefined as Buffer | undefined,
    loseResponse: false,
    omitRegistry: false,
    starts: [] as { requestId: string; flowSha256: string; input: string }[],
    actions: [] as string[],
    modelActions: [] as string[],
    connectionSaves: [] as { url: string; mode: string; token?: string }[],
    after: [] as number[],
  };

  await page.route("**/api/**", async (route) => {
    const req = route.request();
    const method = req.method();
    const url = new URL(req.url());
    const path = url.pathname;
    const reply = (json: unknown, status = 200) => route.fulfill({ json, status });

    if (path === "/api/bootstrap") return reply({ backend, needsSetup: state.needsSetup, version: "1.1.0" });
    if (path === "/api/session" && method === "POST") {
      state.needsSetup = false;
      return reply({ token: simulatedToken });
    }
    if (req.headers()["authorization"] !== `Bearer ${simulatedToken}`) {
      return reply({ error: { code: "SESSION_REQUIRED", message: "Unlock required." } }, 401);
    }
    expect(req.url()).not.toContain(simulatedToken);
    if (path === "/api/flows") return reply({ flows: [flow, connectedFlow] });
    if (path === "/api/session" && method === "DELETE") return reply({});
    if (path === "/api/flows/import") {
      expect(method).toBe("POST");
      expect(req.headers()["content-type"]).toBe("application/x-tar");
      return reply({ flow });
    }
    if (path === `/api/flows/${flow.sha256}/inspect`) return reply({
      diagnostics: [], files: [{ path: "summarize.md", content: "<a href=javascript:alert(1)>Prompt</a>" }],
      plans: [{ id: flow.id, entryStep: "summary", nodes: { summary: { kind: "task", taskRef: "write" } } }],
      registry: { tasks: { write: { model: "coder", prompt: "summarize.md", tools: [] } } },
    });
    if (path === `/api/flows/${browserFlow.sha256}/inspect`) return reply({
      diagnostics: state.omitRegistry
        ? [{ level: "warning", message: "Some source details exceed the inspection limit." }]
        : [],
      files: [],
      plans: [{
        id: browserFlow.id,
        entryStep: "read",
        nodes: {
          read: { kind: "task", taskRef: "read-browser" },
          items: { kind: "foreach", body: { flowRef: "read-item" }, between: { flowRef: "return-to-list" } },
          finished: { kind: "end", outcome: "succeeded" },
        },
      }],
      registry: state.omitRegistry ? null : { tasks: { "read-browser": { tools: ["e2llm.read_page"] } } },
    });
    if (path === `/api/flows/${flow.sha256}` || path === `/api/flows/${connectedFlow.sha256}`) {
      const selected = path.endsWith(connectedFlow.sha256) ? connectedFlow : flow;
      const connections = selected === connectedFlow ? [state.connection] : [];
      const canStart = state.models.every((model) => model.status === "ready") && connections.every((item) => item.connected);
      const toolCheckIds = selected === connectedFlow && state.toolCheckId ? { browser: state.toolCheckId } : {};
      return reply({ flow: selected, models: state.models, connections, canStart, toolCheckIds, blockers: canStart ? [] : ["Finish model or connection setup."] });
    }
    if (/^\/api\/flows\/[^/]+\/models\/coder\/(download|pause)$/.test(path) && method === "POST") {
      const action = path.endsWith("/pause") ? "pause" : "download";
      state.modelActions.push(action);
      state.models = [{ ...model, status: action === "pause" ? "paused" : "downloading", downloadedBytes: model.sizeBytes / 2 }];
      return reply({ models: state.models });
    }
    if (path === `/api/flows/${connectedFlow.sha256}/check-tools` && method === "POST") {
      state.checks.push(req.postDataJSON());
      return reply({
        status: "attention", issue: null, protocol: "2026-07-28", checkedAt: 1234567890,
        tools: [{
          name: "read_page", visible: true, changed: true, invalid: false, arguments: ["tenant"], headers: [],
          review: false, hints: { readOnlyHint: true },
        }],
      });
    }
    if (path === "/api/connections/browser/oauth/start" && method === "POST") {
      expect(req.postDataJSON()).toEqual({ url: available.url });
      state.connection = { ...available, pending: true, status: "Waiting for browser sign-in." };
      return reply({ authorizationUrl: "https://auth.example.org/sign-in" });
    }
    if (path === "/api/connections/browser" && method === "PUT") {
      state.connectionSaves.push(req.postDataJSON());
      state.connection = { ...available, mode: "bearer", connected: true, status: "Available." };
      return reply({ connection: state.connection });
    }
    if (path === "/api/runs" && method === "GET") return reply({ runs: state.run ? [state.run] : [] });
    if (path === "/api/runs" && method === "POST") {
      const start = req.postDataJSON();
      state.starts.push(start);
      state.run = {
        id: runId, flowSha256: start.flowSha256,
        phase: state.loseResponse ? "succeeded" : "running",
        workerActive: !state.loseResponse,
        canResume: false,
        report: state.loseResponse ? report : undefined,
        activity: "Writing a summary",
        lastSeq: 2,
      };
      return state.loseResponse ? route.abort("failed") : reply({ id: runId, phase: state.run.phase });
    }
    if (path === `/api/runs/${runId}/perfetto/info`) {
      return reply(state.trace ?? { workers: 0, unavailable: false });
    }
    if (path === `/api/runs/${runId}/perfetto` && state.trace) {
      if (method === "DELETE") {
        state.traceDeletes++;
        state.trace = undefined;
        return reply({ deleted: true });
      }
      expect(req.headers().accept).toBe("application/octet-stream");
      state.traceReads++;
      return route.fulfill({ body: state.traceBytes ?? Buffer.from([10, 2, 64, 1]), contentType: "application/octet-stream" });
    }
    if (path === `/api/runs/${runId}` && state.run) {
      const after = Number(url.searchParams.get("after"));
      state.after.push(after);
      return reply({
        run: state.run,
        events: after === 0 ? [{ seq: 1, type: "note", text: "<b>First update</b>" }]
          : after === 1 ? [{ seq: 2, type: "note", text: "Second update" }] : [],
        hasMore: after === 0,
        nextSeq: after === 0 ? 1 : 2,
      });
    }
    if (path === `/api/runs/${runId}/action` && state.run && method === "POST") {
      const { action } = req.postDataJSON();
      state.actions.push(action);
      state.run = {
        ...state.run,
        phase: action === "pause" ? "paused" : "succeeded",
        workerActive: action === "pause",
        canResume: action === "pause",
        report: action === "resume" ? report : undefined,
        error: undefined,
        activity: undefined,
      };
      return reply({ run: state.run });
    }
    return reply({ error: { message: "Unexpected simulated request." } }, 404);
  });
  return state;
}

async function setup(page: Page, modelLabel = "Simulated models") {
  await page.goto("/");
  const passphrase = page.getByLabel("New passphrase", { exact: true });
  await expect(passphrase).toHaveAccessibleDescription("Use a long, unique passphrase.");
  await passphrase.fill("simulated vault passphrase");
  await page.getByLabel("Confirm passphrase", { exact: true }).fill("simulated vault passphrase");
  await page.getByRole("button", { name: "Create passphrase" }).click();
  await expect(page.getByRole("heading", { name: "Flow library" })).toBeVisible();
  await expect(page.getByText(modelLabel, {exact: true})).toBeVisible();
}

test("color theme follows the system or the saved local choice", async ({ page }) => {
  await simulate(page);
  await page.emulateMedia({ colorScheme: "dark" });
  await setup(page);
  const theme = page.getByRole("combobox", { name: "Color theme" });
  const root = page.locator("html");
  await expect(theme).toHaveValue("system");
  await expect(root).toHaveCSS("background-color", "rgb(23, 18, 23)");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(root).toHaveCSS("background-color", "rgb(255, 246, 249)");
  await theme.selectOption("dark");
  await page.reload();
  await expect(theme).toHaveValue("dark");
  await expect(root).toHaveCSS("background-color", "rgb(23, 18, 23)");
  await theme.selectOption("light");
  await expect(root).toHaveCSS("background-color", "rgb(255, 246, 249)");
  await page.setViewportSize({ width: 360, height: 760 });
  await expect(theme).toBeVisible();
  expect(await root.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true);
});

test("simulated library, inspected source, explicit run, pause, resume and saved report", async ({ page, context }) => {
  const state = await simulate(page);
  await setup(page);
  await page.getByRole("link", { name: "Open Summarize text" }).click();
  await page.getByLabel("Short text to summarize").fill("Input for the local workflow.");
  await page.getByRole("link", { name: "Inspect flow" }).click();
  await page.getByText("summary · Entry step").click();
  await expect(page.getByText("None declared.")).toBeVisible();
  await page.getByLabel("Source file").selectOption("summarize.md");
  await expect(page.locator("pre")).toHaveText("<a href=javascript:alert(1)>Prompt</a>");
  await expect(page.locator("pre a")).toHaveCount(0);
  await page.getByRole("link", { name: "Prepare flow" }).click();
  await expect(page.getByLabel("Short text to summarize")).toHaveValue("Input for the local workflow.");
  expect(state.starts).toHaveLength(0);

  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page.getByText("Writing a summary")).toBeVisible();
  expect(state.starts).toHaveLength(1);
  expect(state.starts[0]).toEqual({
    flowSha256: flow.sha256,
    input: "Input for the local workflow.",
    requestId: expect.stringMatching(/^[a-f0-9-]{36}$/),
  });
  await page.getByRole("button", { name: "Pause run" }).click();
  await expect(page.getByText("Paused", { exact: true })).toBeVisible();
  expect(state.actions).toEqual(["pause"]);
  await page.reload();
  await expect(page.getByText("Paused", { exact: true })).toBeVisible();
  expect(state.actions).toEqual(["pause"]);
  await page.getByRole("button", { name: "Resume run" }).click();

  await expect(page.locator(".report-text")).toHaveText(report);
  await expect(page.locator(".report-text img")).toHaveCount(0);
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.getByRole("button", { name: "Copy report" }).click();
  await expect(page.getByText("Report copied.")).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(report);
  await page.getByText("Technical activity").click();
  await expect(page.getByText("<b>First update</b>")).toBeVisible();
  await expect(page.getByText("Second update")).toBeVisible();
  expect(state.after).toContain(1);

  await page.getByRole("link", { name: "Run history" }).click();
  await expect(page.getByText("Completed", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Summarize text" }).click();
  await expect(page.getByRole("heading", { name: "Run report" })).toBeVisible();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Unlock trollm" })).toBeVisible();
});

test("tool recording is a fresh explicit choice on Start", async ({ page }) => {
  const state = await simulate(page);
  state.connection = { ...state.connection, connected: true };
  await setup(page);
  await page.getByRole("link", { name: "Open Browse and summarize" }).click();
  const recording = page.getByRole("checkbox", { name: "Save tool calls for replay" });
  await expect(recording).not.toBeChecked();
  await expect(recording).toHaveAccessibleDescription(/can contain private data/);
  await recording.check();
  await page.getByRole("link", { name: "Inspect flow" }).click();
  await page.getByRole("link", { name: "Prepare flow" }).click();
  await expect(recording).not.toBeChecked();
  expect(state.starts).toHaveLength(0);
  await page.getByLabel("Page URL").fill("https://example.org/public-page");
  await recording.check();
  await page.getByRole("button", { name: "Start run" }).click();
  await expect.poll(() => state.starts).toHaveLength(1);
  expect(state.starts[0]).toMatchObject({
    flowSha256: browserFlow.sha256,
    recordToolCalls: true,
  });
});

test("a Perfetto trace is opt-in, downloadable from history and removable by confirmation", async ({ page }) => {
  const state = await simulate(page);
  await setup(page);
  await page.getByRole("link", { name: "Open Summarize text" }).click();
  const capture = page.getByRole("checkbox", { name: "Record a Perfetto trace" });
  await expect(capture).not.toBeChecked();
  await capture.check();
  await page.getByLabel("Short text to summarize").fill("Capture a timeline.");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page.getByText("Writing a summary")).toBeVisible();
  expect(state.starts[0]).toMatchObject({ recordPerfetto: true });
  expect(state.starts[0]).not.toHaveProperty("recordToolCalls");
  const save = page.getByRole("button", { name: "Download Perfetto trace" });
  await expect(save).toHaveCount(0);
  state.run = { ...state.run!, phase: "succeeded", workerActive: false, report };
  state.trace = {
    workers: 2, bytes: 123, incompleteWorkers: 1, droppedBoundaries: 3, droppedPolls: 5,
    active: false, unavailable: false,
  };
  await page.getByRole("link", { name: "Run history" }).click();
  await page.getByRole("link", { name: "Summarize text", exact: true }).click();
  await expect(page.getByText(/Partial trace.*Known dropped events 3/)).toBeVisible();
  const pending = page.waitForEvent("download");
  await save.click();
  const download = await pending;
  expect(download.suggestedFilename()).toBe(`trollm-${runId}.pftrace`);
  expect(await download.failure()).toBeNull();
  await page.getByRole("button", { name: "Delete trace…" }).click();
  expect(state.traceDeletes).toBe(0);
  await page.getByRole("button", { name: "Delete trace", exact: true }).click();
  await expect(save).toHaveCount(0);
  expect(state.traceDeletes).toBe(1);
});

test("flows can disable Perfetto recording", async ({ page }) => {
  const limited: Flow = { ...browserFlow, setup: { ...browserFlow.setup!, diagnosticCapture: "off" } };
  await simulate(page, "stub", limited);
  await setup(page);
  await page.getByRole("link", { name: "Open Browse and summarize" }).click();
  await expect(page.getByLabel("Page URL")).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Record a Perfetto trace" })).toHaveCount(0);
});

test("simulated inspection marks omitted tool grants and child plans as unavailable", async ({ page }) => {
  const state = await simulate(page);
  await setup(page);
  await page.getByRole("link", { name: "Open Browse and summarize" }).click();
  await page.getByRole("link", { name: "Inspect flow" }).click();
  await page.getByText("read · Entry step").click();
  await expect(page.getByText("e2llm.read_page", { exact: true })).toBeVisible();

  state.omitRegistry = true;
  await page.reload();
  await page.getByText("read · Entry step").click();
  await expect(page.getByText("Tool permissions unavailable in this inspection.")).toBeVisible();
  await expect(page.getByText("None declared.")).toHaveCount(0);
  await page.getByText("items", { exact: true }).click();
  await expect(page.getByText("Per-item flow · read-item · Details unavailable")).toBeVisible();
  await expect(page.getByText("Between-item flow · return-to-list · Details unavailable")).toBeVisible();
  await page.getByText("finished", { exact: true }).click();
  await expect(page.getByText("Ends the flow · succeeded")).toBeVisible();
  await expect(page.getByText("Granted tools")).toHaveCount(0);
});

test("simulated recovery offers Resume only when the server admits it", async ({ page }) => {
  const state = await simulate(page);
  state.run = {
    id: runId, flowSha256: flow.sha256, phase: "interrupted",
    workerActive: false, canResume: false, lastSeq: 2,
  };
  await setup(page);
  await page.getByRole("link", { name: "History", exact: true }).click();
  await page.getByRole("link", { name: "Summarize text", exact: true }).click();
  const resume = page.getByRole("button", { name: "Resume run" });
  await expect(page.getByText("The run stopped before it finished.")).toBeVisible();
  await expect(resume).toHaveCount(0);

  state.run = { ...state.run, phase: "failed", error: "The worker stopped." };
  await page.reload();
  await expect(page.getByText("The worker stopped.", { exact: true })).toBeVisible();
  await expect(resume).toHaveCount(0);

  state.run = { ...state.run, canResume: true };
  await page.reload();
  await expect(page.getByText("Saved progress is available.")).toBeVisible();
  await expect(resume).toBeEnabled();
  expect(state.actions).toEqual([]);
  await resume.click();
  await expect(page.getByRole("heading", { name: "Run report" })).toBeVisible();
  expect(state.actions).toEqual(["resume"]);
});

test("simulated lost Start response remains fenced across reload and history is recoverable", async ({ page }) => {
  const state = await simulate(page);
  state.loseResponse = true;
  await setup(page);
  await page.getByRole("link", { name: "Open Summarize text" }).click();
  await page.getByLabel("Short text to summarize").fill("Sensitive simulated input.");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page.getByRole("heading", { name: "Start could not be confirmed" })).toBeVisible();
  const saved = await page.evaluate(() => JSON.parse(sessionStorage.getItem("trollm.desktop.pending-start") ?? "{}"));
  expect(saved).toEqual({ requestId: state.starts[0].requestId, flowSha256: flow.sha256 });

  await page.reload();
  await expect(page.getByRole("link", { name: "Summarize text" })).toBeVisible();
  expect(state.starts).toHaveLength(1);
  await page.getByRole("link", { name: "Summarize text" }).click();
  await expect(page.locator(".report-text")).toHaveText(report);

  await page.getByRole("link", { name: "Flows", exact: true }).click();
  await page.getByRole("link", { name: "Open Summarize text" }).click();
  await expect(page.getByRole("button", { name: "Start run" })).toBeDisabled();
  await page.getByRole("link", { name: "Open run history" }).click();
  await page.getByRole("button", { name: "I reviewed the history" }).click();
  await page.getByRole("button", { name: "Allow new starts" }).click();
  await expect(page.getByRole("heading", { name: "Start could not be confirmed" })).toHaveCount(0);
  expect(state.starts).toHaveLength(1);
});

test("the regular native build identifies its local engines", async ({page}) => {
  await simulate(page, "bitnet");
  await setup(page, "Local models · llama.cpp and BitNet");
});

test("local weights show a copyable LTR path when the instructions change language", async ({ page }) => {
  const state = await simulate(page);
  const file = `models/${model.sha256}-${model.sizeBytes}.gguf`;
  state.models = [{ ...model, status: "local-file", url: `urn:sha256:${model.sha256}`,
    error: `Place this verified GGUF in the desktop data directory at ${file}.` }];
  await page.setViewportSize({ width: 320, height: 730 });
  await setup(page);
  await page.getByRole("link", {name: "Open Summarize text"}).click();
  const path = page.locator('.requirements bdi[dir="ltr"] code');
  await expect(path).toHaveText(file);
  const hint = page.getByText("Place the verified GGUF file", { exact: false });
  await expect(hint).toBeVisible();
  await chooseLanguage(page, "he");
  await expect(hint).toHaveCount(0);
  await expect(page.getByText(/Place this verified GGUF/)).toHaveCount(0);
  await expect(path).toHaveText(file);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  expect(state.modelActions).toEqual([]);
});

test("an unsupported local engine exposes its reason without a download action", async ({page}) => {
  const state = await simulate(page);
  state.models = [{...model, status: "unsupported", error: "This build does not include the BitNet I2_S engine."}];
  await setup(page);
  await page.getByRole("link", {name: "Open Summarize text"}).click();
  await expect(page.getByText("Engine unavailable", {exact: true})).toBeVisible();
  await expect(page.getByText("This build does not include the BitNet I2_S engine.")).toBeVisible();
  await expect(page.getByRole("button", {name: /download model/i})).toHaveCount(0);
  expect(state.modelActions).toEqual([]);
});

test("simulated preparation renders dynamic input, download progress and service setup", async ({ page }) => {
  const state = await simulate(page);
  state.models = [{ ...model, status: "missing", downloadedBytes: 0 }];
  await setup(page);
  await page.getByRole("link", { name: "Open Browse and summarize" }).click();
  await page.getByLabel("Page URL").fill("ftp://example.org/");
  await page.getByLabel("Question").fill("What happened?");
  await expect(page.getByRole("button", { name: "Start run" })).toBeDisabled();
  await page.getByRole("button", { name: "Download model" }).click();
  await expect(page.getByRole("progressbar", { name: "Download progress for Example model" })).toBeVisible();
  await expect(page.getByText("50% · 50 MiB of 100 MiB")).toBeVisible();
  await page.getByRole("button", { name: "Pause download" }).click();
  await page.getByRole("button", { name: "Resume download" }).click();
  expect(state.modelActions).toEqual(["download", "pause", "download"]);
  state.models = [{ ...model }];

  await page.getByRole("button", { name: "Sign in with browser" }).click();
  await expect(page.getByRole("link", { name: "Open sign-in page" })).toHaveAttribute("href", "https://auth.example.org/sign-in");
  await page.getByText("Manual connection").click();
  await page.getByLabel("Bearer token", { exact: true }).fill("test-simulated-credential");
  await page.getByRole("button", { name: "Save connection" }).click();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  expect(state.connectionSaves).toEqual([{ url: available.url, mode: "bearer", token: "test-simulated-credential" }]);
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page.getByText("Enter an HTTP or HTTPS URL without embedded credentials.")).toBeVisible();
  expect(state.starts).toHaveLength(0);
  await page.getByLabel("Page URL").fill("https://example.org/");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page.getByText("Writing a summary")).toBeVisible();
  expect(JSON.parse(state.starts[0].input)).toEqual({ url: "https://example.org/", question: "What happened?" });
});

test("checking tools is explicit, advisory and scoped to the current credential", async ({ page }) => {
  const state = await simulate(page);
  state.toolCheckId = "d".repeat(64);
  state.connection = { ...available, mode: "bearer", connected: true, status: "Available." };
  await setup(page);
  await page.getByRole("link", { name: "Open Browse and summarize" }).click();
  const check = page.getByRole("button", { name: "Check connected tools" });
  await expect(check).toBeVisible();
  await expect(page.getByText(/Check the tool list at .*mcp.example.org/)).toBeVisible();
  expect(state.checks).toHaveLength(0);
  await check.click();
  const marker = page.getByText("Needs attention", { exact: true });
  await expect(marker).toBeVisible();
  await expect(page.getByText(/MCP 2026-07-28/)).toBeVisible();
  await expect(page.getByText("tenant", { exact: true })).toBeVisible();
  await expect(page.getByText("readOnlyHint=true", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Start run" })).toBeEnabled();
  expect(state.checks).toEqual([{ name: "browser", selection: state.toolCheckId }]);
  state.toolCheckId = "e".repeat(64);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(marker).toHaveCount(0);
  await expect(check).toBeVisible();
  expect(state.checks).toHaveLength(1);
  expect(state.connectionSaves).toHaveLength(0);
  expect(state.starts).toHaveLength(0);
});

test("simulated OAuth clears completed links and shows a fresh link during re-sign-in", async ({ page, context }) => {
  const state = await simulate(page);
  await setup(page);
  await page.getByRole("link", { name: "Open Browse and summarize" }).click();

  const saved = { ...available, connected: true, mode: "oauth" as const, status: "OAuth account connected." };
  let result = "connected";
  await context.route("https://auth.example.org/sign-in", (route) => {
    state.connection = saved;
    const callback = new URL(`/?oauth=${result}`, page.url()).href;
    return route.fulfill({ status: 302, headers: { location: callback } });
  });
  const link = page.getByRole("link", { name: "Open sign-in page" });
  const startSignIn = page.getByRole("button", { name: "Sign in with browser" });
  const savedStatus = page.getByText("OAuth account connected.", { exact: true });
  const authorizationAnchor = page.locator('a[href="https://auth.example.org/sign-in"]');

  async function finishSignIn(callbackHeading: string) {
    await expect(page.getByText("Waiting for browser sign-in.", { exact: true })).toBeVisible();
    await expect(link).toBeVisible();
    const popupPromise = page.waitForEvent("popup");
    await link.click();
    const popup = await popupPromise;
    await expect(popup.getByRole("heading", { name: callbackHeading })).toBeVisible();
    await popup.close();
    await expect(savedStatus).toBeVisible();
    await expect(authorizationAnchor).toHaveCount(0);
    await expect(page.getByText("Open the sign-in page in a new tab", { exact: false })).toHaveCount(0);
  }

  await startSignIn.click();
  await finishSignIn("Connection saved");

  result = "failed";
  await page.getByText("Manage connection", { exact: true }).click();
  await startSignIn.click();
  await finishSignIn("Sign-in could not be completed");
  expect(state.connectionSaves).toHaveLength(0);
  expect(state.starts).toHaveLength(0);
});

test("verified public preparation displays its fixed endpoint without connection controls", async ({ page }) => {
  const endpoint = "https://public.example.org/mcp";
  const publicFlow: Flow = {
    ...browserFlow,
    title: "Read public documentation",
    setup: {
      ...browserFlow.setup,
      connections: { browser: { url: endpoint, auth: "anonymous" } },
    },
  };
  const state = await simulate(page, "stub", publicFlow);
  state.connection = {
    name: "browser", url: endpoint, mode: "anonymous", connected: true, pending: false,
    status: "No sign-in required",
  };
  await setup(page);
  await page.getByRole("link", { name: "Open Read public documentation" }).click();
  const connections = page.getByRole("region", { name: "Service connections" });
  await expect(connections.getByText("No sign-in required", { exact: true })).toBeVisible();
  await expect(connections.getByText(endpoint, { exact: true })).toBeVisible();
  await expect(connections.locator("details, input, select, button, a")).toHaveCount(0);
  await page.getByLabel("Page URL").fill("https://public.example.org/docs");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page.getByText("Writing a summary")).toBeVisible();
  expect(state.connectionSaves).toHaveLength(0);
  expect(state.starts[0].flowSha256).toBe(publicFlow.sha256);
});

test("simulated import sends the tar directly and opens the installed flow", async ({ page }) => {
  await simulate(page);
  await setup(page);
  await page.getByRole("link", { name: "Import flow" }).click();
  await page.getByLabel("Flow bundle").setInputFiles({
    name: "simulated.tar", mimeType: "application/x-tar", buffer: Buffer.from("simulated fixture"),
  });
  await page.getByRole("button", { name: "Import bundle" }).click();
  await expect(page.getByRole("heading", { name: "Summarize text", exact: true })).toBeVisible();
});

async function traceHistory(page: Page, embedded = true) {
  const state = await simulate(page);
  await setup(page);
  await page.getByRole("link", { name: "Open Summarize text" }).click();
  await page.getByLabel("Short text to summarize").fill("Only the timing data goes to the viewer.");
  await page.getByRole("checkbox", { name: "Record a Perfetto trace" }).check();
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page.getByText("Writing a summary")).toBeVisible();
  state.run = { ...state.run!, phase: "succeeded", workerActive: false, report };
  state.trace = {
    workers: 1, bytes: 4, incompleteWorkers: 0, droppedBoundaries: 0,
    droppedPolls: 0, active: false, unavailable: false,
    viewerUrl: "https://viewer.example.org/perfetto/", viewerEmbedded: embedded,
  };
  await page.getByRole("link", { name: "Run history" }).click();
  await page.getByRole("link", { name: "Summarize text", exact: true }).click();
  await expect(page.getByRole("button", { name: "Download Perfetto trace" })).toBeVisible();
  return state;
}

test("Perfetto receives a chosen trace in the paired sandboxed frame", async ({ page, context }) => {
  const state = await traceHistory(page);
  await context.addCookies([{ name: "desktop-test", value: "unused-synthetic-cookie", url: new URL(page.url()).origin }]);
  let navigations = 0;
  await context.route("https://viewer.example.org/**", async route => {
    navigations++;
    const req = route.request();
    expect(req.url()).toBe(state.trace?.viewerUrl);
    const headers = await req.allHeaders();
    expect(headers.authorization).toBeUndefined();
    expect(headers.cookie).toBeUndefined();
    expect(headers.referer).toBeUndefined();
    await route.fulfill({contentType:"text/html",body: '<!doctype html><body><script>' +
      'window.onmessage=async e=>{' +
      'if(e.data==="PING"){e.source.postMessage("PONG",e.origin);return}' +
      'const trace=e.data.perfetto;const bytes=new Uint8Array(trace.buffer??await new Response(trace.stream).arrayBuffer());' +
      'document.body.textContent=JSON.stringify({trace,bytes:[...bytes],opener:window.opener!==null,referrer:document.referrer})}' +
      '</script></body>'});
  });
  const view = page.getByRole("button", { name: "View in Perfetto" });
  await expect(view).toBeVisible();
  expect(navigations).toBe(0);
  expect(state.traceReads).toBe(0);
  await view.click();
  const iframe = page.locator('iframe[title="Perfetto trace viewer"]');
  await expect(iframe).toHaveAttribute("sandbox", "allow-scripts allow-same-origin");
  await expect(iframe).toHaveAttribute("referrerpolicy", "no-referrer");
  const target = iframe.contentFrame();
  await expect(target.locator("body")).toContainText('"bytes":[10,2,64,1]');
  const text = await target.locator("body").innerText();
  expect(text).not.toContain(simulatedToken);
  expect(text).not.toContain(runId);
  expect(text).not.toContain("Only the timing");
  expect(text).toContain('"opener":false');
  expect(text).toContain('"referrer":""');
  expect(navigations).toBe(1);
  expect(state.traceReads).toBe(1);
  await page.getByRole("button", { name: "Close viewer" }).click();
  await expect(iframe).toHaveCount(0);
});

test("an unrelated window on the approved origin and a redirected frame cannot release a trace", async ({ page, context }) => {
  const state = await traceHistory(page);
  let redirect = false;
  await context.route("https://viewer.example.org/**", route => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/unrelated") {
      return route.fulfill({ contentType: "text/html", body: '<body><script>window.parent.postMessage("PONG","*")</script></body>' });
    }
    if (redirect) {
      return route.fulfill({ status: 302, headers: { location: "https://other.example.org/" } });
    }
    return route.fulfill({ contentType: "text/html", body: "<body>Viewer waiting</body>" });
  });
  await context.route("https://other.example.org/**", route => route.fulfill({
    contentType: "text/html",
    body: '<body><script>window.onmessage=e=>e.source.postMessage("PONG",e.origin);window.parent.postMessage("PONG","*")</script></body>',
  }));
  await page.getByRole("button", { name: "View in Perfetto" }).click();
  const iframe = page.locator('iframe[title="Perfetto trace viewer"]');
  await expect(iframe.contentFrame().locator("body")).toContainText("Viewer waiting");
  await page.evaluate(() => {
    const unrelated = document.createElement("iframe");
    unrelated.src = "https://viewer.example.org/unrelated";
    document.body.appendChild(unrelated);
  });
  await page.waitForTimeout(400);
  expect(state.traceReads).toBe(0);
  await page.getByRole("button", { name: "Close viewer" }).click();
  await page.evaluate(() => document.querySelector('iframe[src*="unrelated"]')?.remove());

  redirect = true;
  await page.getByRole("button", { name: "View in Perfetto" }).click();
  await page.waitForTimeout(500);
  expect(state.traceReads).toBe(0);
  await page.getByRole("button", { name: "Close viewer" }).click();
  await expect(iframe).toHaveCount(0);
});

test("a blocked viewer times out without fetching a trace and leaves the manual fallback", async ({ page, context }) => {
  const state = await traceHistory(page);
  await context.route("https://viewer.example.org/**", route => route.fulfill({
    headers: { "content-security-policy": "frame-ancestors 'none'", "content-type": "text/html" },
    body: '<body><script>window.onmessage=e=>e.source.postMessage("PONG",e.origin)</script></body>',
  }));
  await page.clock.install();
  await page.getByRole("button", { name: "View in Perfetto" }).click();
  await expect(page.locator('iframe[title="Perfetto trace viewer"]')).toBeVisible();
  await page.clock.fastForward(61_000);
  await expect(page.getByText(/configured viewer did not respond/)).toBeVisible();
  expect(state.traceReads).toBe(0);
  await expect(page.locator('iframe[title="Perfetto trace viewer"]')).toHaveCount(0);
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download Perfetto trace" }).click();
  expect((await download).suggestedFilename()).toBe(`trollm-${runId}.pftrace`);
  expect(state.traceReads).toBe(1);
});

test("closing a stalled viewer stops its transfer and permits manual download", async ({ page, context }) => {
  const state = await traceHistory(page);
  await context.route("https://viewer.example.org/**", route => route.fulfill({
    contentType: "text/html",
    body: '<body><script>window.onmessage=e=>{if(e.data==="PING")e.source.postMessage("PONG",e.origin);else{window.retained=e.data;document.body.textContent="Trace awaiting consumption"}}</script></body>',
  }));
  await page.getByRole("button", { name: "View in Perfetto" }).click();
  const iframe = page.locator('iframe[title="Perfetto trace viewer"]');
  await expect(iframe.contentFrame().locator("body")).toContainText("Trace awaiting consumption");
  expect(state.traceReads).toBe(1);
  await page.getByRole("button", { name: "Close viewer" }).click();
  await expect(iframe).toHaveCount(0);
  const saved = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download Perfetto trace" }).click();
  await saved;
  expect(state.traceReads).toBe(2);
});

test("unpaired viewers are independent noopener links without a trace transfer", async ({ page, context }) => {
  const state = await traceHistory(page, false);
  await context.route("https://viewer.example.org/**", route => route.fulfill({
    contentType: "text/html",
    body: '<body><script>document.body.textContent=JSON.stringify({opener:!!window.opener,referrer:document.referrer})</script></body>',
  }));
  await expect(page.getByRole("button", { name: "View in Perfetto" })).toHaveCount(0);
  const link = page.getByRole("link", { name: "Open viewer separately" });
  await expect(link).toHaveAttribute("rel", "noopener noreferrer");
  const popup = page.waitForEvent("popup");
  await link.click();
  const target = await popup;
  await expect(target.locator("body")).toContainText('{"opener":false,"referrer":""}');
  expect(state.traceReads).toBe(0);
  await target.close();
});

test("the unsupported-stream path buffers exact trace bytes and refuses oversized buffers", async ({ page }) => {
  await page.goto("/");
  const source = await page.request.get("/src/perfetto.ts");
  test.skip(!source.ok() || !source.headers()["content-type"]?.includes("javascript"),
    "Transport shim test requires the Vite development module.");
  const result = await page.evaluate(async () => {
    const modulePath = "/src/perfetto.ts";
    const { openViewer } = await import(modulePath);
    const origin = "https://viewer.example.org";
    let transferred: number[] = [];
    const target = {
      closed: false,
      postMessage(message: string | { perfetto: { stream?: ReadableStream; buffer?: ArrayBuffer } }) {
        if (message === "PING") {
          const pong = new Event("message");
          Object.defineProperties(pong, {
            source: { value: target }, origin: { value: origin }, data: { value: "PONG" },
          });
          queueMicrotask(() => window.dispatchEvent(pong));
        } else if (typeof message !== "string" && message.perfetto.stream) {
          throw new DOMException("Simulated lack of stream transfer", "DataCloneError");
        } else if (typeof message !== "string" && message.perfetto.buffer) {
          transferred = [...new Uint8Array(message.perfetto.buffer)];
        }
      },
    };
    const iframe = { isConnected: true, contentWindow: target };
    const signal = new AbortController().signal;
    const address = origin + "/perfetto/";
    await openViewer(async () => new Response(new Uint8Array([10,2,64,1])), "/trace", iframe, address, signal);
    let emptyError = "";
    try {
      await openViewer(async () => new Response(new Uint8Array()), "/trace", iframe, address, signal);
    } catch (failure) {
      emptyError = String(failure);
    }
    let blocks = 0;
    let error = "";
    try {
      await openViewer(async () => new Response(new ReadableStream<Uint8Array>({
        pull(sink) {
          if (blocks++ < 5) sink.enqueue(new Uint8Array(8 * 1024 * 1024));
          else sink.close();
        },
      })), "/trace", iframe, address, signal);
    } catch (failure) {
      error = String(failure);
    }
    return { transferred, emptyError, error };
  });
  expect(result.transferred).toEqual([10, 2, 64, 1]);
  expect(result.emptyError).toContain("The trace is empty");
  expect(result.error).toContain("This browser cannot stream this trace");
});

test("an idle transfer aborts the authenticated source after its progress deadline", async ({ page }) => {
  await page.goto("/");
  const source = await page.request.get("/src/perfetto.ts");
  test.skip(!source.ok() || !source.headers()["content-type"]?.includes("javascript"),
    "Transport shim test requires the Vite development module.");
  await page.clock.install();
  await page.evaluate(async () => {
    const modulePath = "/src/perfetto.ts";
    const { openViewer } = await import(modulePath);
    const origin = "https://viewer.example.org";
    const result = { reading: false, cancelled: false, aborted: false, error: "" };
    Object.assign(window, { idleTransferResult: result });
    const target = {
      closed: false,
      postMessage(message: string | { perfetto: { stream: ReadableStream<Uint8Array> } }) {
        if (message === "PING") {
          const pong = new Event("message");
          Object.defineProperties(pong, {
            source: { value: target }, origin: { value: origin }, data: { value: "PONG" },
          });
          queueMicrotask(() => window.dispatchEvent(pong));
        } else if (typeof message !== "string") {
          const reader = message.perfetto.stream.getReader();
          void (async () => {
            while (!(await reader.read()).done) result.reading = true;
          })().catch(() => {});
        }
      },
    };
    const iframe = { isConnected: true, contentWindow: target };
    const api = async (_path: string, options: RequestInit) => {
      options.signal?.addEventListener("abort", () => { result.aborted = true; });
      return new Response(new ReadableStream<Uint8Array>({
        start(sink) { sink.enqueue(new Uint8Array([10,2,64,1])); },
        cancel() { result.cancelled = true; },
      }));
    };
    void openViewer(api, "/trace", iframe, origin + "/perfetto/", new AbortController().signal)
      .catch((error: unknown) => { result.error = String(error); });
  });
  const result = () => page.evaluate(() => (window as unknown as {
    idleTransferResult: { reading: boolean; cancelled: boolean; aborted: boolean; error: string };
  }).idleTransferResult);
  await expect.poll(async () => (await result()).reading).toBe(true);
  await page.clock.fastForward(121_000);
  await expect.poll(async () => (await result()).error).toContain("Trace transfer stopped progressing");
  expect((await result()).aborted).toBe(true);
  expect((await result()).cancelled).toBe(true);
});


test("a real pinned Perfetto viewer renders a supplied recording through the paired frame", async ({ page, context }) => {
  const viewerDirectory = process.env.TROLLM_TEST_PERFETTO_DIR;
  const traceFile = process.env.TROLLM_TEST_PERFETTO_TRACE;
  test.skip(!viewerDirectory || !traceFile, "Provide the pinned Perfetto asset directory and a local .pftrace fixture.");
  test.setTimeout(90_000);
  // Chromium can deny all storage to a third-party frame. Exercise this
  // explicitly on runners that still allow it, before the real loader runs.
  await context.addInitScript(() => {
    if (location.origin !== "https://viewer.example.org") return;
    for (const name of ["localStorage", "sessionStorage"]) {
      Object.defineProperty(window, name, {
        configurable: true,
        get() { throw new DOMException("Third-party storage unavailable", "SecurityError"); },
      });
    }
  });
  const directory = resolve(viewerDirectory!);
  const state = await traceHistory(page);
  state.traceBytes = await readFile(traceFile!);
  const parentOrigin = new URL(page.url()).origin;
  const mime: Record<string, string> = {
    ".html": "text/html", ".wasm": "application/wasm", ".js": "text/javascript", ".css": "text/css",
    ".json": "application/json", ".woff2": "font/woff2", ".png": "image/png", ".svg": "image/svg+xml",
    ".ttf": "font/ttf",
  };
  await context.route("https://viewer.example.org/**", async route => {
    const path = new URL(route.request().url()).pathname;
    if (!path.startsWith("/perfetto/")) return route.fulfill({ status: 404 });
    const relative = path.slice("/perfetto/".length) || "index.html";
    const file = resolve(directory, relative);
    if (!file.startsWith(directory + sep)) return route.fulfill({ status: 404 });
    const body = await readFile(file).catch(() => undefined);
    if (!body) return route.fulfill({ status: 404 });
    const ancestor = relative === "index.html" ? `'self' ${parentOrigin}` : "'self'";
    return route.fulfill({
      body,
      contentType: mime[extname(file)] ?? "application/octet-stream",
      headers: { "referrer-policy": "no-referrer",
        "content-security-policy": `default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self' blob:; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors ${ancestor}; form-action 'none'`,
      },
    });
  });
  await page.getByRole("button", { name: "View in Perfetto" }).click();
  const target = page.locator('iframe[title="Perfetto trace viewer"]').contentFrame();
  const approve = target.getByText("Yes", { exact: true }).first();
  const canvas = target.locator("canvas").first();
  await expect.poll(async () => target.locator("body").evaluate(() => {
    try {
      localStorage.setItem("trace-fixture", "temporary");
      const ok = localStorage.getItem("trace-fixture") === "temporary";
      localStorage.removeItem("trace-fixture");
      return ok;
    } catch { return false; }
  }).catch(() => false), { message: "Viewer loaded without third-party Web Storage", timeout: 30_000 }).toBe(true);
  await expect.poll(async () => await approve.isVisible() || await canvas.isVisible(), { timeout: 45_000 }).toBe(true);
  if (await approve.isVisible()) await approve.click();
  await expect(canvas).toBeVisible({ timeout: 45_000 });
  await expect(target.locator("body")).toContainText(/trollm run/i, { timeout: 45_000 });
  expect(state.traceReads).toBe(1);
});

async function chooseLanguage(page: Page, code: string) {
  const picker = page.locator(".language-picker");
  await picker.locator("summary").click();
  await picker.locator('[data-language-choice="' + code + '"]').click();
  await expect(page.locator("html")).toHaveAttribute("lang", code);
  await expect(picker.locator("summary")).toBeFocused();
}

test("recording review, explicit pinned replay, cancellation and private call preview at 320px", async ({ page }) => {
  const state = await simulate(page);
  state.run = {
    id: runId, phase: "succeeded", workerActive: false, canResume: false,
    flowSha256: flow.sha256, recordedTools: true, report, lastSeq: 2,
  };
  const journal = "d".repeat(64);
  const install = "e".repeat(64);
  const freshId = "11111111-2222-4333-8444-555555555556";
  const original = `/api/runs/${runId}`;
  const replay = `/api/runs/${freshId}`;
  const call = { server: "local", tool: "calculate", argsSha256: "f".repeat(64) };
  const summary = {
    runId, entryFlowSha256: flow.sha256, journalSha256: journal, outcome: "succeeded",
    modelCalls: 1, finishReasons: { stop: 1 }, tokensIn: 45, tokensOut: 12, modelMs: 320,
    route: [], requests: [{ seq: 2, node: "check", slot: "coder", finishReason: "stop" }],
  };
  // Strict Mode can abort and repeat a read on mount. Keep the fixture
  // unavailable until the person chooses Refresh, regardless of request count.
  let ready = false, starts = 0, reveals = 0, cancelled = false;
  await page.route("**/api/runs/**", async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (pathname === original + "/replay") {
      if (request.method() === "POST") {
        starts++;
        expect(request.postDataJSON()).toEqual({
          requestId: expect.any(String), flowSha256: flow.sha256,
          installationSha256: install, sourceJournalSha256: journal,
        });
        return route.fulfill({ json: { id: freshId, phase: "running" } });
      }
      if (!ready) return route.fulfill({ status: 409, json: { error: {
        code: "REPLAY_EVIDENCE",
        message: "The recording is missing, incomplete or has changed. Choose another recorded run.",
      } } });
      return route.fulfill({ json: {
        input: "Private original input", entryFlowSha256: flow.sha256, journalSha256: journal,
        installationSha256: install, incomplete: false, uncertainMutation: true, modelsReady: true,
        models: [{ slot: model.slot, engine: "llama", sha256: model.sha256, ctx: 2048, temperature: 0.2, topP: 0.95 }],
        revisions: [{ title: flow.title, version: 1, flowSha256: flow.sha256, installationSha256: install }],
      } });
    }
    if (pathname === original + "/recorded-calls/3") {
      reveals++;
      return route.fulfill({ json: { arguments: { text: "<script>private</script>", truncated: true }, result: null } });
    }
    if (!pathname.startsWith(replay)) return route.fallback();
    const run = () => ({
      id: freshId, replayOf: runId, flowSha256: flow.sha256, phase: cancelled ? "failed" : "running",
      workerActive: !cancelled, canResume: false, error: cancelled ? "Cancelled." : undefined, lastSeq: 4,
    });
    if (pathname === replay) return route.fulfill({ json: { run: run(), events: [], nextSeq: 4, hasMore: false } });
    if (pathname === replay + "/action") {
      expect(request.postDataJSON()).toEqual({ action: "cancel" });
      cancelled = true;
      return route.fulfill({ json: { run: run() } });
    }
    if (pathname === replay + "/perfetto/info") return route.fulfill({ json: { workers: 0 } });
    expect(pathname).toBe(replay + "/comparison");
    return route.fulfill({ json: {
      comparison: {
        source: summary, replay: { ...summary, runId: freshId, outcome: "cancelled" },
        matchedResults: 0, unusedSourceResults: 1, simulatedMutations: 0, promptPinsAvailable: true,
        firstToolDifference: { position: 1, source: call, replay: null },
        sourceCalls: [{ ...call, requestSeq: 3, resultSeq: 4 }], matches: [],
      },
      sourceReport: report, replayReport: null, sourceInstallationSha256: install,
      replayInstallationSha256: install, models: [],
    } });
  });
  await setup(page);
  await page.setViewportSize({ width: 320, height: 740 });
  await page.getByRole("link", { name: "History", exact: true }).click();
  await page.getByRole("link", { name: "Tool recording" }).click();
  await page.getByRole("button", { name: "Replay with revision" }).click();
  await expect(page.getByRole("alert")).toContainText("recording is missing");
  expect(starts).toBe(0);
  ready = true;
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.getByText("Private original input")).toBeVisible();
  await expect(page.getByRole("button", { name: "Start replay" })).toBeDisabled();
  await page.getByRole("combobox", { name: "Revision to test" }).selectOption(install);
  expect(starts).toBe(0);
  await page.getByRole("button", { name: "Start replay" }).click();
  await expect(page.getByRole("button", { name: "Cancel run…" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Pause" })).toHaveCount(0);
  await page.getByRole("button", { name: "Cancel run…" }).click();
  await page.getByRole("button", { name: "Cancel run", exact: true }).click();
  await expect(page.getByText("First changed tool call · 1")).toBeVisible();
  expect(starts).toBe(1);
  expect(reveals).toBe(0);
  await page.getByRole("button", { name: "Reveal arguments and result" }).click();
  await expect(page.locator(".replay pre")).toHaveText("<script>private</script>");
  await expect(page.locator(".replay script, .replay img")).toHaveCount(0);
  const revealedReads = reveals;
  expect(revealedReads).toBeGreaterThan(0);
  await chooseLanguage(page, "he");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.locator(".replay pre")).toHaveText("<script>private</script>");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  expect(reveals).toBe(revealedReads);
});

test("each bundled language works at 320px without contacting the desktop service", async ({ page }) => {
  await simulate(page);
  await page.setViewportSize({ width: 320, height: 740 });
  await setup(page);
  const picker = page.locator(".language-picker");
  await expect(picker.locator("button")).toHaveCount(29);
  await expect(page.getByText(flow.title, { exact: true })).toBeVisible();
  const requests: string[] = [];
  page.on("request", (request) => requests.push(new URL(request.url()).pathname));
  for (const { code, name, dir } of manifest.locales) {
    const text = JSON.parse(await readFile("src/locales/" + code + ".json", "utf8"));
    await chooseLanguage(page, code);
    await expect(page.locator("html")).toHaveAttribute("dir", dir);
    await expect(picker.locator('[aria-current="true"]')).toHaveText(name);
    await expect(picker.locator("summary")).toHaveAccessibleName(text["ui.language"]);
    await expect(page.locator("h1")).toHaveText(text["library.title"]);
    await expect(page.getByText(flow.title, { exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth), code).toBe(320);
  }
  expect(requests).toEqual([]);
});

test("changing language keeps the current input, active run and raw report intact", async ({page}) => {
  const state = await simulate(page);
  await setup(page);
  await page.getByRole("link", { name: "Open Summarize text" }).click();
  const input = page.getByLabel("Short text to summarize");
  const supplied = "שלום {name} <input> · English";
  await input.fill(supplied);
  await page.setViewportSize({ width: 360, height: 780 });
  await chooseLanguage(page, "he");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(input).toHaveValue(supplied);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(360);
  expect(state.starts).toHaveLength(0);
  await chooseLanguage(page, "en");
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page.getByText("Writing a summary")).toBeVisible();
  await chooseLanguage(page, "ja");
  expect(state.starts).toHaveLength(1);
  expect(state.starts[0].input).toBe(supplied);
  expect(state.actions).toEqual([]);
  await chooseLanguage(page, "en");
  await page.getByRole("button", { name: "Pause run" }).click();
  await page.getByRole("button", { name: "Resume run" }).click();
  await expect(page.locator(".report-text")).toHaveText(report);
  await chooseLanguage(page, "he");
  await expect(page.locator(".report-text")).toHaveText(report);
  await expect(page.locator(".report-text img")).toHaveCount(0);
  expect(await page.evaluate(() => Object.entries(localStorage))).toEqual([["trollm.ui.language", "he"]]);
  expect(await page.context().cookies()).toEqual([]);
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await expect(page.locator(".report-text")).toHaveText(report);
  expect(state.starts).toHaveLength(1);
  expect(state.actions).toEqual(["pause", "resume"]);
});

test("a blocked preference store leaves the language menu and passphrase usable", async ({page}) => {
  await simulate(page);
  await page.addInitScript(() => {
    Object.defineProperty(window, "localStorage", { get() { throw new Error("disabled"); } });
  });
  await page.goto("/");
  await page.getByLabel("New passphrase", { exact: true }).fill("simulated vault passphrase");
  await page.getByLabel("Confirm passphrase", { exact: true }).fill("mismatched");
  await page.getByRole("button", { name: "Create passphrase" }).click();
  await expect(page.getByRole("alert")).toHaveText("The two passphrases must match.");
  await chooseLanguage(page, "ja");
  const text = JSON.parse(await readFile("src/locales/ja.json", "utf8"));
  await expect(page.locator("h1")).toHaveText(text["session.setup"]);
  await expect(page.getByRole("alert")).toHaveText(text["session.mismatch"]);
  await expect(page.getByLabel(text["session.newPassphrase"], { exact: true })).toHaveValue("simulated vault passphrase");
  await page.locator(".language-picker summary").click();
  await page.keyboard.press("Escape");
  await expect(page.locator(".language-picker summary")).toBeFocused();
});

test("History checks local flow reports and reveals private text only on request", async ({ page }) => {
  const state = await simulate(page);
  await setup(page);
  await page.getByRole("link", { name: "History", exact: true }).click();
  const title = "Open a flow test report";
  await page.getByText(title, { exact: true }).click();
  const picker = page.getByLabel(title, { exact: true });
  const load = (data: unknown) => picker.setInputFiles({
    name: "checks.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(data)),
  });
  const pin = "0".repeat(64);
  const trial = {
    id: "answer-a", pair: "answer", variant: "baseline", repeat: 1, split: "held-out",
    status: "passed", taskSuccess: true, effect: "unavailable", blocked: 0, unknownEffect: false,
    firstDifference: null, steps: [],
  };
  const data = {
    format: "trollm.flow-case-report.v1", mode: "recorded", inferenceCalls: 0, liveToolCalls: 0,
    pins: { casesSha256: pin, fixturesSha256: null, flowSha256: null, engineSha256: null,
      observationsSha256: pin, runnerSha256: pin, scorerSha256: pin },
    summary: { planned: 2, scored: 2, passed: 1, failed: 1, missing: 0, blocked: 0, unknown: 0,
      forbidden: 0, unsupported: 0, timeout: 0, error: 0, invalid: 0, baselineSuccess: 1,
      changedSuccess: 0, regressions: 1, recoveries: 0 },
    trials: [trial, { ...trial, id: "answer-b", variant: "changed", status: "failed", taskSuccess: false,
      firstDifference: { kind: "answer", position: 2, node: null },
      sample: { input: "Private example", expected: "r17", actual: "<img src=x onerror=alert(1)>" } }],
  };
  await load(data);
  await expect(page.getByText("2 of 2 scored · 1 passed · 1 failed · 0 missing")).toBeVisible();
  await page.getByText(/answer-b · answer/).click();
  const outcomes = page.locator(".trial-outcomes");
  await expect(outcomes.locator("dt")).toHaveText(["Outcome", "Task result", "Observed effect"]);
  await expect(outcomes.locator("dd")).toHaveText(["failed", "failed", "unavailable"]);
  await expect(page.getByText("answer · 2")).toBeVisible();
  await expect(page.getByText("Private example")).toHaveCount(0);
  await page.getByText("Show private input, expected answer and actual answer").click();
  await expect(page.getByText("Private example")).toBeVisible();
  await expect(page.getByText("<img src=x onerror=alert(1)>", { exact: true })).toBeVisible();
  await expect(page.locator("img[src=x]")).toHaveCount(0);
  await page.getByRole("button", { name: "Close report" }).click();
  await expect(page.getByText("Private example")).toHaveCount(0);
  await load({ ...data, summary: { ...data.summary, passed: 2 } });
  await expect(page.getByRole("alert")).toContainText("matching case totals");
  await load({ ...data, trials: [trial, trial] });
  await expect(page.getByRole("alert")).toContainText("matching case totals");
  await load({ ...data, summary: { ...data.summary, changedSuccess: 1 },
    trials: [trial, { ...data.trials[1], taskSuccess: true }] });
  await expect(page.getByRole("alert")).toContainText("matching case totals");
  const tool = { kind: "tool", node: "act", seq: 1, effect: "none", ruleIndex: 0, dispatched: true };
  const simulation = {
    ...data, mode: "simulation",
    pins: { ...data.pins, fixturesSha256: pin, flowSha256: pin, engineSha256: pin, observationsSha256: null },
    trials: data.trials.map((row) => ({ ...row, effect: "unchanged", steps: [tool] })),
  };
  // The queue example's correct answer cannot excuse a forbidden state change.
  const wrong = {
    ...trial, id: "wrong", variant: "changed", status: "failed", taskSuccess: true, effect: "forbidden",
    firstDifference: { kind: "effect", position: 3, node: "act" },
    steps: [{ ...tool, seq: 3, intentSeq: 2, effect: "forbidden" }],
  };
  await load({ ...simulation, summary: { ...data.summary, changedSuccess: 1, forbidden: 1 },
    trials: [simulation.trials[0], wrong] });
  await page.getByText(/wrong · answer/).click();
  await expect(outcomes.locator("dd")).toHaveText(["failed", "passed", "forbidden"]);
  await expect(page.getByText("Show private input, expected answer and actual answer")).toHaveCount(0);
  const lost = {
    ...wrong, id: "lost", status: "unknown", taskSuccess: null, effect: "unknown", unknownEffect: true,
    steps: [{ kind: "tool", node: "act", seq: 3, dispatched: true, intentSeq: 2, effect: "unknown" }],
  };
  await load({ ...simulation, summary: { ...data.summary, scored: 1, failed: 0, missing: 1, unknown: 1, regressions: 0 },
    trials: [simulation.trials[0], lost] });
  await page.getByText(/lost · answer/).click();
  await expect(outcomes.locator("dd")).toHaveText(["unknown", "unknown", "unknown"]);
  for (const steps of [
    [{ ...tool, intentSeq: 2, effect: "forbidden" }],
    [{ kind: "tool", node: "act", seq: 1, dispatched: true, intentSeq: 2, effect: "unknown" }],
    [{ kind: "model", node: "act", seq: 1, proposal: "tool" },
      { kind: "error", node: "act", seq: 2, decision: "tool-call-parse" }],
  ]) {
    await load(simulation);
    await expect(page.getByText("1 regressions · 0 recoveries")).toBeVisible();
    await load({ ...simulation, trials: [{ ...simulation.trials[0], steps }, simulation.trials[1]] });
    await expect(page.getByRole("alert")).toContainText("matching case totals");
  }
  await load(data);
  await expect(page.getByText("1 regressions · 0 recoveries")).toBeVisible();
  expect(state.starts).toEqual([]);
  expect(state.actions).toEqual([]);
});
