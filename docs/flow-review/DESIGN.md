# Flow review design

Use the viewer to inspect a flow before running it. [Implementation and checks](IMPLEMENTATION.md)

## Purpose and workflow

Make large LLM-authored flow packages understandable enough for a human to give
useful feedback. One browser page presents purpose, inputs, expected results,
business phases, consequential operations, limits and recovery. Selecting a
phase or node reveals the executable graph, prompts, bindings and source.

Attach a comment to a node, task or prompt and export the Markdown feedback
to the author. Load the revised package alongside the original to compare
exact fields and prompt text. Edits and flow execution happen outside the viewer.

## Page and progressive detail

The desktop layout uses the available monitor width and height.
The page is a three-pane workspace: phase/node navigation on the left, an always
visible graph canvas in the center, and independently scrolling details on the
right. Target desktop windows of at least 1180 pixels; a stacked mobile layout is
outside this scope. Long prompts and expanded details must not move the canvas
or create a document-length scrolling page.

- Header: package/revision, open/upload, baseline comparison, validation, export
  feedback. Reload mounted packages explicitly; never overwrite an open review.
- Compact package context: authored purpose and validation stay above the workspace;
  phase navigation stays beside the graph. The right-hand Package tab contains
  the full input/result descriptions, setup, budgets and validation/root selection.
  Facts derived from executable sources include roles, tool grants, mutations,
  routes, completion checks and limits. Descriptions are labelled as authored.
- Graph: auto-layout the current phase/subflow left to right, with fit/zoom/search.
  Open the phase containing the entry step when authored phases are available.
  Begin at readable scale around the selected/entry node; explicit Fit graph
  provides the full overview, and **Focus on selected node** makes the chosen step readable.
  A minimap and panning make longer paths navigable without microscopic labels.
  Each task card shows its execution mode. Model tasks list their granted tools.
  A direct tool task displays its fully bound call. Label verified, route, error, iteration, pause and resume
  edges distinctly, with arrows and separate return/recovery lanes. Adjacent
  nodes outside the current phase appear as labeled boundary cards; selecting
  one opens its phase and inspector. Boundary expansion is capped at 40 nodes
  with an explicit count of omitted connections. Never omit exceptional edges
  without a visible indication.
  Disclose runtime defaults, such as a task's zero-retry failure policy when
  `onError` is omitted, separately from authored transitions. Renderer IDs must
  not collide with source node IDs or impose additional naming restrictions;
  labels, selection and feedback retain the original source identity.
- Subflows and foreach: reveal their body/between references and return behavior;
  allow navigation without expanding every iteration into separate cards.
- Inspector: task definition, base prompt, node supplement, template bindings,
  output/artifact requirements, completion/recovery, permitted tools and arguments.
  Show a static instruction preview with unresolved runtime values identified.
  Node, Package, Source, Feedback and Changes tabs share the independent right
  pane. Choosing a node or source opens its relevant tab; comment actions open
  Feedback. The target and revision stay pinned until the user adds or
  discards the comment, including while the browser saves the draft.
- Limits: distinguish generation limits, task-loop limits and flow-frame budgets.
  Explain omission/defaults and actual timeout enforcement. Reserved inactive
  `input.promptTemplate` must be visibly inactive. Package model/setup defaults
  are not necessarily a particular phone's overrides.
- Shared tasks/prompts: identify every affected node. Data inputs link to their
  source where resolvable; dynamic/unresolved values remain explicit.
- Source/details are available on demand; invalid and incomplete packages remain
  inspectable with diagnostics. Unknown formats are never claimed as validated.
  Prompt comparisons retain ordinary multiline text, including quotes and
  newlines, rather than showing JSON string escapes.
- Keyboard-accessible node navigation accompanies the graph in the left pane;
  meaning is not carried by color alone. Large graphs expand incrementally.

Business groupings come from optional `flow-review.json`, supplied by the
authoring LLM. Its references are checked against the parsed graph. Every node
remains discoverable, including unassigned/unreachable nodes. Explanatory text
cannot replace executable facts. See [interface](INTERFACE.md).

## Code boundaries

Use `apps/flow-review/server/` for the independent `trollm-flow-review` Rust
workspace member and `apps/flow-review/web/` for the browser application.
Deployment files live in `apps/flow-review/deploy/`.

The Rust server reuses the core plan and registry readers and the bundle
inspection interface in the Android bridge crate. It returns a versioned
inspection document. The browser derives graph views and revision comparisons
from that document, with rendering and layout on the user's computer.
[HTTP interface](INTERFACE.md#http-api-v1)

## Input and transient storage

Podman pod, initially one non-root application container exposing HTTP 8080.
Serve built browser assets and the inspection API from the same origin.

- Read-only `/packages` mapping: discover package directories and uncompressed
  `.tar` bundles. Do not modify, recursively follow symlinks, or expose arbitrary
  host paths. Root flow and registry are chosen explicitly if ambiguous.
- Upload: existing uncompressed trollm `.tar`, or a browser-selected set of text
  source files with relative paths. No GGUF/models, runtime credentials or SDKs.
- Stage imports in request-private directories under a configurable transient
  directory, default `/tmp/trollm-flow-review`. Remove staged contents on success
  and failure. An upload is an inspection snapshot, not permanent server storage.
- Keep existing archive size/entry/member limits, plus bounded JSON input and
  bounded concurrent inspections. Reject traversal, symlinks, special files and
  duplicate normalized paths. No URL fetching or package-triggered execution.
- Render imported Markdown/labels as text or sanitized Markdown. Do not trust
  imported HTML, SVG, script, filenames or URLs. No arbitrary local file API.
- API and page use one origin; restrictive CORS, request size/time limits and
  normal security headers. Document trusted operator hosting and external TLS/
  access-control integration. This release has no accounts or shared database.

The browser stores [review notes](../../apps/flow-review/README.md#recover-or-delete-review-notes)
separately from editor projects. Persist only comment text, labels, anchors
and identifiers. Reopen matching sources to recover excerpts. Keep baseline
snapshots in memory. Warn about unsaved edits if storage is unavailable or
another tab has changed the record. Keep Markdown export available offline.
Keep packages and comments out of telemetry and third-party renderers.

## Delivery and validation

The published Linux/amd64 container serves its browser assets and inspection
API on port 8080. It runs as a non-root user with a read-only root, transient
upload storage, a local health probe and graceful shutdown. The Podman
launcher can also map a read-only package directory. The release notes list
the image digest for a given release. [Run the viewer](../../apps/flow-review/deploy/README.md)

The server tests exercise the package readers, input limits and invalid
references. Browser tests cover graph navigation and feedback against both
fixtures and the HTTP server. The Podman smoke checks actual mount and cgroup
settings on the target host. [Development checks](../../apps/flow-review/README.md#development-and-checks) · [Check a local image](../../apps/flow-review/deploy/README.md#check-a-local-image)
