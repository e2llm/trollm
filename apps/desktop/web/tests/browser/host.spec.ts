import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import type { Bootstrap } from "../../src/api";

const liveHost = process.env.TROLLM_DESKTOP_BROWSER_URL;
const expectedBackend = process.env.TROLLM_DESKTOP_BROWSER_REAL_MODE ?? "stub";
const native = expectedBackend === "llama" || expectedBackend === "bitnet";

const hash = (bytes: string) => createHash("sha256").update(bytes).digest("hex");

function calculatorBundle() {
  const dir = mkdtempSync(join(tmpdir(), "trollm-desktop-browser-"));
  const entryFlow = "desktop-smoke.flow.yaml";
  const taskRegistry = "desktop-smoke.tasks.yaml";
  const setup = JSON.stringify({
    format: "trollm.flow-setup.v1",
    title: "Add two amounts",
    description: "Browser smoke fixture for local arithmetic.",
    models: {},
    connections: {},
  });
  const files = {
    [entryFlow]: `
schemaVersion: ledger.execution-plan.v1
id: desktop-smoke
version: 1
setup: {path: setup.json, sha256: "${hash(setup)}"}
limits: {maxSteps: 1, maxReasonerCalls: 0, maxTokensTotal: 0, timeoutS: 30, artifactMaxMb: 1}
onLimit: abort
models: {}
mcp:
  policies:
    local.calculate: {class: read, resultArtifact: calculation}
entryStep: calculate
nodes:
  calculate: {kind: task, taskRef: add, onVerified: done}
  done: {kind: end, outcome: succeeded}
`,
    [taskRegistry]: `
schemaVersion: ledger.task-registry.v1
tasks:
  add:
    execution: tool
    completion: tool-result
    tools: [local.calculate]
    toolArguments:
      local.calculate:
        modelFields: []
        fixed: {operation: add, left: '39.99', right: '40.10'}
    outputContract:
      outputs: {calculation: {fromArtifact: calculation, format: json, type: object}}
      requireArtifactComplete: [calculation]
`,
    "setup.json": setup,
  };
  const manifest = {
    format: "trollm.flow-bundle.v1", entryFlow, taskRegistry,
    files: Object.entries(files).map(([path, contents]) => ({ path, sha256: hash(contents) })),
  };
  try {
    writeFileSync(join(dir, "manifest.json"), JSON.stringify(manifest));
    for (const [path, contents] of Object.entries(files)) writeFileSync(join(dir, path), contents);
    return execFileSync("tar", ["--format=ustar", "-cf", "-", "--", "manifest.json", ...Object.keys(files)], { cwd: dir });
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

test("actual desktop host opens an installed flow and runs it explicitly", async ({ page, request }) => {
  test.skip(!liveHost, "Set TROLLM_DESKTOP_BROWSER_URL for a disposable desktop host.");
  expect(["stub", "llama", "bitnet"]).toContain(expectedBackend);
  test.setTimeout(native ? 240000 : 45000);
  const bootstrapResponse = await request.get("/api/bootstrap");
  expect(bootstrapResponse.ok()).toBeTruthy();
  const bootstrap: Bootstrap = await bootstrapResponse.json();
  expect(bootstrap.backend).toBe(expectedBackend);
  const anonymous = await request.get("/api/flows");
  expect(anonymous.status()).toBe(401);
  const passphrase = process.env.TROLLM_DESKTOP_BROWSER_PASSPHRASE ?? "disposable browser test vault passphrase";

  await page.goto("/");
  if (bootstrap.needsSetup) {
    await page.getByLabel("New passphrase", { exact: true }).fill(passphrase);
    await page.getByLabel("Confirm passphrase", { exact: true }).fill(passphrase);
    await page.getByRole("button", { name: "Create passphrase" }).click();
  } else {
    await page.getByLabel("Passphrase", { exact: true }).fill(passphrase);
    await page.getByRole("button", { name: "Unlock" }).click();
  }
  await expect(page.getByRole("heading", { name: "Flow library" })).toBeVisible({ timeout: 10000 });
  await expect(page.getByRole("combobox", { name: "Color theme" })).toBeVisible();
  await expect.poll(() => page.locator(".brand img").evaluate((image) => (image as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);

  const pilot = expectedBackend === "bitnet";
  const name = native ? (process.env.TROLLM_DESKTOP_BROWSER_FLOW ?? (pilot ? "BitNet prose reasoning" : "Summarize text")) : "Add two amounts";
  const bitnetFlow = name === "BitNet prose reasoning";
  if (native) {
    await expect(page.getByText(pilot ? "Local models · llama.cpp and BitNet" : "Local models", { exact: true })).toBeVisible();
    await page.getByRole("link", { name: `Open ${name}`, exact: true }).click();
    await page.getByLabel(bitnetFlow ? "Premise to assess" : "Short text to summarize").fill(bitnetFlow
      ? "The receipt is 80.09 and the budget is 80.00. Is it over budget? Answer yes or no."
      : "This local test uses a small model on a Linux host to summarize supplied text.");
  } else {
    await expect(page.getByText("Simulated models", { exact: true })).toBeVisible();
    await page.getByRole("link", { name: "Import flow" }).click();
    await page.getByLabel("Flow bundle").setInputFiles({
      name: "desktop-smoke.tar", mimeType: "application/x-tar", buffer: calculatorBundle(),
    });
    await page.getByRole("button", { name: "Import bundle" }).click();
    await expect(page.getByRole("heading", { name, exact: true })).toBeVisible();
    await page.getByRole("link", { name: "Inspect flow" }).click();
    await page.getByText("calculate · Entry step").click();
    await expect(page.getByText("local.calculate", { exact: true })).toBeVisible();
    await page.getByRole("link", { name: "Prepare flow" }).click();
  }

  const start = page.getByRole("button", { name: "Start run" });
  await expect(start).toBeEnabled();
  if (!native) await page.getByRole("checkbox", { name: "Save tool calls for replay" }).check();
  await page.getByRole("checkbox", { name: "Record a Perfetto trace" }).check();
  await start.click();
  const completed = page.getByRole("status").filter({ hasText: /^Completed$/ });
  await expect(completed).toBeVisible({ timeout: native ? 200000 : 10000 });
  const original = page.url();
  const runHash = new URL(original).hash;
  expect(runHash).toMatch(/^#run\/.+/);
  if (native) await expect(page.locator(".report-text")).toHaveText(/\S/);
  await page.getByRole("link", { name: "Run history" }).click();
  // The persistent host can have earlier runs and replays with the same title.
  const saved = page.getByRole("link", { name, exact: true }).and(page.locator(`a[href="${runHash}"]`));
  await expect(saved).toBeVisible();
  await saved.click();
  await expect(page).toHaveURL(original);
  await expect(completed).toBeVisible();
  const pending = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download Perfetto trace" }).click();
  const trace = await pending;
  expect(trace.suggestedFilename()).toMatch(/\.pftrace$/);
  expect(await trace.failure()).toBeNull();
  const bytes = readFileSync(await trace.path());
  expect(bytes[0]).toBe(10); // A protobuf Trace.packet
  expect(bytes.includes(native ? "model " : "local.calculate")).toBe(true);
  const privateInput = bitnetFlow ? "The receipt is" : native ? "This local test uses" : "39.99";
  expect(bytes.includes(privateInput)).toBe(false);
  if (native) await expect(page.getByRole("heading", { name: "Run report" })).toBeVisible();
  if (!native) {
    await page.getByRole("button", { name: "Replay with revision" }).click();
    await page.getByRole("combobox", { name: "Revision to test" }).selectOption({ index: 1 });
    await page.getByRole("button", { name: "Start replay" }).click();
    await expect(page.getByRole("heading", { name: "Replay comparison" })).toBeVisible();
    expect(page.url()).not.toBe(original);
    await expect(page.getByText(/Matched results 1/)).toBeVisible();
    await expect(page.getByText("local.calculate", { exact: true })).toBeVisible();
    await expect(page.getByText(/80\.09/)).toHaveCount(0);
    await page.getByRole("button", { name: "Reveal arguments and result" }).click();
    await expect(page.getByText(/80\.09/)).toBeVisible();
    await page.getByRole("button", { name: "Hide call details" }).click();
    await expect(page.getByText(/80\.09/)).toHaveCount(0);
    await page.getByRole("link", { name: "Original run" }).click();
    await expect(page).toHaveURL(original);
  }
});
