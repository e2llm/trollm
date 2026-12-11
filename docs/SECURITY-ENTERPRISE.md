# Security and auditability for deployments

Run flows from authors you trust. A flow can choose remote endpoints and request
tool operations that read or change data using the access you grant. The bundle
manifest lets you verify its contents. Publisher authentication requires a
separate trusted distribution channel. Use the private reporting channel for
vulnerability reports. [Security policy](../SECURITY.md)

## Runtime protections

| Boundary | What you can verify |
| --- | --- |
| Bundles and models | Android validates bundle member paths, enforces size limits and checks member hashes before admission and verifies pinned model downloads by SHA-256. Raw flow bytes determine flow identity. The optional `sourceBaseline` records provenance supplied by the author. When calling the core host APIs directly, prompt paths are read with the host user's filesystem authority. |
| Routing and evidence | The executor follows declared transitions and validated tool choices. The append-only journal records the path taken, tool results, mutation intents and artifact writes. The proxy keeps a separate decision log. These local records support inspection and recovery. An administrator who can change stored files can also change the audit evidence. |
| Writes and recovery | The runtime records an intent before it dispatches a tool classified as a mutation, including in a nested flow. An interrupted write can already have changed the external system. Unsafe automatic retries and recovery across uncertain writes are refused. Verify the external state before starting another write. Tool classification depends on the authored policy. Process-crash checks cover a narrower failure case than power loss. |
| Network and credentials | MCP traffic passes through the gateway to configured HTTPS endpoints. Authentication and model downloads use separate clients. Android keeps service credentials in Keystore-backed storage. Manual credentials are bound to the saved canonical endpoint. Older name-only entries need to be saved again. OAuth credentials have their own grant and endpoint binding. |

## Run data and remote services

Android keeps run history and diagnostics in app-private storage. Tool arguments,
results and model-failure artifacts can contain sensitive input, bound
observations, prompts and partial replies. On Unix, bounded model-failure
artifacts use mode `0600` and are removed with the run. Optional captures
can also identify the device. Review the contents before copying, saving,
sharing or sending an export. [Android data choices](ANDROID-DATA.md)

Sending a reviewed export to a configured HTTPS evidence receiver requires an
explicit action. A separate action authorizes MLflow delivery or an eligible
EvalHub evaluation. Flows cannot choose those destinations or grant permission
to reuse data for training. A desktop operator can also configure a specific
installed flow and model slot to send requests to an HTTPS inference endpoint.
Keep that service credential outside the bundle and record the requested
serving revision and returned model. [Evidence delivery](../integrations/evidence/delivery/README.md) · [Hosted inference](../apps/desktop/README.md#hosted-inference)

## Enterprise deployment limits

Deployments that require signed flow publishers, tamper-evident central audit
records, installation roles, client-certificate authentication or an
organization-wide outbound host allowlist need to enforce those controls
outside the app. Server trust roots and endpoint-bound tokens cover distinct
parts of that boundary. [Android trust settings](../apps/android/README.md#optional-additional-mcp-roots)

The app ships no automatic analytics, crash reporting, cloud history sync or
dynamic on-device plugin loading. Evaluate your own offline distribution and
rollback procedures, data classification, key rotation and multi-device log
retention for the intended environment. Release APKs include dependency and
license inventories. [Read the APK notices](INSTALL-ANDROID.md#read-the-apk-notices) · [Third-party notices](../THIRD_PARTY_NOTICES.md)
