"""Render portable chart profiles without a Kubernetes connection."""

from itertools import product
from pathlib import Path
import re
import subprocess
import unittest

import yaml


CHART = Path(__file__).resolve().parents[1]


def template(*values, check=True, route_api=False, values_file=None):
    settings = [argument for value in values for argument in ("--set", value)]
    extra = ["--api-versions", "route.openshift.io/v1"] if route_api else []
    if values_file:
        extra.extend(("-f", str(CHART / "examples" / values_file)))
    return subprocess.run(
        ["helm", "template", "trollm", str(CHART), "--namespace", "chart-check", *extra, *settings],
        capture_output=True,
        check=check,
        text=True,
    )


def render(*values):
    return {
        resource["metadata"]["name"]: resource
        for resource in yaml.safe_load_all(template(*values).stdout)
        if resource
    }


def resources_by_kind(*values, **template_options):
    return {
        (item["kind"], item["metadata"]["name"]): item
        for item in yaml.safe_load_all(template(*values, **template_options).stdout)
        if item
    }


def exposure(app, mode, browser=True):
    settings = [f"{app}.access.mode={mode}"]
    if mode == "tunnel":
        return settings
    settings.extend((
        f"{app}.access.host={app}.example.invalid",
        f"{app}.access.controllerNamespace=edge-system",
        f"{app}.access.controllerPodLabels.app=controller",
    ))
    if mode == "ingress":
        settings.extend((f"{app}.access.ingressClassName=edge", f"{app}.access.tlsSecret={app}-tls"))
    if browser:
        settings.extend((
            f"{app}.access.oidc.issuer=https://id.example.invalid/oidc",
            f"{app}.access.oidc.operatorEmail=operator@example.invalid",
            f"{app}.access.oidc.existingSecret={app}-oidc",
        ))
    return settings


class ChartTest(unittest.TestCase):
    def test_components_render_independently(self):
        self.assertEqual(set(render()), {"trollm-desktop", "trollm-desktop-data", "trollm-viewer"})
        self.assertEqual(set(render("desktop.enabled=false")), {"trollm-viewer"})
        self.assertEqual(set(render("viewer.enabled=false")), {"trollm-desktop", "trollm-desktop-data"})
        self.assertEqual(render("desktop.enabled=false", "viewer.enabled=false"), {})

    def test_defaults_are_restricted_and_loopback_only(self):
        default = render()
        for name, component, image, bind, binary in (
            ("trollm-desktop", "desktop", "ghcr.io/e2llm/trollm-desktop",
             "TROLLM_DESKTOP_BIND", "/app/trollm-desktop"),
            ("trollm-viewer", "flow-review", "ghcr.io/e2llm/trollm-flow-review",
             "FLOW_REVIEW_BIND", "/app/trollm-flow-review"),
        ):
            with self.subTest(component=component):
                deployment = default[name]
                self.assertEqual(deployment["kind"], "Deployment")
                workload = deployment["spec"]
                self.assertEqual(workload["replicas"], 1)
                self.assertEqual(workload["selector"]["matchLabels"], workload["template"]["metadata"]["labels"])
                pod = workload["template"]["spec"]
                self.assertIs(pod["automountServiceAccountToken"], False)
                self.assertEqual(pod["nodeSelector"], {
                    "kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64",
                })
                security = {
                    "runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"},
                }
                if component == "desktop":
                    security["fsGroupChangePolicy"] = "OnRootMismatch"
                self.assertEqual(pod["securityContext"], security)
                self.assertFalse(set(pod) & {"hostNetwork", "hostPID", "hostIPC", "initContainers"})
                self.assertEqual(len(pod["containers"]), 1)
                container = pod["containers"][0]
                self.assertRegex(container["image"], rf"^{re.escape(image)}@sha256:[0-9a-f]{{64}}$")
                self.assertEqual(container["securityContext"], {
                    "allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                })
                self.assertEqual({env["name"]: env["value"] for env in container["env"]}[bind], "127.0.0.1:8080")
                self.assertEqual(container["readinessProbe"]["exec"]["command"], [binary, "--healthcheck"])
                self.assertFalse(any("hostPath" in item for item in pod["volumes"]))
        viewer_volumes = default["trollm-viewer"]["spec"]["template"]["spec"]["volumes"]
        self.assertEqual(viewer_volumes, [{"name": "scratch", "emptyDir": {"sizeLimit": "64Mi"}}])

    def test_desktop_uses_one_retained_claim_and_private_child(self):
        resources = render("desktop.localPort=18080")
        desktop = resources["trollm-desktop"]["spec"]
        self.assertEqual(desktop["strategy"], {"type": "Recreate"})
        claim = resources["trollm-desktop-data"]
        self.assertEqual(claim["kind"], "PersistentVolumeClaim")
        self.assertEqual(claim["metadata"]["annotations"]["helm.sh/resource-policy"], "keep")
        self.assertEqual(claim["spec"]["accessModes"], ["ReadWriteOnce"])
        pod = desktop["template"]["spec"]
        self.assertIn({"name": "data", "persistentVolumeClaim": {"claimName": "trollm-desktop-data"}}, pod["volumes"])
        container = pod["containers"][0]
        self.assertIn({"name": "data", "mountPath": "/persistent"}, container["volumeMounts"])
        env = {variable["name"]: variable["value"] for variable in container["env"]}
        self.assertEqual(env["TROLLM_DESKTOP_DATA"], "/persistent/data")
        self.assertEqual(env["TROLLM_DESKTOP_ORIGIN"], "http://127.0.0.1:18080")

    def test_existing_claim_and_explicit_group_are_optional(self):
        resources = render("viewer.enabled=false", "desktop.persistence.existingClaim=owned-claim",
                           "desktop.persistence.fsGroup=12345")
        self.assertEqual(set(resources), {"trollm-desktop"})
        pod = resources["trollm-desktop"]["spec"]["template"]["spec"]
        self.assertIn({"name": "data", "persistentVolumeClaim": {"claimName": "owned-claim"}}, pod["volumes"])
        self.assertEqual(pod["securityContext"]["fsGroup"], 12345)
        self.assertEqual(pod["securityContext"]["fsGroupChangePolicy"], "OnRootMismatch")

    def test_invalid_values_fail_before_admission(self):
        for value in ("desktop.localPort=80", "viewer.image.digest=latest",
                      "desktop.persistence.fsGroup=0", "desktop.hostNetwork=true",
                      r"viewer.resources.limits.nvidia\.com/gpu=1"):
            with self.subTest(value=value):
                self.assertNotEqual(template(value, check=False).returncode, 0)


    def test_independent_exposure_modes(self):
        for desktop_mode, viewer_mode in product(("tunnel", "ingress", "route"), repeat=2):
            with self.subTest(desktop=desktop_mode, viewer=viewer_mode):
                settings = exposure("desktop", desktop_mode) + exposure("viewer", viewer_mode)
                resources = resources_by_kind(*settings, route_api="route" in (desktop_mode, viewer_mode))
                for app, mode, port in (("desktop", desktop_mode, 8440), ("viewer", viewer_mode, 8441)):
                    name = f"trollm-{app}"
                    edge_name = f"{name}-edge"
                    pod = resources["Deployment", name]["spec"]["template"]["spec"]
                    if mode == "tunnel":
                        self.assertEqual([container["name"] for container in pod["containers"]], [app])
                        self.assertFalse(any(resource_name == edge_name for _, resource_name in resources))
                        continue
                    self.assertEqual([container["name"] for container in pod["containers"]], [app, "edge", "oidc"])
                    upstream, edge, proxy = pod["containers"]
                    self.assertIn("127.0.0.1:8080", [variable["value"] for variable in upstream["env"]])
                    self.assertEqual(edge["ports"], [{"name": "edge", "containerPort": port}])
                    self.assertNotIn("ports", proxy)
                    self.assertIn("--http-address=127.0.0.1:4180", proxy["args"])
                    self.assertIn("--pass-authorization-header=false", proxy["args"])
                    self.assertIn(f"--cookie-name=__Host-trollm-{app}", proxy["args"])
                    self.assertIn("--insecure-oidc-skip-nonce=false", proxy["args"])
                    refs = {variable["valueFrom"]["secretKeyRef"]["key"]: variable["valueFrom"]["secretKeyRef"]["name"]
                            for variable in proxy["env"]}
                    self.assertEqual(refs, dict.fromkeys(("client-id", "client-secret", "cookie-secret"), f"{app}-oidc"))

                    config = resources["ConfigMap", edge_name]["data"]
                    self.assertEqual(config["operator"], "operator@example.invalid\n")
                    self.assertIn(f'!= "{app}.example.invalid"', config["nginx.conf"])
                    self.assertIn(f'https://{app}[.]example[.]invalid$', config["nginx.conf"])
                    self.assertIn('$http_x_forwarded_proto != "https"', config["nginx.conf"])
                    service = resources["Service", edge_name]["spec"]
                    self.assertEqual(service["type"], "ClusterIP")
                    self.assertEqual(service["ports"], [{
                        "name": "edge", "port": port, "targetPort": "edge", "protocol": "TCP",
                    }])
                    policy = resources["NetworkPolicy", edge_name]["spec"]
                    self.assertEqual(policy["policyTypes"], ["Ingress"])
                    self.assertEqual(policy["ingress"], [{
                        "from": [{
                            "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "edge-system"}},
                            "podSelector": {"matchLabels": {"app": "controller"}},
                        }],
                        "ports": [{"port": port, "protocol": "TCP"}],
                    }])
                    if mode == "ingress":
                        self.assertNotIn(("Route", edge_name), resources)
                        spec = resources["Ingress", edge_name]["spec"]
                        self.assertEqual(spec["tls"], [{"hosts": [f"{app}.example.invalid"], "secretName": f"{app}-tls"}])
                        self.assertEqual(spec["rules"][0]["http"]["paths"][0]["backend"]["service"],
                                         {"name": edge_name, "port": {"name": "edge"}})
                    else:
                        self.assertNotIn(("Ingress", edge_name), resources)
                        route = resources["Route", edge_name]
                        self.assertEqual(route["spec"]["tls"], {
                            "termination": "edge", "insecureEdgeTerminationPolicy": "Redirect",
                        })
                        self.assertEqual(route["metadata"]["annotations"]["haproxy.router.openshift.io/set-forwarded-headers"],
                                         "replace")
                        self.assertEqual(route["spec"]["to"]["name"], edge_name)

    def test_portable_identity_and_hosted_secret_refs(self):
        resources = render("security.platform=kubernetes", "security.runAsUser=12001", "security.runAsGroup=12002",
                           "desktop.v2Image.digest=sha256:" + "a" * 64,
                           "desktop.hostedModels.configMap=bindings", "desktop.hostedModels.profileKey=hosted.json",
                           "desktop.hostedModels.tokenSecret=inference-secret", "desktop.hostedModels.tokenKey=api-key",
                           "desktop.hostedModels.caConfigMap=cluster-ca")
        desktop = resources["trollm-desktop"]["spec"]["template"]["spec"]
        self.assertEqual(desktop["securityContext"], {
            "runAsNonRoot": True, "runAsUser": 12001, "runAsGroup": 12002,
            "seccompProfile": {"type": "RuntimeDefault"}, "fsGroupChangePolicy": "OnRootMismatch", "fsGroup": 12002,
        })
        profile = next(volume["projected"]["sources"] for volume in desktop["volumes"] if volume["name"] == "hosted-models")
        self.assertEqual(profile, [
            {"configMap": {"name": "bindings", "items": [{"key": "hosted.json", "path": "profile.json"}]}},
            {"secret": {"name": "inference-secret", "items": [{"key": "api-key", "path": "token"}]}},
            {"configMap": {"name": "cluster-ca", "items": [{"key": "ca.pem", "path": "ca.pem"}]}},
        ])
        env = {variable["name"]: variable["value"] for variable in desktop["containers"][0]["env"]}
        self.assertEqual(env["TROLLM_DESKTOP_HOSTED_MODELS_FILE"], "/etc/trollm-inference/profile.json")
        viewer = resources["trollm-viewer"]["spec"]["template"]["spec"]
        self.assertEqual(viewer["securityContext"]["runAsUser"], 12001)
        self.assertFalse(any(volume["name"] == "hosted-models" for volume in viewer["volumes"]))

    def test_machine_receiver_uses_own_token_and_claim(self):
        for mode in ("tunnel", "ingress", "route"):
            with self.subTest(mode=mode):
                settings = ["receiver.enabled=true", "receiver.tokenSecret=phone-receipts",
                            "receiver.image.digest=sha256:" + "0" * 64] + exposure("receiver", mode, browser=False)
                resources = resources_by_kind(*settings, route_api=mode == "route")
                claim = resources["PersistentVolumeClaim", "trollm-receiver-data"]
                self.assertEqual(claim["metadata"]["annotations"]["helm.sh/resource-policy"], "keep")
                self.assertIn("Prune=false", claim["metadata"]["annotations"]["argocd.argoproj.io/sync-options"])
                pod = resources["Deployment", "trollm-receiver"]["spec"]["template"]["spec"]
                self.assertEqual([container["name"] for container in pod["containers"]],
                                 ["receiver"] if mode == "tunnel" else ["receiver", "edge"])
                env = {variable["name"]: variable["value"] for variable in pod["containers"][0]["env"]}
                self.assertEqual(env, {
                    "TROLLM_EVIDENCE_BIND": "127.0.0.1:8080", "TROLLM_EVIDENCE_ROOT": "/persistent/private",
                    "TROLLM_EVIDENCE_TOKEN_FILE": "/etc/trollm-evidence/token",
                })
                self.assertIn({"name": "receiver-token", "secret": {
                    "secretName": "phone-receipts", "items": [{"key": "token", "path": "token"}],
                }}, pod["volumes"])
                self.assertFalse(any(kind == "Secret" for kind, _ in resources))
                if mode != "tunnel":
                    self.assertIn("proxy_pass http://127.0.0.1:8080;", resources["ConfigMap", "trollm-receiver-edge"]["data"]["nginx.conf"])

    def test_openshift_router_uses_the_operator_policy_group(self):
        args = [value for value in exposure("desktop", "route") if "controllerNamespace" not in value and
                "controllerPodLabels" not in value]
        args.append("desktop.access.routeNetworkPolicy=openshift-ingress-policy-group")
        resources = resources_by_kind(*args, route_api=True)
        policy = resources["NetworkPolicy", "trollm-desktop-edge"]["spec"]
        self.assertEqual(policy["ingress"][0]["from"], [{
            "namespaceSelector": {"matchLabels": {"policy-group.network.openshift.io/ingress": ""}},
        }])
        mixed = [*args, "desktop.access.controllerNamespace=custom"]
        self.assertIn("replaces controller namespace", template(*mixed, route_api=True, check=False).stderr)

    def test_optional_v2_configuration_requires_a_candidate_image(self):
        for mode in ("desktop.hostedModels.configMap=profile", "desktop.mcpTrust.caConfigMap=roots"):
            self.assertIn("approved v2Image digest", template(mode, check=False).stderr)
            good = render(mode, "desktop.v2Image.digest=sha256:" + "b" * 64)
            container = good["trollm-desktop"]["spec"]["template"]["spec"]["containers"][0]
            self.assertTrue(container["image"].endswith("@sha256:" + "b" * 64))

    def test_delivery_sidecar_shares_only_its_receiver_store(self):
        settings = [
            "receiver.enabled=true", "receiver.tokenSecret=phone-receipts",
            "receiver.image.digest=sha256:" + "0" * 64,
            "receiver.delivery.image.digest=sha256:" + "1" * 64,
            "receiver.delivery.targets={mlflow,evalhub}",
            "receiver.delivery.settingsSecret=delivery-service-tokens",
            "receiver.delivery.handoffsConfigMap=reviewed-handoffs",
            "receiver.delivery.caConfigMap=private-ca",
        ]
        resources = resources_by_kind(*settings)
        pod = resources["Deployment", "trollm-receiver"]["spec"]["template"]["spec"]
        self.assertFalse(pod["automountServiceAccountToken"])
        receiver, delivery = pod["containers"]
        self.assertIn({"name": "TROLLM_EVIDENCE_DESTINATIONS", "value": "mlflow,evalhub"}, receiver["env"])
        self.assertEqual(delivery["name"], "delivery")
        self.assertEqual(delivery["envFrom"], [{"secretRef": {"name": "delivery-service-tokens"}}])
        mounts = {item["name"]: item for item in delivery["volumeMounts"]}
        self.assertNotIn("receiver-token", mounts)
        self.assertEqual(mounts["evidence"]["mountPath"], "/persistent")
        self.assertEqual(next(item for item in receiver["volumeMounts"] if item["name"] == "evidence")["mountPath"], "/persistent")
        self.assertEqual(delivery["args"], ["--root", "/persistent/private"])
        self.assertTrue(mounts["delivery-handoffs"]["readOnly"])
        self.assertFalse(any(kind == "Secret" for kind, _ in resources))
        self.assertIn("requires an operator-reviewed handoffsConfigMap",
                      template(*(args for args in settings if "handoffsConfigMap" not in args), check=False).stderr)

    def test_recorded_evaluator_is_an_explicit_target_with_its_own_handoff_file(self):
        base = [
            "receiver.enabled=true", "receiver.tokenSecret=receiver-token",
            "receiver.image.digest=sha256:" + "0"*64, "receiver.delivery.image.digest=sha256:" + "1"*64,
            "receiver.delivery.settingsSecret=delivery-settings",
        ]
        for targets in ("{mlflow,evalhub-recorded}", "{mlflow,evalhub,evalhub-recorded}"):
            with self.subTest(targets=targets):
                args = [*base, "receiver.delivery.targets=" + targets]
                self.assertIn("requires an operator-reviewed handoffsConfigMap", template(*args, check=False).stderr)
                resources = resources_by_kind(*args, "receiver.delivery.handoffsConfigMap=approved-handoffs")
                spec = resources["Deployment", "trollm-receiver"]["spec"]["template"]["spec"]
                receiver, delivery = spec["containers"]
                enabled = targets.strip("{}").split(",")
                self.assertEqual(next(v["value"] for v in receiver["env"] if v["name"]=="TROLLM_EVIDENCE_DESTINATIONS"),
                                 ",".join(enabled))
                env = {v["name"]:v["value"] for v in delivery["env"]}
                self.assertEqual(env["TROLLM_EVALHUB_RECORDED_HANDOFFS"], "/etc/trollm-handoffs/recorded-handoffs.json")
                self.assertEqual("TROLLM_EVALHUB_HANDOFFS" in env, "evalhub" in enabled)
                self.assertFalse(spec["automountServiceAccountToken"])

    def test_invalid_hosted_combinations_fail_render(self):
        desktop_route = exposure("desktop", "route")
        viewer_route = exposure("viewer", "route")
        cases = (
            (desktop_route[:-1], True, "requires issuer, operatorEmail and existingSecret"),
            (desktop_route + ["desktop.access.controllerNamespace="], True, "requires host and controllerNamespace"),
            (desktop_route, False, "requires route.openshift.io/v1"),
            (exposure("desktop", "ingress") + ["desktop.access.tlsSecret="], False, "requires ingressClassName and tlsSecret"),
            (desktop_route + viewer_route + ["viewer.access.host=desktop.example.invalid"], True, "dedicated DNS host"),
            (desktop_route + viewer_route + ["viewer.access.oidc.existingSecret=desktop-oidc"], True, "dedicated existingSecret"),
            (["desktop.hostedModels.tokenSecret=inference"], False, "needs configMap"),
            (["receiver.enabled=true"], False, "requires image.digest and tokenSecret"),
            (["receiver.enabled=true", "receiver.image.digest=sha256:" + "0" * 64,
              "receiver.tokenSecret=receipts", "receiver.persistence.existingClaim=trollm-desktop-data"], False, "dedicated"),
        )
        for settings, route_api, message in cases:
            with self.subTest(expected=message):
                result = template(*settings, route_api=route_api, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_example_values_render(self):
        for values_file, route_api, kind in (("ingress.yaml", False, "Ingress"), ("openshift.yaml", True, "Route")):
            with self.subTest(values_file=values_file):
                resources = resources_by_kind(values_file=values_file, route_api=route_api)
                self.assertIn((kind, "trollm-desktop-edge"), resources)
                self.assertIn((kind, "trollm-viewer-edge"), resources)


if __name__ == "__main__":
    unittest.main()
