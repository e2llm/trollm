# Exchange a reviewed MCP read tool

These commands exchange a selected MCP tool's schema and authored field
ownership between a trollm bundle and a supported Playground server
reference. The native discovery client negotiates the selected MCP version
over HTTPS and reads the complete paginated `tools/list` catalog. The
Python authoring commands work on local files. Tool execution remains a
separate explicit workflow action.

Use the repository's [Python dependencies](../../scripts/requirements.txt)
and native inspector. The examples use the packaged
[Browse and summarize flow](../../flows/starters/browser-summary/).

Discovery binds the exact HTTPS endpoint text by SHA-256 and retains the negotiated
MCP protocol. Re-discover under the intended identity at each new endpoint.
The derived policy checks the reviewed descriptor and protocol when it obtains
its catalog. Playground registers an entire server. The set that clients can
see depends on that server's current authorization; a snapshot observed by
one account cannot impose a per-tool restriction on another account.

## Check connected tools

In Android's ordinary flow setup, look under **Before you run**. On Desktop,
open the flow and look under **Service connections**. Choose **Check connected
tools** beside the saved connection or the flow's fixed anonymous endpoint.
Check the displayed service first. The action contacts that service under the
selected identity, including any required sign-in refresh. It sends no flow
input or tool arguments. Opening setup, a local-only flow, a connection the
flow never uses and replay all avoid discovery.

| Result | What you can rely on |
| --- | --- |
| **Ready** | This account could see each required tool in the completed list. The current descriptor passed the supported checks. |
| **Needs attention** | Inspect missing tools, protocol or descriptor changes, unsupported definitions and argument conflicts. Review before accepting a change. |
| **Could not check** | A login problem or an incomplete list leaves visibility unknown. Reconnect or try again. |

The result shows the check time. It belongs to the installation, endpoint and
credential selection on this screen. Repeat the check after changing any of
them. It creates no run, starts no inference, and changes no grant, policy or
pin. The operator screen omits this owner action, as do managed source
profiles. A denied remote permission stops the check before credential lookup
or network access. Checks stay advisory, so a failed optional remote check
leaves local work available. The runtime still enforces its own checks on use.

For each task the client considers the tool's top-level required fields,
authored fixed values, input and variable bindings, allowed model fields and
setup constraints. A direct tool task has no model-supplied fields. An open
model field is possible input, with no guarantee the model will supply it.
The check cannot verify future values or a remote operation's outcome. The
installed flow retains a reviewed digest. Use **compare** below with two
retained descriptors for a field-by-field review. Capability hints such as
`readOnlyHint` describe the service's claim and confer no permissions.

## MCP revisions in 2.6

Android, Desktop and the native inspector use the same Rust client. The
[stable revision window](https://modelcontextprotocol.io/specification/versioning)
for Streamable HTTP discovery, paginated tool lists and tool calls is
**2026-07-28** and **2025-11-25**. The dates identify the wire protocol.
The application build and the v1/v2 discovery receipt formats are independent.

- [2026-07-28](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)
  starts with `server/discover`. Requests include client information, empty
  client capabilities and protocol metadata, with matching HTTP version,
  method and applicable name headers. There is no legacy session.
- [2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle)
  uses `initialize`, checks the returned version and tools capability, then
  sends `notifications/initialized`. Later requests carry the negotiated
  version and any assigned session ID.
- Without a pin, a legacy HTTP 400 on discovery selects the handshake.
  A recognized version error must explicitly offer an implemented alternative.
  Authentication failures, header errors, timeouts and tool errors never
  trigger a downgrade. Existing explicit March and June 2025 pins remain
  available on a best-effort basis. A mismatch stops execution of that tool.
  Review a new discovery before authoring a replacement pin.
- After discovery or initialization, **Check connected tools** uses only
  `tools/list`. The client limits a catalog to 16 pages, 1,024 tools, 4 MiB
  of serialized results and a 30-second discovery budget. Duplicate tools,
  repeated cursors and incomplete pages invalidate the check. The runtime
  prepares the whole eligible catalog together. If another tool's schema
  or reviewed pin blocks preparation, the check reports incomplete discovery
  without naming that tool or exposing its schema. A fresh check starts with
  a new client and no cached catalog.
- Ordinary tool execution handles JSON and SSE replies. A request for
  additional input is unsupported. The transport never retries a tool call
  to negotiate compatibility. A lost write acknowledgement still needs
  review before anyone attempts another write.

**Review argument headers.** A modern server can mark properties with
`x-mcp-header`. The check identifies those argument paths. During execution
their values may appear in `Mcp-Param-*` HTTP headers visible to intermediaries.
Use a reviewed descriptor and protocol pin before granting such a tool.
The client rejects dispatch without those matching pins, excludes invalid
annotations, and skips absent or null values. Review the actual schema,
including nested properties, before deciding whether that exposure is acceptable.

## Discover and review

Set the endpoint, the path to its existing token file, and a private
working directory. Omit `--token-file` when the catalog is available
without a credential. Pass `--ca-file /path/to/issuer-ca.pem` for a
privately trusted TLS endpoint. Use `--protocol 2025-11-25` or another
implemented date to require that exact protocol. Omit the flag for automatic
discovery. The inspector ignores ambient bearer credentials.

Both commands accept offline `--help` and `--version`. Native discovery
writes one JSON receipt to stdout and exits 0 on success or 1 on failure.
The exchange helper exits 0 on a successful operation, including a comparison
that found drift, 1 on a validation or file error and 2 for invalid usage.
Its named outputs are published only when complete. An identical file is
accepted and an existing different file is preserved.

```sh
umask 077
work="$(mktemp -d)"
source_bundle=apps/android/app/src/main/assets/flows/browser-summary.tar

cargo run --quiet --locked -p trollm-mcp --example inspect_tool --   --server reviewed-read --tool read_page --endpoint "$MCP_URL"   --token-file "$MCP_TOKEN_FILE" > "$work/discovery.json"

python3 integrations/mcp/exchange.py export   --bundle "$source_bundle" --task read-page --tool e2llm.read_page   --discovery "$work/discovery.json" --output "$work/review.json"
```

The native bundle inventory identifies model fields, fixed fields, and
fields supplied by input or saved variables. The portable export adds
the setup descriptor's field constraints and the selected catalog
descriptor. It carries property names, never the authored bound
values or connection credentials. Check schemas received from the
server before sharing them. A schema can contain provider-authored
defaults or examples.

The catalog receipt retains its exact descriptor string and SHA-256.
Compare a previous receipt with a fresh discovery to inspect changes in
input and output schemas, required fields, capability hints, the protocol
and the number of visible tools. Add `--include-catalog` to native discovery
to capture each visible tool's name, descriptor digest and standard capability
hints in a version 2 receipt. The selected tool still carries its complete
reviewable descriptor. A tool's digest can change with its schema or capability
hints even if the number of visible tools stays the same.
[Selected descriptor format](../../schemas/mcp-discovery.v1.schema.json) · [Complete catalog format](../../schemas/mcp-discovery.v2.schema.json)

Discover an anonymous service with the token file omitted. For a signed-in
service, run discovery with the intended account. Receipts describe what that
client could see. They contain no credential or attestation of which account
made the request.

```sh
python3 integrations/mcp/exchange.py compare   --before "$work/previous.json" --after "$work/discovery.json"
```

When both receipts include catalogs, `catalogComparison` lists added, removed
and changed tool names. A comparison between receipt versions sets
`catalogComparison.available` to `false`. The tool counts still identify a
change in the number of visible tools. The selected descriptor has a 4 MiB
UTF-8 limit. Discovery receipts and portable reviews have a larger 24 MiB
file limit to accommodate JSON quoting, the bounded catalog, and the
reviewed field lists. ConfigMaps and other JSON inputs keep the 1 MiB limit.

A missing selected tool fails native discovery. Use a successful receipt
and a reviewed, explicitly authored read policy for derivation. Remote
capability hints are advisory. A destructive hint or an explicit
`readOnlyHint: false` conflicts with this read-only authoring path.

## Write a separate installable bundle

```sh
python3 integrations/mcp/exchange.py derive   --bundle "$source_bundle" --task read-page --tool e2llm.read_page   --discovery "$work/review.json" --endpoint "$MCP_URL" --auth bearer   --review-read --output "$work/reviewed-browser-summary.tar"
```

Use an existing reviewed setup descriptor. The tool name must match the
authored grant. The discovery's server alias selects the target
connection. The command moves one task's grant, preserves its field
bindings, and pins the advertised descriptor on the read policy. With a
distinct alias, any existing mutation and its connection retain their
original policy and URL. The original read policy remains available to
other tasks. Other grants, authored result rules, and model pins are
preserved. The setup checksum and bundle manifest are regenerated, and
the native reader validates both source and output. Repeating with the
same inputs produces identical bytes. A portable review is bound to its original
bundle, task, field ownership and setup constraints. To verify an already
derived result, also pass `--reviewed-source` with the original bundle.
Use fresh discovery when reviewing a different source.

Use `--baseline-discovery` to require an exact previously reviewed
descriptor and protocol. If the advertised schema introduces a required
unbound field and the existing task has no explicit `modelFields` list,
review the current prompt and acknowledge that field with
`--allow-required-model-field`. The tool refuses required fields that
conflict with the actual bindings or setup constraints.

For model tasks the exchange can rewrite a literal JSON call that names
the source alias and tool. It keeps the original prompt file available
to other tasks. Supply `--prompt-file` for a reviewed replacement when
the prompt uses another format or needs different instructions. Adding
a new grant takes a separate explicit `--add-read` operation with a
reviewed prompt, a tool-free coder task and an authored loop of at least
two steps. Omit `--tool` for that operation.

For a public endpoint, discover without `--token-file` and derive with
`--auth anonymous`. The derived bundle records the exact reviewed HTTPS
endpoint and explicitly requests an unauthenticated connection. The runtime
omits saved credentials for this connection. Use a dedicated fresh alias when
another grant uses the intended alias. An existing alias can be shared if it
already pins the same anonymous endpoint and its reviewed tools use the same
MCP protocol. Keep a child-only alias in its child
plan, since adding it to the root can enable other tools.
Bearer and OAuth connections
use credentials stored separately in the runtime vault. Use `--auth oauth`
with `--issuer https://issuer.example.org` when the provider requires a
separate issuer.

## Register and read back a Playground server reference

The Playground's ConfigMap is named `gen-ai-aa-mcp-servers`. Each
case-sensitive key maps to a JSON object with `url` and `description`.
Use the namespace selected by the platform administrator. Playground
registration refers to an entire server. Use a server that advertises
only the selected tool, or explicitly authorize all visible tools with
`--allow-broader-scope`. Review a complete `--include-catalog` receipt before
authorizing wider access. The portable file retains the schema and field
ownership because a Playground entry holds only the server reference.
[Red Hat OpenShift AI 3.5 Playground documentation](https://docs.redhat.com/en/documentation/red_hat_openshift_ai_self-managed/3.5/pdf/experimenting_with_models_in_the_gen_ai_playground/Red_Hat_OpenShift_AI_Self-Managed-3.5-Experimenting_with_models_in_the_gen_AI_playground-en-US.pdf)

For a new ConfigMap, generate a create proposal:

```sh
python3 integrations/mcp/exchange.py playground-plan   --namespace "$PLAYGROUND_NAMESPACE" --key ReviewedRead   --endpoint "$MCP_URL" --description "Approved browser read tool"   --discovery "$work/review.json" > "$work/proposal.json"
jq '.resource' "$work/proposal.json" > "$work/create.json"
```

Review that file before using `oc create -f "$work/create.json"`.
When the ConfigMap already exists, save a live snapshot:

```sh
oc -n "$PLAYGROUND_NAMESPACE" get configmap gen-ai-aa-mcp-servers   -o json > "$work/current.json"
python3 integrations/mcp/exchange.py playground-plan   --namespace "$PLAYGROUND_NAMESPACE" --key ReviewedRead   --endpoint "$MCP_URL" --description "Approved browser read tool"   --discovery "$work/review.json" --current "$work/current.json"   > "$work/proposal.json"
```

A merge-patch proposal changes only the selected key and carries the
live `resourceVersion` for a guarded update. Inspect `operation`.
For `merge-patch`, extract `.patch` to a file and apply with
`oc patch configmap gen-ai-aa-mcp-servers -n "$PLAYGROUND_NAMESPACE"
--type=merge --patch-file "$work/patch.json"`. The API rejects a stale
version. An identical entry yields `noop`; a different entry under the
same key needs explicit `--replace-key`.
[Kubernetes conditional API updates](https://kubernetes.io/docs/reference/using-api/api-concepts/#updates-to-existing-resources)

To read an endpoint back, take a fresh snapshot and convert the
reference to a connection profile:

```sh
oc -n "$PLAYGROUND_NAMESPACE" get configmap gen-ai-aa-mcp-servers   -o json > "$work/current.json"
python3 integrations/mcp/exchange.py playground-read   --configmap "$work/current.json" --namespace "$PLAYGROUND_NAMESPACE"   --key ReviewedRead --auth bearer > "$work/connection.json"
```

Use `--profile "$work/connection.json"` in place of the connection
flags to derive from the readback. Discover at that exact endpoint
before adoption and compare the resulting receipt with the reviewed
descriptor. Use `--auth anonymous` when reading back a public endpoint.
The Playground reference carries only the endpoint and description, so
the auth choice is explicit at readback. Anonymous access still exposes
every tool visible to that client, and the same scope check applies.

## Checks

Use the in-tree native inspector or pass a previously built binary
with `--inspector`. Offline tests exercise schema drift, case-sensitive
guarded ConfigMap proposals and scope checks. Set the inspector path
to also exercise the packaged bundle and its new read grant.

```sh
cargo build --locked -p trollm-flow-review --example tool_requirements
TROLLM_MCP_TEST_INSPECTOR=target/debug/examples/tool_requirements   python3 -m unittest discover -s integrations/mcp
```
