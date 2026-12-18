# Run the flow review companion

The public image is **`ghcr.io/e2llm/trollm-flow-review`** for **Linux/amd64**.
The `:latest` tag moves when a viewer build is published. Full commit tags identify the
public GitHub source revisions used to build the images. The e2llm project
maintainers build the image from the repository's Containerfile, run the
viewer and scan the image before publishing it to GitHub Container Registry.
[Image tags and digests](https://github.com/e2llm/trollm/pkgs/container/trollm-flow-review)

## Start the viewer with Docker

Run these commands on the machine running Docker. If the Linux desktop
runtime is using port 8080, substitute 8081 for the published host port
and open the corresponding address. Keep the internal port at 8080.

```sh
docker pull --platform linux/amd64 ghcr.io/e2llm/trollm-flow-review:latest &&
docker run --detach --rm --name trollm-flow-review --platform linux/amd64 \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 1g --cpus 2 --tmpfs /tmp --publish 127.0.0.1:8080:8080 \
  ghcr.io/e2llm/trollm-flow-review:latest
```

Open `http://127.0.0.1:8080`. In 2.3.0 use **Edit** to
[customize a flow](../../../docs/FLOW-EDITOR.md) or **Traces** to view a
local recording. Choose **Review → Open files / tar** to load an
uncompressed flow bundle or **Open folder** to load its source directory.
When finished, run `docker stop trollm-flow-review`. The container is removed
when it stops. To update the viewer, stop it and repeat the pull and run commands.
Pulling an image does not restart an existing container.

## Start the viewer with Podman

The Podman launcher mounts a package directory for browsing. From the
repository root on Linux/amd64, use rootless **Podman 5.0 or newer** with
cgroups v2, Python 3 and PyYAML. Both the Podman client and runtime must meet
the minimum release for memory-backed volumes. Use `flows/starters` or your
own package directory. PyYAML is listed in `scripts/requirements.txt`.

```sh
FLOW_REVIEW_IMAGE='ghcr.io/e2llm/trollm-flow-review:latest'
podman pull "$FLOW_REVIEW_IMAGE"
python3 apps/flow-review/deploy/launch.py --packages "$PWD/flows/starters" \
  --image "$FLOW_REVIEW_IMAGE" --port 8080
```

Open `http://127.0.0.1:8080` on the host running the viewer. Choose **Open files /
tar** to load an uncompressed flow bundle, **Open folder** for a source directory,
or select a flow from **Mounted packages**. To use a different loopback port,
change `--port` and open that port in the browser.

To stop the viewer, run `podman pod rm -f trollm-flow-review`. To update it,
pull the image again and rerun the launcher to replace the pod. Add `--print`
to inspect the configuration without starting Podman. The example
[pod.yaml](pod.yaml) can also be customized directly.

## Pin a published image

For a repeatable deployment, copy the Flow Review image reference from **Exact
images and source** in the notes for your chosen release. Use the full
`ghcr.io/e2llm/trollm-flow-review@sha256:<digest>` reference in both Docker
commands or as `FLOW_REVIEW_IMAGE` for Podman. The example [pod.yaml](pod.yaml)
uses its own pinned digest. For a Helm deployment, use the Desktop and Flow
Review digests from the same release. [Release notes](https://github.com/e2llm/trollm/releases) · [Helm image pins](../../../deploy/helm/trollm/README.md#pin-release-images)

## Build locally with Podman

Run from the repository root.

```sh
podman build --format docker --ignorefile apps/flow-review/.containerignore \
  -f apps/flow-review/Containerfile -t localhost/trollm-flow-review:dev .
python3 apps/flow-review/deploy/launch.py --packages "$PWD/flows/starters" \
  --image localhost/trollm-flow-review:dev --port 8080
```

## Hosting and data

The container runs as UID/GID 10001 with a read-only root filesystem and
read-only package mounts. Make the package directory readable by the mapped
user. On SELinux hosts, arrange a container-readable label for that directory.
The launcher leaves host file permissions and labels as it found them.

The pod limits memory to 1 GiB and CPU to two cores. Podman needs delegated
cgroup controllers to enforce those limits when running rootless. The 1 GiB
memory limit includes the memory-backed `/tmp` volume used for uploads. The
server removes staged uploads after inspection. Removing the pod discards
temporary storage. Export review feedback before leaving or reloading the page.

The launcher listens on loopback by default and waits for `/healthz`. View
failures with `podman pod logs trollm-flow-review`. To serve a remote browser,
configure a TLS and access-control reverse proxy. Anyone who can reach the
viewer can inspect the packages it serves.

## Dependency notices

The image includes the Rust server's dependency texts at
`/app/notices/THIRD_PARTY_NOTICES.txt` and a SHA-256 inventory at
`/app/notices/third-party-manifest.json`. The locked Linux/amd64 release build
provides the package list. The inventory includes build dependencies and
procedural macros, exact upstream supplements, nested texts for bundled code,
and the installed Rust toolchain's standard-library copyright and license
bundle. The browser dependency notices are at `/app/web/third-party-notices.txt`.
Runtime license notices are under `/usr/share/licenses/trollm-runtime/`.
The pinned runtime retains its APK package database and per-package SPDX
records under `/var/lib/db/sbom/`.
Use `podman cp` or `docker cp` to retrieve these files from a created container.

## Check a local image

From the repository root on the Linux host running Podman, run the container
smoke check against the image you built.

```sh
python3 apps/flow-review/deploy/smoke.py --image localhost/trollm-flow-review:dev
```

The check creates a disposable pod and verifies the effective non-root UID,
visible read-only mounts, tmpfs, kernel resource limits, health, imports and
staging cleanup. It needs access to the container's `/proc` state and cgroup
files on the same host. Rootless checks also require subordinate UID/GID
mappings and delegated CPU and memory controllers. The smoke removes its pod
when it finishes. Set `PODMAN` to a Podman command with flags if the launcher
or smoke needs a separate image store.

## Optional personal Send to phone

A 2.4 self-hosted instance can publish immutable personal editor revisions for
explicit pull by a paired phone. Use an HTTPS origin controlled by one owner.
The normal public/static viewer and the existing container launch commands have
this API disabled. It supports the checked tool-free editor subset, with a
maximum archive size of 2 MiB. It has no runtime, model or MCP credentials.

Create a private persistent directory on the host and a separate owner bearer
file. On Linux with rootless Podman, map your host UID/GID to the image's
10001:10001 user.

```sh
install -d -m 700 "$HOME/.local/share/trollm-personal"
install -d -m 700 "$HOME/.config/trollm-personal"
(
  umask 077
  openssl rand -hex 32 > "$HOME/.config/trollm-personal/owner"
)
```

Run the image for the release you intend to use, pinned as described above.
The owner file is mounted read-only and the publication directory is writable.
The image still runs its server on loopback through the host port.
Set `PUBLIC_CERT` to the TLS leaf certificate file on the proxy host. For a
publicly trusted certificate the app verifies the platform trust chain,
hostname and the SHA-256 of the public key. This allows a certificate renewal
using the same key. The server needs only the public fingerprint.

```sh
key_pin=$(openssl x509 -in "$PUBLIC_CERT" -pubkey -noout |
  openssl pkey -pubin -outform DER | openssl dgst -sha256 -r | cut -d' ' -f1)
podman run --detach --rm --name trollm-personal \
  --userns keep-id:uid=10001,gid=10001 --user 10001:10001 \
  --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 1g --cpus 2 --tmpfs /tmp --publish 127.0.0.1:8080:8080 \
  --volume "$HOME/.local/share/trollm-personal:/personal:Z" \
  --volume "$HOME/.config/trollm-personal/owner:/owner:ro,Z" \
  --env TROLLM_PERSONAL_DIR=/personal \
  --env TROLLM_PERSONAL_SPKI_SHA256="$key_pin" \
  --env TROLLM_PERSONAL_ORIGIN=https://editor.example.net \
  --env TROLLM_PERSONAL_OWNER_FILE=/owner \
  "$FLOW_REVIEW_IMAGE"
```

Use the hostname in your certificate and browser address for
`TROLLM_PERSONAL_ORIGIN`, with an explicit port if HTTPS is on a port other
than 443. Omit the trailing slash. Run the included
[nginx reverse proxy example](personal-nginx.conf) after adapting its hostname
and TLS files. Keep the backend port inaccessible from the network. Use your
ordinary certificate issued by a trusted CA if available. For a private certificate, replace the public key setting with
`TROLLM_PERSONAL_CERT_SHA256` as described below. Supply exactly one pin.

The private index holds a random instance identity and a binding to the
owner, origin, pin and trust mode. On a change, restart the service with
the new settings. It invalidates every outstanding grant and invitation
while preserving published revisions. Pair each phone again. Never copy
one active store to a second instance without rotating the owner key.

### Pin a private self-signed certificate

For a private host without a public CA certificate, choose a stable DNS name
that both the phone and browser resolve to your server. On the proxy host,
create a local cert and key with that name in the certificate SAN.

```sh
install -d -m 700 "$HOME/.config/trollm-personal/tls"
(
  umask 077
  openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 365 \
    -subj "/CN=editor.example.net" \
    -addext "subjectAltName=DNS:editor.example.net" \
    -keyout "$HOME/.config/trollm-personal/tls/editor.key" \
    -out "$HOME/.config/trollm-personal/tls/editor.crt"
)
openssl x509 -in "$HOME/.config/trollm-personal/tls/editor.crt" \
  -outform DER | sha256sum
```

Configure the reverse proxy with that certificate and key at their actual
private paths. Copy the SHA-256 hexadecimal value printed above into an
additional container environment argument
`--env TROLLM_PERSONAL_CERT_SHA256=<certificate-sha256>`. The fingerprint
must come from this certificate through your trusted administrative channel.
Install or trust the exact public certificate in the editing browser's
platform trust store through its normal certificate procedure. When pairing
on the phone, verify the same origin and fingerprint against the owner's
copy through a trusted channel. The phone can pin that single explicitly
approved certificate. Certificate replacement requires new approval. Keep
certificate validation and hostname checking enabled.

### Owner operations and persistence

Open the editor at the configured HTTPS address and use the owner bearer
from the private file in the personal publication controls. Transfer pairing
details only to the intended phone. A code expires after five minutes and
can be redeemed once. Each device receives an independent pull grant for one
project. Pull and review the revision on the phone before confirming its
installation. Revoke a device in the publication controls or disconnect on
that phone. Revocation invalidates the grant and does not remove installed
phone copies or start a run.

The server stores the actual published archive, its archive, root and manifest
hashes, parent and version, and token/code hashes. Devices cannot upload,
publish, fetch another project or exchange credentials with the runtime.
Publishing checks the expected current parent and a request idempotency key.
An intervening publication is a conflict. The browser retains the author's
draft so the owner can choose the next parent or keep the independent copy.
Repeated identical requests with the same key return the original publication.

The dedicated directory holds an atomically updated private index and
immutable archives. A removed or replaced container leaves this data on the
host. Back up the directory and owner file separately while the container is
stopped. Start only one container against a given directory. Changing the
owner bearer requires replacing the file and restarting the server.
Limits are 16 projects, 64 revisions per project, 128 total publications or
128 MiB of archived bytes, 256 idempotency keys, 16 outstanding pairing
codes and 64 grants per instance. Existing published revisions are retained
at capacity. The server also limits concurrent personal operations and
failed code redemptions to 32 per five-minute window.

The API uses the same origin as the editor and sends non-cacheable responses.
The reverse proxy must preserve the actual Host and avoid logging
authorization headers or request bodies. Do not expose the private mount
as a static directory, package catalogue, backup download or public share.
Test access through the configured HTTPS address. An unauthenticated
`GET /api/personal/v1/status` returns the service version, origin and optional
certificate fingerprint. Ordinary viewer deployments return 404 on that
endpoint. All publication and grant operations require their designated
owner or device authorization.


## Pair a viewer with Desktop

Only a dedicated Flow Review deployment needs these settings. By default,
the bundled viewer is framed only by its own origin and other Flow Review
pages refuse framing. Camp and ordinary local-viewer deployments keep that
policy.

Choose a separate trusted hostname outside the Desktop's cookie scope. Add
the viewer's exact HTTPS origin and the Desktop's exact HTTPS origin to the
Flow Review container. For local use, HTTP is permitted on loopback. For
example, Desktop at 127.0.0.1 port 8080 and this viewer at localhost port
8081 can be paired as follows. Leave the Desktop localhost alias disabled.

```sh
--publish 127.0.0.1:8081:8080 \
--env FLOW_REVIEW_PERFETTO_ORIGIN=http://localhost:8081 \
--env FLOW_REVIEW_PERFETTO_PARENT_ORIGIN=http://127.0.0.1:8080
```

On the Desktop container set `TROLLM_DESKTOP_PERFETTO_URL` to
`http://localhost:8081/perfetto/` and `TROLLM_DESKTOP_PERFETTO_EMBED=1`.
Both services require exact origins without a trailing slash in their
origin settings. Keep the trailing slash on the viewer directory URL.

Remote deployments use HTTPS, with the respective browser hostnames in
these settings. Preserve the browser Host header at the viewer's proxy.
The app grants the configured Desktop origin frame-ancestor permission
only for the viewer entry at `/perfetto/` and `/perfetto/index.html` on
the configured viewer host. Keep the rest of its browser security policy
intact. Do not share a generic viewer ancestor policy on Camp or expose a
Desktop proxy login cookie to the viewer domain.

The Desktop frame is sandboxed and keeps the login and trace API on the
Desktop side. When a paired viewer is unavailable, the user can keep the
saved file and open it from the separate viewer tab. If deploying without
a cooperating viewer, omit the embedding setting altogether.
[Desktop setup](../../desktop/README.md#pair-a-perfetto-viewer)
