# Trollm on Kubernetes and OpenShift

This chart runs the [Linux desktop runtime](../../../apps/desktop/README.md) and
[flow review viewer](../../../apps/flow-review/README.md) on Linux/amd64.
The [chart defaults](values.yaml) pin earlier Desktop and Flow Review builds.
Docker's `:preview` and `:latest` tags track the published images for their
respective channels. To use features from a specific release, such as the 2.1
desktop tool recording controls, [pin that release's images](#pin-release-images).

Desktop supports one operator per release. The desktop operator holds the
passphrase for the release's private vault, even when signing in through an
identity provider. The viewer handles inspection in temporary storage and has
its own sign-in. Give each operator a separate release and desktop claim under
a dedicated namespace with trusted workload creators. Kubernetes users with pod
execution, port-forward, workload creation or volume access are inside that
namespace's trust boundary.

Desktop and viewer can independently use any of these modes:

| Mode | How access works | Required infrastructure |
| --- | --- | --- |
| `tunnel` (default) | Kubernetes-authorized port-forward to pod loopback | `pods/portforward` access |
| `ingress` | HTTPS through a `networking.k8s.io/v1` Ingress, followed by browser OIDC | An Ingress controller, its class, DNS, and an existing TLS Secret |
| `route` | HTTPS through an OpenShift edge Route, followed by browser OIDC | The Route API, an ingress router, and DNS covered by its trusted certificate |

The optional evidence receiver supports the same exposure modes. It uses an
independent bearer credential for machine uploads. OpenShift and OKD serve
Routes with or without Red Hat OpenShift AI or Open Data Hub installed. The chart
also works with standard Kubernetes Ingress controllers configured as described
below. It creates namespaced resources and accepts references to services
provisioned separately by platform operators.

For an ARM64 desktop in a mixed cluster, set `desktop.architecture=arm64`,
select the desktop release’s multi-architecture digest in `desktop.v2Image.digest`
and use tunnel access. The viewer, receiver and HTTPS entry containers use
their existing amd64 placements. [Desktop images](../../../apps/desktop/README.md)

## Install with local port forwarding

Set your existing context and namespace names, then install from the repository
root. With Kubernetes that enforces non-root IDs, include
`--set security.platform=kubernetes` for explicit non-root IDs and a filesystem
group. OpenShift uses the namespace's restricted SCC defaults.

```sh
CONTEXT=your-context
NAMESPACE=your-project

helm upgrade --install trollm deploy/helm/trollm \
  --kube-context "$CONTEXT" --namespace "$NAMESPACE" --wait --timeout 3m
```

For viewer only, include `--set desktop.enabled=false`. For desktop only,
include `--set viewer.enabled=false`.

Run each forward in a separate terminal with the same context and namespace.
Wait for its `Forwarding from 127.0.0.1:` message before opening the page.

```sh
oc --context "$CONTEXT" --namespace "$NAMESPACE" port-forward \
  --address 127.0.0.1 deployment/trollm-desktop 8080:8080
```

Open **http://127.0.0.1:8080** and set a desktop passphrase. The browser URL must
match the configured origin exactly, including the host and port. If port 8080
is taken, set `desktop.localPort` to a free port at install or upgrade and use
that port on the left side of the forward. For example, with
`--set desktop.localPort=18180`, use `18180:8080` and open
**http://127.0.0.1:18180**.

```sh
oc --context "$CONTEXT" --namespace "$NAMESPACE" port-forward \
  --address 127.0.0.1 deployment/trollm-viewer 8081:8080
```

Open **http://127.0.0.1:8081** and use **Open files or tar** to inspect a flow
bundle. The [Check a total bundle](../../../apps/android/app/src/main/assets/flows/check-total.tar)
is a sample. The right side of each forward stays at the container port 8080.
Restart the forward after its target pod is replaced.

## Pin release images

Open **Exact images and source** in the notes for the release you want. Copy
the `sha256:…` portion of both the Desktop and Flow Review image references.
Replace the two placeholders below with those digests, then install or upgrade
from the repository root using the context and namespace above.
[Release notes](https://github.com/e2llm/trollm/releases)

```sh
DESKTOP_DIGEST='sha256:<desktop-digest>'
VIEWER_DIGEST='sha256:<viewer-digest>'

helm upgrade --install trollm deploy/helm/trollm \
  --kube-context "$CONTEXT" --namespace "$NAMESPACE" \
  --set-string "desktop.image.digest=$DESKTOP_DIGEST" \
  --set-string "viewer.image.digest=$VIEWER_DIGEST" --wait --timeout 3m
```

Use the same values when upgrading with a values file. A nonempty
`desktop.v2Image.digest` takes precedence over `desktop.image.digest`. If you
use hosted models or custom MCP trust, also set
`--set-string "desktop.v2Image.digest=$DESKTOP_DIGEST"` so the desktop workload
uses that same release build. [Hosted model configuration](#connect-a-hosted-model)

## Publish an authenticated HTTPS endpoint

Start from [Ingress values](examples/ingress.yaml) or [OpenShift Route
values](examples/openshift.yaml) and set the real DNS names, existing
controller selectors and OIDC details. Each hosted browser component needs its
own hostname and OIDC client registered at the configured HTTPS issuer. Register
the exact callback `https://<component-host>/oauth2/callback`. Supply one
authorized email address from that issuer. OpenID Connect must return a verified
email, support authorization code with S256 PKCE, and accept the component's
callback. For a private issuer CA, set `access.oidc.caConfigMap` and optionally
`access.oidc.caKey` to an existing PEM bundle.

Create an existing, separate Secret in the release namespace for each
component's OIDC client, with these keys:

| Secret key | Value |
| --- | --- |
| `client-id` | The issuer's client ID for this hostname |
| `client-secret` | The confidential client secret |
| `cookie-secret` | A distinct random 32-byte value encoded as base64url |

Supply the Secret names as `desktop.access.oidc.existingSecret` and
`viewer.access.oidc.existingSecret`. Store actual values in your Secret
management system. Rotate the cookie secret and restart the component when
revoking an operator's browser session or changing their identity. Rotating env
Secrets for an existing client also requires a pod restart.

The cluster controller terminates TLS. The app remains on `127.0.0.1:8080`.
Only an unprivileged NGINX container listens on each consumer's Service port
(8440 desktop, 8441 viewer, 8442 receiver). In browser workloads it forwards to
OAuth2 Proxy on pod loopback. It checks the exact public Host, checks that the
controller reports HTTPS, rejects foreign Origin headers, and requires the
same Origin for browser writes. OAuth2 Proxy validates the permitted identity
and provides a short-lived Secure, HttpOnly, host-only session cookie. Desktop
keeps its separate vault passphrase and bearer session. The pinned proxy images
are [NGINX Unprivileged 1.30.7][nginx] and [OAuth2 Proxy 7.15.6][oauth2-proxy].

The controller-to-Service connection is HTTP inside the cluster. NetworkPolicy
restricts it to the configured controller namespace and optional pod label
selector. Use the `controller-pods` profile with a pod-networked controller.
For the OVN-Kubernetes OpenShift router profile, select
`routeNetworkPolicy: openshift-ingress-policy-group` and leave
`controllerNamespace` and `controllerPodLabels` empty. That Route policy
matches the OpenShift operator-managed ingress label and admits only the
component's edge port. Validate that the cluster implements the documented
router policy. [OpenShift network policy](https://docs.redhat.com/en/documentation/openshift_container_platform/4.19/html/network_security/network-policy)

Verify NetworkPolicy enforcement and these controller settings before granting
access:

- The controller preserves the original Host and overwrites
  `X-Forwarded-Proto` with the actual client protocol. A client-provided value
  must never be passed through. The Route asks the OpenShift router to replace
  forwarded headers and redirect plaintext traffic to HTTPS.
- For Ingress, the TLS Secret matches the public host. Configure HTTP to
  redirect to HTTPS at the controller. Use ingress annotations appropriate to
  the existing controller, if necessary. The NGINX boundary rejects any
  forwarded request without exactly `X-Forwarded-Proto: https`.
- The controller permits the app request size you intend to use. The app and
  proxy accept up to 64 MiB for bundle uploads and 16 MiB for receipts. Some
  Ingress controllers enforce a smaller default.

To install with a configured values file:

```sh
helm upgrade --install trollm deploy/helm/trollm \
  --kube-context "$CONTEXT" --namespace "$NAMESPACE" \
  -f your-values.yaml --wait --timeout 3m
```

For GitOps, point the delivery tool at this chart, use one of the same values
profiles, and provision the namespace and referenced credentials before
synchronizing. Use a cluster that advertises the selected exposure API. For
offline Route rendering, pass `--api-versions route.openshift.io/v1` to
`helm template`. No chart resources grant privileges or install operators,
inference workloads, storage drivers or cluster controllers.

[nginx]: https://github.com/nginx/docker-nginx-unprivileged
[oauth2-proxy]: https://github.com/oauth2-proxy/oauth2-proxy/releases/tag/v7.15.6

## Connect a hosted model

Hosted model profiles and custom MCP trust require `desktop.v2Image.digest`.
Use the Desktop digest from the [release pair](#pin-release-images). Set
`desktop.v2Image.repository` if you use a different registry repository.

For MCP servers using an internal CA, set `desktop.mcpTrust.caConfigMap` and
`desktop.mcpTrust.caKey` to the existing PEM bundle. The desktop runtime loads
these operator-supplied roots for MCP HTTPS. Account credentials stay bound to
the configured connection and server URL.

Set `desktop.hostedModels.configMap` to an existing ConfigMap with a profile at
`profile.json` (or set `profileKey`). The chart mounts that file at
`/etc/trollm-inference/profile.json`. The optional `tokenSecret` and
`caConfigMap` project existing keys to `/etc/trollm-inference/token` and
`/etc/trollm-inference/ca.pem`. Set `tokenKey` or `caKey` if your source names
differ. These files are mounted only in the desktop container.

The profile pins an existing OpenAI-compatible HTTPS endpoint and model revision
for a slot of a specific installed flow bundle. For example, its shape is:

```json
{
  "version": 1,
  "flows": {
    "<installed bundle manifest SHA-256>": {
      "reasoner": {
        "endpoint": "https://model.example.org/v1/chat/completions",
        "model": "approved-model",
        "revision": "deployment-revision",
        "tokenFile": "/etc/trollm-inference/token",
        "caFile": "/etc/trollm-inference/ca.pem"
      }
    }
  }
}
```

Use the desktop's installed bundle identity and the configured server's stable
model and revision. Omit optional token/CA fields if the endpoint does not
require them. The cluster can reach the configured service directly over
HTTPS. The endpoint, model revision, egress policy and Secret are the
installation owner's configuration.

## Receive evidence over HTTPS

Enable `receiver.enabled`, set `receiver.image.digest` to a desktop image
containing `--evidence-receiver`, and set `receiver.tokenSecret` to the name of
an existing Secret with a key named `token` (or set `receiver.tokenKey`).
A client uses that bearer token to send JSON to
`PUT /v1/evidence/<lowercase SHA-256 of exact body>`. Use a separate
`receiver.access.host` and configure `receiver.access` for Ingress or Route as
above. The receiver has its own retained PVC, mounted at `/persistent`. The
receiver and delivery worker share its owner-only `private/` directory. Its private directory and
the token volume are available only to the receiver workload. The API provides
no archive listing or download endpoint. Local development can use the default
tunnel and forward port `8082:8080` of deployment `trollm-receiver`.

For a direct Android upload, choose an HTTPS origin whose hostname resolves on the phone’s network. Android must trust the certificate chain for that name. Check DNS and TLS from the device network when the same Route works on a workstation. A locally saved diagnostic archive can also be verified and delivered from an authorized workstation. [Evidence delivery](../../../integrations/evidence/delivery/README.md)

## Persistent data and UID

Desktop and receiver each use one replica with a Recreate deployment strategy
and a dedicated ReadWriteOnce claim. Choose a storage class with
`desktop.persistence.storageClass` or use the cluster default. To supply a claim
managed outside Helm, set `desktop.persistence.existingClaim` to its name in
the same namespace. Dedicate the claim to this desktop instance.

The mounted directory must allow the pod identity to create a child directory.
Desktop initializes its private `data` child and the receiver initializes
its private receipt directory on their respective claims. On OpenShift, the
restricted SCC assigns the pod UID and filesystem group by default. The
`kubernetes` security profile sets an explicit non-root UID and GID
(default 10001) and uses that GID as the claim's filesystem group. Set
`desktop.persistence.fsGroup` or `receiver.persistence.fsGroup` when the
storage driver needs an alternate group allowed by the cluster. All
containers run with a read-only root filesystem.

Desktop sets `fsGroupChangePolicy: OnRootMismatch` to avoid recursive permission
changes on remount when kubelet manages volume permissions and the mount root
already matches. For that kind of writable volume, preserve the assigned
filesystem group as the mount root's group owner, along with owner and group
read, write and execute permissions and the setgid bit, for example mode `2770`.
Apply this preparation to the mount root only, before attaching an existing
claim. The private `data` directory and its files must retain their owner-only
permissions. A root mismatch can trigger recursive changes that widen those
permissions and prevent desktop from reopening its vault.

Volume drivers can handle ownership differently. This policy has no effect
when the CSI driver takes over `fsGroup` handling with `VOLUME_MOUNT_GROUP`.
Use storage that keeps the desktop's private modes across remounts and check a
restart before relying on a retained claim.
[Kubernetes volume permission policy](https://kubernetes.io/docs/tasks/configure-pod-container/security-context/#configure-volume-permission-and-ownership-change-policy-for-pods)

Keep the claim and namespace for upgrades so the same private data and assigned
UID continue to work. Helm retains chart-created claims after uninstall or when the owning component
is disabled. Argo CD honors the chart's no-prune and no-delete annotations on
these claims. The desktop claim holds the vault, run history and downloaded
models. The receiver claim holds evidence receipts. Choose the volume driver's
reclaim policy separately. Preserve a release's namespace and UID as long as
you need its private files.

To return to a previous deployment, use `helm history` to identify its
revision and confirm that its image can read the current volume contents.
Use the original namespace for both commands.

```sh
helm history "$RELEASE" --namespace "$NAMESPACE"
helm rollback "$RELEASE" "$REVISION" --namespace "$NAMESPACE" --wait
```

The previous settings and image take effect against the existing claim. A
Recreate rollout can briefly interrupt receiver requests. Once `/healthz`
is ready, the client can retry an approved upload with the same bytes and
digest. Check that any previously completed delivery still has one result
at its destination.

## Checks

Run the offline checks from the repository root with Helm and the repository's
Python dependencies.

```sh
helm lint deploy/helm/trollm
python3 -m unittest discover -s deploy/helm/trollm/tests
```

For an integration check on a disposable installation, run the existing desktop
smoke through its forward and upload the sample bundle through the viewer
forward. The desktop smoke exercises a local calculator run without downloading
model weights.

```sh
TROLLM_DESKTOP_TEST_PASSPHRASE="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" \
  python3 apps/desktop/deploy/smoke.py --url http://127.0.0.1:8080 --expect-backend llama
```

For an HTTPS deployment, verify anonymous requests to `/api/flows` and
`/api/packages` receive 401. Exercise OIDC with the configured operator and a
different identity. With an authorized login, check the desktop vault and a
calculator run, and upload a sample bundle to the viewer. A foreign Origin and
a copied session cookie from the other hostname should be denied. Check that
a pod outside the configured controller selector cannot connect directly to
the proxy Service.

With the receiver enabled, set `receiver.delivery.targets` to the
integrations the workspace operator authorizes. For example, `[mlflow]`
accepts explicit MLflow actions and starts a worker sidecar. Set
`receiver.delivery.image.digest` to a pinned worker image and
`receiver.delivery.settingsSecret` to the separate Secret for its downstream
environment values. The sidecar shares the dedicated receiver claim to read
archives and retain delivery state. Its integration credentials and the
phone's receiver token use separate Secret mounts.

For either EvalHub target, set `receiver.delivery.handoffsConfigMap` to a
ConfigMap. The `evalhub` target reads `handoffs.json` for fresh generation
against a configured model service. The `evalhub-recorded` target reads
`recorded-handoffs.json` for grading saved answers with a registered
provider in the selected tenant. Each target has its own allowlist and
delivery state. For example, `[mlflow, evalhub-recorded]` enables numerical
tracking and recorded evaluation. The provider uses its scoped platform
reporting channel. Its data volume is read-only and it requires no model
Secret. Set optional `receiver.delivery.caConfigMap` to a ConfigMap containing
`ca.pem` for private HTTPS trust. Manage staged data, operator registration
and downstream credentials under the site's own authorization.
[Delivery worker and configuration](../../../integrations/evidence/delivery/README.md)
