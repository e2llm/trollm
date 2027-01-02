# trollm Flow Editor and Review

Open **Edit** to [copy Summarize text](../../docs/FLOW-EDITOR.md), **Review**
to inspect a package or **Traces** to [open a Perfetto file](../../docs/PERFETTO.md).
The web client handles all three on the viewing device. The public
image keeps the name **trollm-flow-review** for existing deployments.

For a phone on its own, Android 2.4 includes the editor and the full
Perfetto UI. To move a revision from the browser, download its file or
[set up Send to phone](../../docs/PERSONAL-PAIRING.md) on a dedicated
HTTPS installation. Publishing a revision requires explicit owner approval.

Use the globe button in the browser header to choose one of 29 languages.
English opens by default. The first menu option suggests a matching browser
language. The browser remembers your selection when storage is available.
The editor on Camp also follows the language you selected in Camp or the
manuals. The editor inside the Android app follows the app language.

Changing the interface language preserves the current draft, comments,
prompts, package contents and original diagnostics. The bundled Perfetto
viewer keeps its upstream interface.

## Review a flow

![A flow graph with the selected step's instructions open in the inspector](../../docs/screenshots/flow-review.png)

Open a flow in your browser to see what will happen when you run it. Try
**Check a total** and click the comparison step. Its inspector shows where
the two numbers come from and which calculator operation the runtime will
call. You can explore a package and leave comments without downloading a
model, signing in to MCP or starting any of its tools.

Pick a phase, follow the arrows in the graph and read the selected step in
the inspector. Windows at least 1180 pixels wide show these three panes side
by side. On a smaller screen, scroll down to the graph and then the inspector.
**Fit graph** shows the whole route. **Focus on selected node** brings the
instructions back into view. For a review, use **Feedback** to collect
comments for the author, then load the next package and open **Changes**
to compare revisions. Run the flow in the Android or desktop app when
you're ready. [Viewer design and package contracts](../../docs/flow-review/README.md)

The viewer uses the same pink mascot and board colors as the Android
app. Choose **System**, **Light** or **Dark** in the header. The browser
remembers this color preference independently of the desktop app.
For a timeline of what happened during execution, open the corresponding
run in Android or the desktop app. [Perfetto export](../../docs/PERFETTO.md)

## Get the public image

The [Docker quick start](deploy/README.md#start-the-viewer-with-docker) pulls
and runs the public **Linux/amd64** image without a registry login.
Open `http://127.0.0.1:8080` on that host and choose **Open files / tar** to load
an uncompressed flow bundle or **Open folder** to load its source directory.
To browse mounted packages, use the
[Podman launcher](deploy/README.md#start-the-viewer-with-podman) with its own
image store and package directory.

## Build locally with Podman

Running the pod requires Podman 5.0 or newer for its memory-backed transient
volume. Run the build from the repository root.

```sh
podman build --format docker --ignorefile apps/flow-review/.containerignore \
  -f apps/flow-review/Containerfile \
  -t localhost/trollm-flow-review:dev .
```

The mapped host directory contains one subdirectory per source package, or
individual uncompressed trollm `.tar` bundles. The checked-in `flows/starters`
directory supplies several source packages, including Check a total with authored
business descriptions. A source directory contains its plan, task registry,
prompts, subflows, optional setup and optional `flow-review.json`.

With Python 3 and PyYAML available, launch the pod:

```sh
python3 apps/flow-review/deploy/launch.py \
  --image localhost/trollm-flow-review:dev \
  --packages "$PWD/flows/starters" --port 8080
```

Open `http://127.0.0.1:8080`. The launcher maps the directory read-only and waits
for health. `--print` emits the configured pod specification without starting it.
Alternatively adapt [deploy/pod.yaml](deploy/pod.yaml) and use `podman kube play`.
See [deployment instructions](deploy/README.md) for rootless operation, storage,
access control, replacement, shutdown and the actual container smoke command.

The default host bind is loopback. For a remote browser, configure the bind and
your existing TLS/access-control proxy. A separate trusted deployment can
[be paired with Desktop](deploy/README.md#pair-a-viewer-with-desktop) for
direct trace viewing. The default browser frame policy remains in effect
until both services are configured. The application has no multi-user accounts or shared database. An optional
[personal publication service](deploy/README.md#optional-personal-send-to-phone)
lets a self-hosted owner publish a verified editor copy for explicit pull and
review on a paired phone. It requires a dedicated HTTPS origin and private
persistent storage, and is disabled by default. Local review runs in the browser. For server inspection, open
**Review → Use a self-hosted catalogue**. The browser sends files you open
in this mode to the selected host. Check the address before opening files.

## Review loop

1. For the hosted catalogue, choose a mounted package, upload an uncompressed `.tar` bundle, or select source
   files/a folder. Preserve relative prompt/subflow paths. If several roots or
   registries exist, choose the intended pair.
2. Use the phase navigation and graph. Unassigned nodes remain available. Inspect
   transitions, tool grants, limits, recovery and prompts where behavior matters.
   Details open in the inspector. Package information and
   validation/root selection live in the Package tab. A valid package does not
   establish accurate model output.
3. In **Feedback**, attach each comment to its phase, node, task, file or
   field. Choose **Add comment** to include it in **Export feedback**.
   Read the Markdown before sharing it. It includes the relevant source
   excerpts, which can contain an entire prompt.
4. Give that Markdown to the authoring LLM with the package and
   [authoring instructions](../../docs/FLOW-AUTHORING.md). It updates executable
   sources and descriptions and runs applicable checks.
5. Keep the earlier inspection as a baseline and load the revision. Review
   changed routes, tool permissions, limits, setup and prompt text. Renames appear
   as removal/addition; prompt comparisons do not claim equivalent meaning.

Uploaded imports are staged in request-private transient directories and removed
after inspection, including errors. The mapped directory is never rewritten.
The comparison baseline stays in the open tab. Runtime credentials and
model weights are outside the review.

Server imports are bounded to 64 MiB encoded requests/aggregate text, 32 MiB per
member, 1,024 files or directory entries, 256 flows and 10,000 nodes. Browser file
selection uses a conservative 32 MiB text total before JSON encoding. Nested
paths and flow references are bounded. Two inspections run concurrently; the
60-second HTTP timeout does not interrupt an already running bounded validation
worker, whose staging is removed when it finishes. Validation covers the selected
entry and referenced subflows; unused flows remain visible with warnings.

## Recover or delete review notes

In 2.6.0, look for **Delete all review notes** on the Review start screen.
The browser automatically saves added comments and the comment you are
writing. Wait for **Saved on this device**. The 2.5.2 editor
keeps comments in the tab only. In that version, add each comment and
export feedback before closing or refreshing.

- To continue, use the same site, browser profile and review mode. Reopen
  the same files with the same entry flow and task registry, then open
  **Feedback**. If the files changed, reopen the original revision first.
  Choose **Use current as baseline** and load the newer revision to compare.
  Earlier comments keep their original targets and remain visible for export.
- **Discard draft** drops the unfinished comment. **Remove comment**
  removes one added comment. **Delete notes for this revision** clears the
  selected revision in this mode after confirmation. Check the revision
  shown next to any unfinished comment before switching targets.
- To clear this site's saved reviews in both modes without the original
  files, open Review in a fresh tab and choose **Delete all review notes**.
  Flow drafts, files and downloaded exports stay intact. Close any other
  review tabs on a shared device. Anyone using the same browser profile
  may be able to read comments, file paths and target names.
- If a save fails, copy the unfinished text and use **Export feedback**
  for added comments. Retry saving when possible. If a different tab
  changed the notes, keep a copy of your edits before reloading. Browsers
  can suppress a leave warning, especially on phones. Clearing site data,
  private browsing and storage eviction can remove saved notes.

## Business descriptions for authoring LLMs

Supply optional `flow-review.json` alongside sources. Follow the
[presentation contract](../../docs/flow-review/INTERFACE.md) and
[JSON schema](flow-review.schema.json). The
[Check a total example](../../flows/starters/check-total/flow-review.json) groups
real node IDs into arithmetic, assessment and reporting phases.

Descriptions explain purpose and consequences. Actual tools, routes and limits
come from executable files. Invalid phase references produce diagnostics;
omitted or ungrouped nodes remain discoverable. This metadata adds no fields to
the execution-plan schema. If included in an installable bundle, list its exact
hash in the existing manifest.

## Development and checks

Use the pinned Rust toolchain and Node version required by `web/package.json`.
Check RAM/disk first; no native model build is needed. From the repository root:

```sh
cargo test --locked -p trollm-flow-review
cargo clippy --locked -p trollm-flow-review --all-targets -- -D warnings
```

From `apps/flow-review/web`:

```sh
npm ci
rustup target add wasm32-unknown-unknown
npm run prepare:editor
cargo build --locked -p trollm-flow --bin trollm-flow
node scripts/editor-parity.mjs
npm run audit:prebuild
npm run check
npm run lint
npm test
npm run build
npm run audit:final
npm run test:browser
```

Use Python 3.11+ for asset preparation. It compiles the Rust worker and
checks the release checksum of the Perfetto UI. To use an existing download,
pass `npm run prepare:editor -- --archive /path/to/perfetto-ui.zip`.
The production `dist/` directory is also the static edition. Serve it from
an HTTPS host or loopback with `application/wasm` for Wasm. Keep the
licences, versioned viewer directory and offline worker with the assets.
The site uses relative URLs and can be installed under a subdirectory.
Static hosting provides local operations. Mounted packages and server
inspection need the container API.

Browser tests require Playwright Chromium or the executable override in
`playwright.config.ts`. Unit tests, browser fixtures, real-server HTTP checks and
actual Podman smoke establish different parts of delivery; none is a phone or
model acceptance test.

The Rust inspection server targets the Linux environment provided by the pod.
Other desktop hosts can use that container environment for server development;
the browser itself is independent of the server's host OS.

After building browser assets, run from the repository root:

```sh
FLOW_REVIEW_PACKAGES="$PWD/flows/starters" \
FLOW_REVIEW_STATIC="$PWD/apps/flow-review/web/dist" \
FLOW_REVIEW_BIND=127.0.0.1:8080 \
cargo run --locked -p trollm-flow-review
```

`FLOW_REVIEW_TEMP` defaults to `/tmp/trollm-flow-review`. The service exposes
`/healthz` and the inspection endpoints in the
[interface contract](../../docs/flow-review/INTERFACE.md).
`FLOW_REVIEW_BIND` accepts numeric IPv4/IPv6 socket addresses, such as
`127.0.0.1:8080` or `[::]:8080`, and `localhost:8080` as an explicit IPv4 loopback
alias. Other hostnames are rejected rather than resolved through DNS.

The Containerfile runs `audit:prebuild`, builds the browser assets and then runs
`audit:final` in the same build stage. Keep the original receipt and generated
inventory together. Both gates require zero findings in the full and production
npm audits. The image check verifies the original receipt, bundled modules and
asset hashes. [Viewer audit policy](web/scripts/audit-policy.json)

The container uses `trollm-flow-review --healthcheck` to probe its own endpoint.
This command succeeds only for HTTP 200 with `status: ok`, has a three-second
deadline and bounded response size, and does not initialize imports or models.
The shell-less image uses the pinned Chainguard `glibc-dynamic` runtime
with its matching loader, libgcc, public CA bundle and C.UTF-8 locale.
The runtime retains its APK package database, per-package SPDX records
under `/var/lib/db/sbom/`, and runtime license notices under
`/usr/share/licenses/trollm-runtime/`. The server uses Rustls for TLS and
runs its health probe without a shell or curl.

## Code map

- [Portable Rust library](../../crates/trollm-flow/) for bundle checks, editing, review and packaging.
- The server owns mounted files, transient uploads, full native validation and HTTP.
- `web/`: overview, graph, inspector, feedback and comparison; own npm lockfile.
- `deploy/`: portable pod specification, launcher and actual image smoke.
- `Containerfile`: multi-stage build using the repository root as its context.
- `flow-review.schema.json`: optional authored presentation contract.

The server is a Rust workspace member that reuses the runtime's plan and
registry contracts for inspection. It runs independently of the Android app
and the executor.

Task details retain `toolArguments.modelFields`, typed binding paths and artifact
`view` masks when inspecting current packages. The generation panel explains that
a task deadline is also capped by remaining run time. The companion validates and
displays these declarations; it does not execute discovery, materialize artifact
views or predict whether a model will choose the correct arguments.
