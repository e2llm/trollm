// Compare the actual release Wasm binary to the native helper. No browser,
// web server, model files or test-specific alternate parser is involved.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { gzipSync } from "node:zlib";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";

const root = fileURLToPath(new URL("../../../../", import.meta.url));
const target = process.env.CARGO_TARGET_DIR ?? resolve(root, "target");
const binary = resolve(target, "debug/trollm-flow");
const wasm = readFileSync(
  resolve(target, "wasm32-unknown-unknown/release/trollm_flow.wasm"),
);
const { module, instance } = await WebAssembly.instantiate(wasm);
assert.deepEqual(WebAssembly.Module.imports(module), []);
const api = instance.exports;

function both(request, valid = true) {
  const input = Buffer.from(JSON.stringify(request));
  const native = spawnSync(binary, [], {
    input,
    timeout: 10000,
    maxBuffer: 8 * 1024 * 1024,
  });
  if (native.error) throw native.error;
  const ptr = api.request_buffer(input.byteLength);
  assert(ptr);
  new Uint8Array(api.memory.buffer, ptr, input.length).set(input);
  const size = api.process_request();
  const response = JSON.parse(
    Buffer.from(api.memory.buffer, api.response_buffer(), size).toString(),
  );
  assert.deepEqual(response, JSON.parse(native.stdout.toString()));
  assert.equal(native.status, valid ? 0 : 1, response.error);
  assert.equal(typeof response.error === "string", !valid, response.error);
  return response;
}

const starter = (id) =>
  readFileSync(
    resolve(root, "apps/android/app/src/main/assets/flows/" + id + ".tar"),
  );
const source = starter("text-summary");
for (const name of ["text-summary", "check-total", "browser-summary"]) {
  const { inspection } = both({
    action: "inspect",
    archive: starter(name).toString("base64"),
  });
  assert.equal(inspection.valid, true, JSON.stringify(inspection.diagnostics));
  assert.equal(inspection.plans[0].id, name);
}
// Policy validation in the browser has no transport. Check the actual
// module against the native reader for every allowed pin and an unknown one.
const fixture = (file) => readFileSync(resolve(root, "flows", file), "utf8");
const plan = fixture("examples/minimal-summary.flow.yaml");
for (const version of [
  "2025-03-26",
  "2025-06-18",
  "2025-11-25",
  "2026-07-28",
  "2099-01-01",
]) {
  const content = plan
    .replace("servers: []", 'servers: [{name: tracker, url: "https://tracker.example.invalid"}]')
    .replace(
      "policies: {}",
      `policies:\n    tracker.find: {class: read, descriptorSha256: "${"a".repeat(64)}", descriptorProtocolVersion: "${version}"}`,
    );
  const { inspection } = both({
    action: "review",
    sources: {
      entryFlow: "minimal-summary.flow.yaml",
      taskRegistry: "minimal-summary.tasks.yaml",
      files: [
        { path: "minimal-summary.flow.yaml", content },
        {
          path: "minimal-summary.tasks.yaml",
          content: fixture("tasks/minimal-summary.tasks.yaml"),
        },
        {
          path: "prompts/minimal-summary.md",
          content: fixture("tasks/prompts/minimal-summary.md"),
        },
      ],
    },
  });
  assert.equal(
    inspection.valid,
    version !== "2099-01-01",
    JSON.stringify(inspection.diagnostics),
  );
}

const archive = source.toString("base64");
const { document, catalogue } = both({ action: "open", archive });
const settings = {
  ...document.settings,
  before: "Owners and due dates\n",
  model: catalogue[1].sha256,
  title: "Milestones 📝",
};
const sample = "Meet Tuesday, {{ undeclared }}";
assert.equal(
  both({ action: "preview", settings, sample }).prompt,
  settings.before + sample + settings.after,
);
const make = {
  action: "export",
  archive,
  id: "personal-0123456789abcdef0123456789abcdef",
  settings,
};
const one = both(make);
assert.equal(one.archive, both(make).archive);
assert.equal(one.archive, both({ ...make, archive: one.archive }).archive);
const edit = (before) =>
  both({ ...make, archive: one.archive, settings: { ...settings, before } });
const left = edit("Owners only");
const right = edit("Dates only");
assert.equal(left.document.version, 2);
assert.equal(right.document.version, 2);
assert.notEqual(left.document.revision, right.document.revision);
assert.deepEqual(
  both({ action: "open", archive: left.archive }).document,
  left.document,
);
assert.equal(Buffer.from(left.archive, "base64").includes(sample), false);
const tampered = Buffer.from(source);
tampered[tampered.indexOf("Write a")] ^= 1;
for (const bytes of [
  Buffer.alloc(2 * 1024 * 1024 + 1),
  source.subarray(0, 525),
  tampered,
  starter("check-total"),
  starter("browser-summary"),
]) {
  both({ action: "open", archive: bytes.toString("base64") }, false);
}
both({ ...make, sample }, false);
for (const patch of [
  { before: "{{ leak }}" },
  { model: "invalid" },
  { ctx: 10 },
  { maxOutputTokens: 3000 },
]) {
  both({ ...make, settings: { ...settings, ...patch } }, false);
}
console.log(
  "Native and Wasm agree on editing, independent revisions, bytes and refusals. Module bytes",
  wasm.length,
  "gzipped",
  gzipSync(wasm).length,
);
