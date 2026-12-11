# Security

## Report a vulnerability

Use **Security → Advisories → Report a vulnerability** to send the maintainers
a private report. Include the affected version or source revision, the impact
and the smallest example that demonstrates it. Remove credentials, customer
records and personal information from attachments. If the reporting button
is unavailable, ask the maintainers to enable it without describing the
vulnerability in a public issue.
[Report privately on GitHub](https://github.com/e2llm/trollm/security/advisories/new)

## Supported scope

Security fixes target current source and maintained releases. For an APK,
report its version and SHA-256 from the release’s build identity. For a
container, include its image digest. [Release identities](docs/VERSIONING.md)

## Trust and data handling

A flow’s manifest verifies that its files match the supplied checksums.
Choose an author you trust and review the tools, endpoints and model downloads
before starting. A connected tool can read data or make changes using the
access you grant. Preserve the original evidence if an interrupted write may
already have taken effect.

Android runs models locally. Connected tools, sign-in and model downloads use
the network. On the Linux desktop, a flow slot explicitly configured for hosted
inference sends its model request to that service. Use connection settings or
your deployment’s secret storage for credentials. Run records, tool recordings
and diagnostic exports can contain input text, tool results or device details.
Review the exact contents before sharing or sending them.
[Android data guide](docs/ANDROID-DATA.md) · [Hosted inference on desktop](apps/desktop/README.md#hosted-inference) · [Security controls](docs/SECURITY-ENTERPRISE.md)

## Dependency checks

Flow Review’s build requires clean full and production npm audits.
[Audit policy and advisory history](docs/SECURITY-EXCEPTIONS.md)
