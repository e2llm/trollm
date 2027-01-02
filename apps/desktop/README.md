# Linux desktop preview

In 2.3.0, import an [editor bundle](../../docs/FLOW-EDITOR.md) to try a
personal copy. **Installed revisions** lists previous versions. **Make active**
chooses which copy opens by default. Saved runs continue to reference their
original revisions. [Explore a recorded timeline](../../docs/PERFETTO.md)

![Setting up a browser flow in the desktop app with simulated models](../../docs/screenshots/linux-desktop-setup.png)

Try a phone flow at a keyboard. Start the desktop container on 64-bit x86 or ARM Linux,
open its local page and choose **Summarize text**. The published preview
runs local models on CPU. You can also configure a hosted inference endpoint
for a particular flow. The Android and desktop apps share the executor, tool
permissions and mutation journal, so the steps you inspect on one are
recognizable on the other. Each installation keeps its own models and history.

## Install and start

Use Docker on 64-bit x86 or ARM Linux to run the image currently published to `:preview`.
For features from a specific release, such as the 2.1 tool recording controls,
[pin that release's image](#stop-update-or-pin-the-image).
If the tag is unavailable, [build and start from source](#build-from-source).
If the [flow review companion](../flow-review/deploy/README.md) is using port
8080 on this machine, stop it first.

```sh
docker pull ghcr.io/e2llm/trollm-desktop:preview &&
docker run --detach --rm --name trollm-desktop \
  --publish 127.0.0.1:8080:8080 --read-only --user 10001:10001 \
  --cap-drop ALL --security-opt no-new-privileges=true \
  --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --cpus 2 --memory 8g --pids-limit 256 --stop-timeout 30 \
  --mount type=volume,source=trollm-desktop-data,target=/data \
  ghcr.io/e2llm/trollm-desktop:preview
```

Open **http://127.0.0.1:8080** on the machine running Docker and create a
desktop passphrase. It protects saved connection credentials and unlocks the
app again after a restart. Use your E2LLM account separately for browser flows
that need it.

Use the globe button in the header to choose one of 29 interface languages.
You can do this before signing in or during a run. English opens by default.
A matching browser language appears first in the menu. The browser remembers
your choice for this origin when local storage is available. You can also
choose **System**, **Light** or **Dark** for the color theme.

Language changes work offline. Flow names, authored input labels, prompts,
model responses and raw diagnostics keep their original text. The embedded
Perfetto viewer uses its upstream interface.

Docker stores installed flows, models, credentials and run history in the
named volume `trollm-desktop-data`. Model weights are downloaded separately.
The preparation screen shows their sizes. Memory needs depend on the models
and context settings, within the 8 GiB container limit above.

## Run a flow

1. Choose **Summarize text** for a local first run. Download its required model
   and wait for verification to finish.
2. Enter the flow's input and choose **Start run**. Read its report when it
   finishes. **History** reopens the saved result.
3. In the library, choose **Import flow** to add an ordinary, uncompressed
   `.tar` flow bundle. Inspect its steps, prompts and tool permissions before
   running it. The manifest checks file integrity; it does not authenticate
   the author.
4. If a flow uses E2LLM, sign in from its connection preparation, then connect
   the E2LLM extension in the intended browser with the same account. That browser
   can be on another computer. [Extension setup](https://e2llm.com/start/)

Under **Service connections**, choose
[**Check connected tools**](../../integrations/mcp/README.md#check-connected-tools)
to see which required tools the selected service exposes to your connection.
Only this action requests the list during setup. The check runs no tool or
model and leaves Start available if an optional tool is missing.

A public MCP connection declared as `anonymous` shows **No sign-in required**
and its HTTPS endpoint during preparation. Start and Resume use that address
without account credentials, including when a different flow uses the same
connection name for a signed-in service. [Exchange a reviewed MCP read](../../integrations/mcp/README.md)

Android managed-source installs and native collection profiles are outside the
preview's scope. Existing runs associated with a managed source or managed
installation cannot be opened or resumed on desktop.

The browser interface is for one local user and one active run. It does not
provide a multi-user service or remote administration interface. Use the
configured loopback origin; the API rejects other browser origins and requires
an authenticated local session.

### Record a Perfetto trace

Starting with 2.2.0, select **Record a Perfetto trace** before **Start run**.
When the worker stops, open the run in **History** and select **Download
Perfetto trace**. You can see the time spent on local inference, tool
attempts, storage, pauses and retry waits alongside Linux memory readings.
An interrupted run keeps its recording choice across Resume. **Delete
trace…** removes the saved trace and turns recording off for future workers
of that run. [Read the timeline and coverage markers](../../docs/PERFETTO.md)

### Open a local flow test report

In **History → Open a flow test report**, choose the JSON file from the
[local case runner](../../integrations/evidence/cases/README.md). Desktop
checks the case counts and pair membership in this tab. Open a row to see
the overall outcome, task result, observed effect and first difference.
In the queue example, the `wrong` trial fails because it changes the wrong
record even though its answer matches. Only reports explicitly generated with
`--private` contain sample text. Close the report when you finish. Opening
a report runs no flow, tools or models.

### Save tool calls for replay

Before a fresh Start, select **Save tool calls for replay** to retain effective
tool arguments, results and per-call artifact copies on this desktop. The
option starts unchecked. Resume uses the run’s saved choice. Tool calls still
use the flow’s declared grants and configured destinations.

After a recorded local-model run finishes, open **Run history**, choose the
run and click **Replay with revision**. Review the saved input, local model
settings and installed revision, then choose **Start replay**. The new run
can be cancelled independently. Its comparison shows the first changed
request, call or route alongside both reports. Models run again. Tools
use only exact recorded results. No new write can occur.
[Follow the History walkthrough](../../docs/RECORDED-TOOL-REPLAY.md#replay-a-revision-in-desktop-history).

Keep the original `trollm/desktop-replay-pins/<run-id>` receipt, both
installed revisions and the complete `trollm/runs/<run-id>/` folder under the
desktop data directory. Treat the journal and `tool-recording/` as private.
They can contain input values and remote results. The replay command needs
the SHA-256 of the closed `events.jsonl` and its original recordings.
[Recorded-tool replay guide](../../docs/RECORDED-TOOL-REPLAY.md)

### Adopt legacy MCP cache scratch

After finishing any active runs, stop the desktop host and any separate CLI
workers using its data. Run the desktop binary with the same data directory
and owner. Name each old generation you recognize as disposable MCP scratch
under `trollm/cache/mcp/`.

```sh
TROLLM_DESKTOP_DATA=/path/to/desktop-data \
  trollm-desktop --adopt-legacy-cache gateway-123-456-789
```

The command takes the existing desktop ownership lock and checks each of up
to 16 named directories for the old cache layout and its matching data and
metadata files. It reports counts of adopted and skipped generations. The
next explicit Start or Resume collects registered scratch within the normal
work budget. Directories with unknown files, links, or incomplete ownership
evidence stay in place.

## Hosted inference

An operator can assign model slots in an installed bundle to a compatible
chat completions endpoint. The desktop runs the graph, tools, validation,
budgets and journal locally. Setting up MLflow or an evaluation endpoint
does not activate hosted inference.

1. Identify the bundle's installation digest. For an ordinary `.tar` bundle,
   run `tar -xOf flow.tar manifest.json | sha256sum`. The authenticated flow API
   also returns it as `installationSha256`. The manifest pins the registry,
   prompts, setup and flow together.
2. Mount a profile JSON file read-only and set
   `TROLLM_DESKTOP_HOSTED_MODELS_FILE` to its absolute path. The `flows` keys
   are installation digests, and their nested keys are declared model
   slots. Restart the desktop after changing the profile.
3. Open the matching flow in desktop. Preparation shows the hosted model and
   revision. Explicit Start sends the rendered prompt for each hosted step,
   which can include user input and saved tool observations. The desktop
   does not contact the inference service during startup or preparation.

Example profile for the **Summarize text** starter's `coder` slot. Replace the
illustrative digest with the manifest digest of the installed starter.

```json
{
  "version": 1,
  "flows": {
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef": {
      "coder": {
        "endpoint": "https://inference.example.org/v1/chat/completions",
        "model": "summary-model",
        "revision": "serve-build-42",
        "tokenFile": "/etc/trollm-inference/token",
        "caFile": "/etc/trollm-inference/ca.pem",
        "timeoutSeconds": 60
      }
    }
  }
}
```

- `endpoint` is the full HTTPS chat completions URL without user info, query
  parameters or fragments. Plain HTTP is available for numeric loopback
  test fixtures. The adapter disables redirects and environment proxies.
- `tokenFile` and `caFile` are optional absolute paths. Mount the bearer
  credential separately from the profile. Public Web PKI roots are built
  in. Mount a PEM CA bundle for a private endpoint such as an OKD service
  with an injected service CA.
- `model` must match the returned model ID. `revision` is the operator's
  serving revision. An optional `expectedSystemFingerprint` requires that
  exact provider value. Pin the serving deployment and update the revision
  when changing its model, configuration or bearer credential principal.
- `timeoutSeconds` defaults to 60 and accepts 1–120 seconds. The authored
  task and run allowances further bound each call. `temperature` defaults
  to 0.2 and accepts 0–2. `topP` defaults to 0.95 and accepts values above
  0 through 1.
- The service must accept non-streaming chat with `max_tokens` and return
  unsigned integer prompt, completion and total token counts. Prompt and
  completion counts must add up to the reported total. The JSON response body
  is limited to 256 KiB even when HTTP delivers it in chunks. The request output ceiling is
  bounded by the task, remaining frame budget and authored slot context.
  The endpoint owns tokenization, so the pre-request input token count is
  unavailable. Trollm checks reported input plus output against the slot
  context and frame budget before advancing. The endpoint's actual context
  capacity is unavailable through this transport. The
  adapter sends once per invocation. Authored task retries still apply, and
  an upstream service can continue work after a client-side timeout. An
  operator cancel stops the graph at its next execution boundary and can wait
  for an in-flight hosted call to return or time out. An interrupted model
  journal record leaves the token counts unknown.

A local model with the source `urn:sha256:<model SHA-256>` must be supplied
by the desktop operator. Put the verified file at
`models/<sha256>-<sizeBytes>.gguf` inside the desktop data directory. The
setup screen checks the stored file and provides no download action for
that source. An operator-selected hosted slot continues to use its
configured inference endpoint.

Hosted slots need no local weights. The default `toolMode` is `prose` and
supports tool-free reasoners and coders. Authored direct-tool steps can
supply their saved results to a hosted model. For a llama.cpp-compatible
endpoint with the chat `grammar` extension, the operator can opt in to
`"toolMode": "llamaCppGbnf"`. That profile accepts a model task with single-call completion and one or more
built-in local reads or reviewed remote reads. Remote grants require an
explicit read policy, descriptor digest and protocol version. The gateway
verifies the pinned catalog, a positive read-only hint and the selected
call's arguments before dispatch. Prepared calls, mutation policies and
remote passthrough, cache or pagination policies block Start. The profile also accepts a sole
`flow.choose` grant for a runtime route. The adapter submits the authored
grammar and checks for one complete fence. The local executor still validates the grant,
model-owned arguments, bindings and dispatch arguments. Unsupported task
contracts block Start. Use local coder slots for other model tool tasks.

Explicit Resume requires the saved installation and profile, including its
declared revision and CA bytes. The journal records endpoint and profile
digests, declared revision, returned identity checks, provider-reported
usage, authored slot context, requested output tokens, whether a tool
grammar was sent, and transport elapsed time. Native
prefill, decoding and first-token measurements are unavailable for this
path. The operator endpoint and credentials are absent from those fields.

## Downloads, credentials and recovery

Model downloads retain partial files for explicit continuation. A model becomes
ready only after its declared size and full SHA-256 have been checked. Existing
files are checked again after a host restart. Do not edit model files while a
run is preparing or using them.

Connections can use an endpoint-bound manual bearer token or supported browser
OAuth. Browser OAuth uses public Web PKI, same-origin authorization-server
metadata, public-client registration and PKCE. The provider must accept the
desktop loopback redirect. Private CA installation and separate third-party
authorization issuers are not supported by this preview.

Credentials are encrypted in the local vault. API session tokens stay in the
browser's session storage. Neither belongs in a flow bundle or image. A run
retains its selected endpoint and credential identity; replacing a connection
does not switch that run to another account. A running worker can retain its
already-bound manual token. Use the run's controls to stop work.

Closing the browser does not stop the host. Stopping the container interrupts
running work. Reopening trollm does not automatically resume it: use History
and explicit **Resume** where offered. A failed or interrupted mutation may
already have taken effect, and recovery can refuse to replay it. If Start loses
its response, check History before starting another run.

Losing the desktop passphrase prevents decrypting its saved connection
credentials. Exported diagnostics can contain the flow's inputs and tool results.

## Stop, update or pin the image

Finish or stop an active run in the app before stopping the container.

```sh
docker stop trollm-desktop
```

The container is removed on exit. Docker retains the named volume
`trollm-desktop-data`. Run the [install and start commands](#install-and-start)
again to pull the current preview and recreate the container with the same
volume. Pulling an image does not replace a running container. Keep the volume
to preserve your installed flows, models, credentials and history.

The `:preview` tag advances when a new preview build is published. For a
repeatable install, copy the Desktop image reference from **Exact images and
source** in the notes for your chosen release. Use the full
`ghcr.io/e2llm/trollm-desktop@sha256:<digest>` reference in both Docker commands.
For a Helm deployment, use the Desktop and Flow Review digests from the same
release. [Release notes](https://github.com/e2llm/trollm/releases) · [Helm image pins](../../deploy/helm/trollm/README.md#pin-release-images)

## Build from source

Run these commands from the repository root with Docker and Compose installed.

```sh
docker build \
  --file apps/desktop/Containerfile \
  --tag localhost/trollm-desktop:local .
docker compose --file apps/desktop/compose.yaml up --detach
```

The GNU compiler and model engines build in the Rust image. The final
container uses a pinned Wolfi glibc runtime with a UTF-8 locale. The build
retrieves OpenMP from `packages.wolfi.dev` for x86-64 or ARM64, checks its
SHA-256 and installs it offline against the signed package index. Both
architectures retain the package database, SPDX inventories and
[runtime notices](../../licenses/runtime/README.md).

The checked-in `Containerfile.dockerignore` limits Docker's build context.
Podman users can build the same image with an explicit ignore file:

```sh
podman build \
  --ignorefile apps/desktop/.containerignore \
  --file apps/desktop/Containerfile \
  --tag localhost/trollm-desktop:local .
```

Open **http://127.0.0.1:8080** on the Docker host. Compose creates its own
project-prefixed volume (usually `desktop_trollm-data`) for the `trollm-data`
entry in `compose.yaml`. Standalone Docker uses `trollm-desktop-data`. Each
setup opens the data in its own volume.

From the repository root, stop the source-built container with this command.
Keep the Compose project name and omit `--volumes` to reuse its data on the
next start.

```sh
docker compose --file apps/desktop/compose.yaml down
```

## Container settings

| Variable | Purpose | Container default |
| --- | --- | --- |
| `TROLLM_DESKTOP_BIND` | Listener inside the container | `0.0.0.0:8080` |
| `TROLLM_DESKTOP_ORIGIN` | Exact browser origin and OAuth callback base | `http://127.0.0.1:8080` |
| `TROLLM_DESKTOP_ORIGIN_ALIAS` | Optional explicitly allowed loopback alias | unset |
| `TROLLM_DESKTOP_DATA` | Private persistent directory, owner-only permissions | `/data` |
| `TROLLM_DESKTOP_WEB` | Built browser assets | `/app/web` |
| `TROLLM_DESKTOP_STARTERS` | Checked starter bundles | `/app/starters` |
| `TROLLM_DESKTOP_HOSTED_MODELS_FILE` | Operator-supplied hosted model profiles | unset |
| `TROLLM_DESKTOP_PERFETTO_URL` | Trusted Perfetto UI directory for explicit viewing | unset |
| `TROLLM_DESKTOP_PERFETTO_EMBED` | Enable direct trace transfer to an explicitly paired cross-origin viewer | `0` |

### Pair a Perfetto viewer

The Desktop browser retains the login and makes its authenticated trace
request only after an explicitly selected viewer responds. Use a dedicated,
trusted viewer origin with a hostname distinct from every configured
Desktop origin and alias. Sharing a hostname across ports does not isolate
host cookies. If your reverse proxy sets cookies for a parent domain, use a
viewer outside that cookie scope. The whole recording is visible to the
selected viewer.

For a local example, use Desktop at `http://127.0.0.1:8080` without the
`localhost` Desktop alias, and Flow Review at `http://localhost:8081`.
Add these settings when starting the **Desktop** container.

```sh
--env TROLLM_DESKTOP_PERFETTO_URL=http://localhost:8081/perfetto/ \
--env TROLLM_DESKTOP_PERFETTO_EMBED=1
```

On the **Flow Review** container, publish its internal port 8080 as local
port 8081 and set the exact paired origins.

```sh
--publish 127.0.0.1:8081:8080 \
--env FLOW_REVIEW_PERFETTO_ORIGIN=http://localhost:8081 \
--env FLOW_REVIEW_PERFETTO_PARENT_ORIGIN=http://127.0.0.1:8080
```

For remote deployments, use the respective exact HTTPS origins and trusted
TLS proxies. HTTP is limited to loopback. The configured viewer directory
must end in `/perfetto/` for the paired frame. Both services need the
settings above. See the [viewer deployment guide](../flow-review/deploy/README.md#pair-a-viewer-with-desktop).

On a recording in History, review the displayed viewer URL and select
**View in Perfetto**. The browser opens the sandboxed viewer within the
Desktop page and transfers only the trace after the exact viewer window and
origin respond. Use **Close viewer** to cancel or leave it. If framing or
stream transfer fails, you can **Download Perfetto trace**. A browser without
transferable streams can buffer up to 32 MiB for the viewer. The
**Open viewer separately** link opens a new tab independently, with no
automatic trace transfer. Leave `TROLLM_DESKTOP_PERFETTO_EMBED` unset to
offer only that manual viewer link and file download.

The health command is `/app/trollm-desktop --healthcheck`. Dependency notices are
under `/app/notices`; browser notices are also included with the static assets.
The standard CPU image includes llama.cpp and the BitNet I2_S engine. Docker
selects the matching **linux/amd64** or **linux/arm64** image. Use the small
BitNet example bundle and download its pinned weights through the desktop UI.
The explicitly selected `stub` source build serves simulated models for
development. [Run BitNet on Linux](../../docs/BITNET.md#try-it-on-linux)

## Development checks

Use the pinned Rust toolchain and the Node version required by
`web/package.json`. Run these source and stub checks from the repository root.
They require no model files.

```sh
cargo fmt -p trollm-desktop -- --check
CARGO_BUILD_JOBS=2 cargo clippy --locked -p trollm-desktop \
  --no-default-features --features stub --all-targets -- -D warnings
CARGO_BUILD_JOBS=2 cargo test --locked -p trollm-desktop \
  --no-default-features --features stub
CARGO_BUILD_JOBS=2 cargo test --locked -p trollm-desktop \
  --no-default-features --test hosted
npm --prefix apps/desktop/web ci
npm --prefix apps/desktop/web run typecheck
npm --prefix apps/desktop/web run build
```

The web build includes the [shared language menu](../web-ui/README.md)
and the catalogues in [web/src/locales](web/src/locales/). Keep the repository
layout when building outside a container.

Install Playwright Chromium, or set `PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH` to a
local Chromium executable. The default browser suite starts a local Vite
server and exercises the interface with mocked API responses. The actual-host
test runs only when a desktop URL is supplied.

```sh
npm --prefix apps/desktop/web exec -- playwright install chromium
npm --prefix apps/desktop/web run test:browser
```

The browser suite exercises exact frame provenance, a blocked/redirected
viewer, cancellation, transfer timeout and the bounded buffer fallback.
To also exercise the actual pinned Perfetto UI, provide a local extracted
viewer asset directory containing `index.html` and a synthetic or approved
trace file. The browser test serves them through a separate intercepted origin.

```sh
TROLLM_TEST_PERFETTO_DIR=/path/to/perfetto \
TROLLM_TEST_PERFETTO_TRACE=/path/to/fixture.pftrace \
  npm --prefix apps/desktop/web run test:browser -- --grep 'real pinned Perfetto viewer'
```

To exercise the running host, point `host.spec.ts` at a disposable desktop
instance with the `stub` backend and built browser assets. The test imports a
flow and saves a run. To use a native host, also set
`TROLLM_DESKTOP_BROWSER_REAL_MODE=llama` and prepare the **Summarize text** model
before running the test. For the standard dual-engine host use
`TROLLM_DESKTOP_BROWSER_REAL_MODE=bitnet` and prepare the imported
**BitNet prose reasoning** bundle.

```sh
TROLLM_DESKTOP_BROWSER_URL=http://127.0.0.1:18080 \
  npm --prefix apps/desktop/web run test:browser -- host.spec.ts
```

`deploy/smoke.py` checks an actual endpoint and a direct-call fixture. Its optional
`--real-model` mode permits a download of the flow's pinned model. With
`--expect-backend llama` it selects **Summarize text**. With
`--expect-backend bitnet` it selects the imported **BitNet prose reasoning**
flow. Each native check verifies a
native report. Report scripted, native-model and authenticated browser results
with the exact build tested.
