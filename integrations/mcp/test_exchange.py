from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from jsonschema import Draft202012Validator
import yaml

import exchange


def catalog(alias="isolated-read", *, name="read_page", visible=1, extra=False, destructive=False):
    props = {"browser": {"type": "string"}, "tabId": {"type": "integer"}}
    if extra:
        props["format"] = {"type": "string"}
    descriptor = {
        "name": name, "inputSchema": {
            "type": "object", "properties": props, "required": sorted(props), "additionalProperties": False,
        },
        "outputSchema": {"type": "object"},
        "annotations": {"readOnlyHint": not destructive, "destructiveHint": destructive},
    }
    raw = json.dumps(descriptor, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {
        "format": exchange.DISCOVERY, "serverAlias": alias, "protocolVersion": "2025-06-18",
        "visibleTools": visible, "endpointSha256": exchange.sha(b"https://read.example.invalid/mcp"), "descriptorJson": raw, "descriptorSha256": exchange.sha(raw.encode()),
    }


def catalog_receipt(*siblings):
    receipt = catalog(visible=len(siblings) + 1)
    descriptor = json.loads(receipt["descriptorJson"])
    selected = {
        "name": descriptor["name"], "descriptorSha256": receipt["descriptorSha256"],
        "annotations": descriptor.get("annotations", {}),
    }
    rows = [selected, *[
        {"name": name, "descriptorSha256": exchange.sha(version.encode()), "annotations": hints}
        for name, version, hints in siblings
    ]]
    return {**receipt, "format": exchange.CATALOG_DISCOVERY, "catalog": sorted(rows, key=lambda tool: tool["name"])}


class ContractTest(unittest.TestCase):
    def test_offline_cli_reports_build_and_rejects_unknown_flags_without_echoing_data(self):
        def cli(*args):
            return subprocess.run([sys.executable, exchange.__file__, *args], check=False,
                                  capture_output=True, text=True, timeout=10)
        version = cli("--version")
        self.assertEqual(version.returncode, 0)
        self.assertRegex(version.stdout, r"exchange[.]py [0-9]+[.][0-9]+[.][0-9]+")
        self.assertIn("compare", cli("--help").stdout)
        invalid = cli("compare", "--bef", "private-value", "--after", "private-value")
        self.assertEqual(invalid.returncode, 2)
        self.assertNotIn("private-value", invalid.stderr)
        self.assertEqual(invalid.stdout, "")

    def test_failed_publication_leaves_no_partial_output_and_never_replaces_existing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "review.json"
            with mock.patch.object(exchange.os, "fsync", side_effect=OSError("test")):
                with self.assertRaises(OSError):
                    exchange.write(output, b"partial")
            self.assertEqual(list(Path(directory).iterdir()), [])
            exchange.write(output, b"one")
            exchange.write(output, b"one")
            with self.assertRaises(exchange.ExchangeError):
                exchange.write(output, b"two")
            self.assertEqual(output.read_bytes(), b"one")

    def test_versioned_receipt_schemas_match_selected_and_complete_reviews(self):
        selected = catalog(visible=2)
        detailed = catalog_receipt(("sibling", "1", {"readOnlyHint": True}))
        for version, expected, other in ((1, selected, detailed), (2, detailed, selected)):
            path = exchange.ROOT / "schemas" / f"mcp-discovery.v{version}.schema.json"
            schema = json.loads(path.read_bytes())
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema)
            validator.validate(expected)
            self.assertFalse(validator.is_valid(other))

    def test_protocol_dates_are_independent_of_receipt_format_and_match_plan_pins(self):
        plan = json.loads((exchange.ROOT / "schemas/execution-plan.v1.schema.json").read_bytes())
        policies = plan["properties"]["mcp"]["properties"]["policies"]
        self.assertEqual(policies["additionalProperties"]["properties"]["descriptorProtocolVersion"]["enum"],
                         list(exchange.PROTOCOLS))
        for version, receipt in [(1, catalog()), (2, catalog_receipt())]:
            path = exchange.ROOT / "schemas" / f"mcp-discovery.v{version}.schema.json"
            validator = Draft202012Validator(json.loads(path.read_bytes()))
            for revision in exchange.PROTOCOLS:
                receipt["protocolVersion"] = revision
                validator.validate(receipt)
                self.assertEqual(exchange.discovery(exchange.encoded(receipt))[0], receipt)
            receipt["protocolVersion"] = "2099-01-01"
            self.assertFalse(validator.is_valid(receipt))
            with self.assertRaises(exchange.ExchangeError):
                exchange.discovery(exchange.encoded(receipt))
        first = dict(catalog(), protocolVersion="2025-11-25")
        second = dict(catalog(), protocolVersion="2026-07-28")
        change = exchange.compare(*(exchange.discovery(exchange.encoded(r)) for r in (first, second)))
        self.assertTrue(change["protocolChanged"])
        self.assertFalse(change["descriptorChanged"])

    def test_fingerprints_and_reports_contract_drift(self):
        first = catalog()
        second = catalog(extra=True, destructive=True, visible=3)
        delta = exchange.compare(*[exchange.discovery(exchange.encoded(value)) for value in (first, second)])
        self.assertTrue(delta["descriptorChanged"])
        self.assertTrue(delta["inputSchemaChanged"])
        self.assertTrue(delta["hintsChanged"])
        self.assertTrue(delta["serverScopeChanged"])
        self.assertEqual(delta["requiredAdded"], ["format"])
        self.assertFalse(delta["outputSchemaChanged"])
        first["descriptorJson"] += " "
        with self.assertRaisesRegex(exchange.ExchangeError, "fingerprint"):
            exchange.discovery(exchange.encoded(first))

    def test_complete_catalog_detects_same_count_sibling_drift(self):
        first = catalog_receipt(("unchanged", "1", {}), ("changed", "1", {}), ("removed", "1", {}))
        second = catalog_receipt(
            ("unchanged", "1", {}), ("changed", "2", {"destructiveHint": False}), ("added", "1", {}),
        )
        first, second = [exchange.discovery(exchange.encoded(receipt)) for receipt in (first, second)]
        delta = exchange.compare(first, second)
        self.assertFalse(delta["descriptorChanged"])
        self.assertTrue(delta["serverScopeChanged"])
        self.assertEqual(delta["catalogComparison"], {
            "available": True, "added": ["added"], "removed": ["removed"], "changed": ["changed"],
        })
        self.assertEqual(exchange.compare(first, first)["catalogComparison"], {
            "available": True, "added": [], "removed": [], "changed": [],
        })
        self.assertFalse(exchange.compare(first, first)["serverScopeChanged"])

    def test_legacy_catalog_reports_count_without_claiming_complete_comparison(self):
        legacy = exchange.discovery(exchange.encoded(catalog(visible=2)))
        full = exchange.discovery(exchange.encoded(catalog_receipt(("other", "1", {}))))
        self.assertNotIn("catalogComparison", exchange.compare(legacy, legacy))
        for before, after in ((legacy, full), (full, legacy)):
            comparison = exchange.compare(before, after)
            self.assertFalse(comparison["serverScopeChanged"])
            self.assertEqual(comparison["catalogComparison"], {"available": False})

    def test_complete_catalog_rejects_unreviewable_rows_and_disagreeing_selected_tool(self):
        original = catalog_receipt(("alt", "1", {}))
        self.assertEqual(exchange.discovery(exchange.encoded(original))[0], original)
        invalid = {
            "unsorted names": lambda receipt: receipt["catalog"].reverse(),
            "duplicate names": lambda receipt: receipt["catalog"][0].update(name="read_page"),
            "control character": lambda receipt: receipt["catalog"][0].update(name="alt\n"),
            "overlong UTF-8 name": lambda receipt: receipt["catalog"][0].update(name="é" * 65),
            "invalid digest": lambda receipt: receipt["catalog"][0].update(descriptorSha256="x" * 64),
            "non-boolean hint": lambda receipt: receipt["catalog"][0].update(annotations={"readOnlyHint": "true"}),
            "unknown hint": lambda receipt: receipt["catalog"][0].update(annotations={"customHint": True}),
            "unexpected field": lambda receipt: receipt["catalog"][0].update(description="unexpected"),
            "selected tool missing": lambda receipt: receipt["catalog"][1].update(name="unselected"),
            "selected hints differ": lambda receipt: receipt["catalog"][1].update(annotations={}),
            "selected digest differs": lambda receipt: receipt["catalog"][1].update(descriptorSha256="a" * 64),
            "count mismatch": lambda receipt: receipt.update(visibleTools=3),
        }
        for scenario, alter in invalid.items():
            with self.subTest(scenario=scenario), self.assertRaises(exchange.ExchangeError):
                changed = deepcopy(original)
                alter(changed)
                exchange.discovery(exchange.encoded(changed))
        too_many = catalog_receipt(*[(f"tool_{index:04d}", "1", {}) for index in range(1024)])
        with self.assertRaisesRegex(exchange.ExchangeError, "Invalid or incomplete discovery catalog"):
            exchange.discovery(exchange.encoded(too_many))
        unicode_name = "é" * 64
        unicode_receipt = catalog_receipt((unicode_name, "1", {}))
        self.assertEqual(exchange.discovery(exchange.encoded(unicode_receipt))[0]["catalog"][1]["name"], unicode_name)

    def test_large_receipt_budget_applies_only_to_discovery_inputs(self):
        receipt = catalog_receipt(("other", "1", {}))
        descriptor = json.loads(receipt["descriptorJson"])
        descriptor["inputSchema"]["description"] = '"' * (exchange.MAX_JSON // 2)
        raw = json.dumps(descriptor, separators=(",", ":"))
        receipt.update(descriptorJson=raw, descriptorSha256=exchange.sha(raw.encode()))
        next(tool for tool in receipt["catalog"] if tool["name"] == descriptor["name"])[
            "descriptorSha256"
        ] = receipt["descriptorSha256"]
        portable = {"format": exchange.MANIFEST, "tool": "isolated-read.read_page",
                    "fieldOwnership": {"authoredClass": "read"}, "discovery": receipt}
        data = exchange.encoded(portable)
        self.assertGreater(len(data), exchange.MAX_JSON)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "portable.json"
            path.write_bytes(data)
            args = exchange.parser().parse_args(["compare", "--before", str(path), "--after", str(path)])
            result = json.loads(exchange.dispatch(args))
            self.assertTrue(result["catalogComparison"]["available"])
            self.assertFalse(result["descriptorChanged"])
            with self.assertRaisesRegex(exchange.ExchangeError, "bounded regular file"):
                exchange.read_file(path)

    def test_selected_descriptor_limit_is_in_utf8_bytes(self):
        receipt = catalog()
        descriptor = json.loads(receipt["descriptorJson"])
        descriptor["inputSchema"]["description"] = "é" * (exchange.MAX_DESCRIPTOR // 2)
        raw = json.dumps(descriptor, separators=(",", ":"), ensure_ascii=False)
        self.assertLess(len(raw), exchange.MAX_DESCRIPTOR)
        self.assertGreater(len(raw.encode()), exchange.MAX_DESCRIPTOR)
        receipt.update(descriptorJson=raw, descriptorSha256=exchange.sha(raw.encode()))
        with self.assertRaisesRegex(exchange.ExchangeError, "Selected descriptor exceeds its UTF-8 byte bound"):
            exchange.discovery(exchange.encoded(receipt))

    def test_complete_catalog_does_not_authorize_broader_playground_scope(self):
        remote = exchange.discovery(exchange.encoded(catalog_receipt(("other", "1", {}))))
        with self.assertRaisesRegex(exchange.ExchangeError, "broader scope"):
            exchange.plan_playground(
                "workflow", "ReadOnly", "https://read.example.invalid/mcp", "Reviewed read", remote,
            )

    def test_playground_proposes_guarded_patch_and_retains_key_case(self):
        remote = exchange.discovery(exchange.encoded(catalog()))
        opts = ("workflow", "ReadTools", "https://read.example.invalid/mcp", "One reviewed server", remote)
        created = exchange.plan_playground(*opts)
        configmap = created["resource"]
        self.assertEqual(created["operation"], "create")
        self.assertEqual(configmap["metadata"]["name"], "gen-ai-aa-mcp-servers")
        ref = exchange.server_reference(configmap["data"]["ReadTools"])
        self.assertEqual(ref, {"description": opts[3], "url": opts[2]})
        configmap["metadata"]["resourceVersion"] = "214"
        configmap["data"]["readtools"] = '{"url":"https://unrelated.example.invalid/","description":"Other"}'
        self.assertEqual(exchange.plan_playground(*opts, configmap), {"operation": "noop"})
        del configmap["data"]["ReadTools"]
        patch = exchange.plan_playground(*opts, configmap)
        self.assertEqual(patch["operation"], "merge-patch")
        self.assertEqual(patch["patch"]["metadata"]["resourceVersion"], "214")
        self.assertEqual(set(patch["patch"]["data"]), {"ReadTools"})
        configmap["data"]["ReadTools"] = configmap["data"]["readtools"]
        with self.assertRaisesRegex(exchange.ExchangeError, "key differs"):
            exchange.plan_playground(*opts, configmap)
        self.assertEqual(exchange.plan_playground(*opts, configmap, replace=True), patch)
        del configmap["metadata"]["resourceVersion"]
        with self.assertRaisesRegex(exchange.ExchangeError, "resourceVersion"):
            exchange.plan_playground(*opts, configmap, replace=True)

    def test_server_registration_requires_discovery_of_the_exact_destination(self):
        remote = exchange.discovery(exchange.encoded(catalog()))
        with self.assertRaisesRegex(exchange.ExchangeError, "endpoint differs"):
            exchange.plan_playground("workflow","ReadOnly","https://different.example.invalid/mcp","Synthetic",remote,broader=True)

    def test_broader_scope_and_insecure_endpoints_fail_closed(self):
        remote = exchange.discovery(exchange.encoded(catalog(visible=2)))
        opts = ("workflow", "ReadTools", "https://read.example.invalid/mcp", "Two visible tools", remote)
        with self.assertRaisesRegex(exchange.ExchangeError, "broader scope"):
            exchange.plan_playground(*opts)
        self.assertEqual(exchange.plan_playground(*opts, broader=True)["operation"], "create")
        for url in ("http://a.example.invalid/mcp", "https://fake@a.example.invalid/mcp",
                    "https://a.example.invalid/mcp?credential=example", "https://a.example.invalid/mcp#fragment"):
            with self.subTest(url=url), self.assertRaises(exchange.ExchangeError):
                exchange.endpoint(url)

    def test_anonymous_playground_readback_is_explicit_and_refuses_an_issuer(self):
        endpoint = "https://read.example.invalid/mcp"
        remote = exchange.discovery(exchange.encoded(catalog()))
        resource = exchange.plan_playground("workflow", "ReadTools", endpoint, "One reviewed read", remote)["resource"]
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "playground.json"
            snapshot.write_bytes(exchange.encoded(resource))
            flags = ["playground-read", "--configmap", str(snapshot), "--key", "ReadTools", "--namespace", "workflow"]
            arguments = exchange.parser().parse_args([*flags, "--auth", "anonymous"])
            self.assertEqual(json.loads(exchange.dispatch(arguments)), {
                "format": exchange.PROFILE, "endpoint": endpoint, "auth": "anonymous",
            })
            arguments = exchange.parser().parse_args([
                *flags, "--auth", "anonymous", "--issuer", "https://issuer.example.invalid",
            ])
            with self.assertRaisesRegex(exchange.ExchangeError, "Only OAuth takes an issuer"):
                exchange.dispatch(arguments)
        with self.assertRaisesRegex(exchange.ExchangeError, "Select anonymous, bearer or oauth"):
            exchange.connection(endpoint, None)
        self.assertEqual(exchange.connection(endpoint, "oauth", "https://issuer.example.invalid")["issuerUrl"],
                         "https://issuer.example.invalid")

    def test_explicit_anonymous_binding_refuses_an_incompatible_existing_connection(self):
        endpoint = "https://read.example.invalid/mcp"
        profile = exchange.connection(endpoint, "anonymous")
        for update in (
            {"url": "https://other.example.invalid/mcp"},
            {"auth": "bearer"},
            {"issuerUrl": "https://issuer.example.invalid"},
        ):
            with self.subTest(update=update):
                existing = {"url": endpoint, "auth": "anonymous", **update}
                setup = {"connections": {"read": existing}}
                with self.assertRaisesRegex(exchange.ExchangeError, "conflicts with an existing entry"):
                    exchange.patch_setup(setup, "source.read_page", "read.read_page", "read", profile)
                self.assertEqual(setup["connections"]["read"], existing)

    def test_implicit_ownership_and_malformed_playground_snapshot(self):
        grant = {"fixed": [], "fromInput": ["browser"], "fromVars": [], "modelFields": None}
        constraints = {"forbid": ["tabId"], "require": [], "fixed": [], "fromInput": []}
        _, desc = exchange.discovery(exchange.encoded(catalog(extra=True)))
        review = exchange.field_review(grant, constraints, desc)
        self.assertEqual(review["unavailableRequiredFields"], ["tabId"])
        self.assertEqual(review["implicitRequiredModelFields"], ["format", "tabId"])
        with self.assertRaisesRegex(exchange.ExchangeError, "different Playground"):
            exchange.playground_entry({"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "wrong"}}, "Read")


@unittest.skipUnless(os.environ.get("TROLLM_MCP_TEST_INSPECTOR"), "Set TROLLM_MCP_TEST_INSPECTOR to a built native example")
class NativeBundleTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.catalog = self.root / "catalog.json"
        self.catalog.write_bytes(exchange.encoded(catalog()))
        self.original = exchange.ROOT / "apps/android/app/src/main/assets/flows/browser-summary.tar"
        self.inspector = os.environ["TROLLM_MCP_TEST_INSPECTOR"]
        self.target = self.root / "derived.tar"

    def command(self, command, *args):
        argv = exchange.parser().parse_args([command, "--bundle", str(self.original), "--inspector",
                                            self.inspector, "--discovery", str(self.catalog), *args])
        return exchange.dispatch(argv)

    def derive(self, *args):
        return self.command("derive", "--task", "read-page", "--tool", "e2llm.read_page",
                            "--endpoint", "https://read.example.invalid/mcp", "--auth", "bearer",
                            "--review-read", "--output", str(self.target), *args)

    def make_direct_bundle(self, *, mutation=False, referenced=True, child=False, anonymous=False, protocol=None, explicit_null=False):
        endpoint = "https://read.example.invalid/mcp"
        alias = "source" if child else "isolated-read"
        selected = f"{alias}.read_page"
        sibling = "isolated-read.update_page" if mutation else "isolated-read.inspect_page"
        limits = {"maxSteps": 3, "maxReasonerCalls": 0, "maxTokensTotal": 0, "timeoutS": 30, "artifactMaxMb": 1}
        base = {"schemaVersion": "ledger.execution-plan.v1", "version": 1, "limits": limits,
                "onLimit": "abort", "models": {}}
        root = {**base, "id": "root", "entryStep": "read", "mcp": {
            "servers": [{"name": alias, "url": endpoint}],
            "policies": {selected: {"class": "read"}},
        }, "nodes": {
            "read": {"kind": "task", "taskRef": "read-page", "onVerified": "done"},
            "done": {"kind": "end", "outcome": "succeeded"},
        }}
        setup = {"format": "trollm.flow-setup.v1", "title": "Inspect a fixture", "models": {}}
        if anonymous:
            setup["connections"] = {"isolated-read": {"url": endpoint, "auth": "anonymous"}}
            if explicit_null:
                setup["connections"]["isolated-read"]["issuerUrl"] = None
        setup_raw = exchange.encoded(setup)
        root["setup"] = {"path": "setup.json", "sha256": exchange.sha(setup_raw)}
        files = {"setup.json": setup_raw}

        tasks = {}
        for name, tool in (("read-page", selected), ("other-task", sibling)):
            tasks[name] = {"execution": "tool", "completion": "tool-result", "tools": [tool],
                           "toolArguments": {tool: {"modelFields": [], "fixed": {"browser": "fixture", "tabId": 1}}}}
        other_policy = {"class": "read"}
        if mutation:
            other_policy = {"class": "mutation", "passthrough": True}
            tasks["other-task"]["mutations"] = {"idempotency": "intent-log", "onUncertain": "fail-run"}
        if protocol:
            other_policy.update(descriptorProtocolVersion=protocol, descriptorSha256="a" * 64)
        other_nodes = {
            "inspect": {"kind": "task", "taskRef": "other-task", "onVerified": "done"},
            "done": {"kind": "end", "outcome": "succeeded"},
        }
        if child:
            root["mcp"]["policies"][selected]["resultArtifact"] = "pages"
            tasks["read-page"]["outputContract"] = {
                "outputs": {"items": {"fromArtifact": "pages", "format": "json", "type": "list"}},
                "requireArtifactComplete": ["pages"],
            }
            root["nodes"]["read"]["onVerified"] = "each"
            root["nodes"]["each"] = {
                "kind": "foreach", "items": {"from": "read.outputs.items"},
                "itemKey": "id", "bindAs": "item", "enumeration": "snapshot", "ordering": "source",
                "maxItems": 1, "onLimit": {"status": "paused", "reason": "fixture-limit"},
                "body": {"flowRef": "child"}, "onEmpty": "done", "onComplete": "done",
                "outputs": {"results": {"collect": "body.outputs", "indexBy": "itemKey"}},
            }
            files["child.flow.yaml"] = exchange.encoded({
                **base, "id": "child", "entryStep": "inspect", "nodes": other_nodes,
                "mcp": {"servers": [{"name": "isolated-read", "url": endpoint}],
                        "policies": {sibling: other_policy}},
            })
        else:
            root["mcp"]["policies"][sibling] = other_policy
            if referenced:
                root["nodes"].update(other_nodes)
                root["nodes"]["read"]["onVerified"] = "inspect"
        files["root.flow.yaml"] = exchange.encoded(root)
        files["root.tasks.yaml"] = exchange.encoded({
            "schemaVersion": "ledger.task-registry.v1", "tasks": tasks,
        })
        self.original = self.root / "direct-source.tar"
        self.original.write_bytes(exchange.pack_bundle(files, "root.flow.yaml", "root.tasks.yaml"))
        return selected

    def derive_direct(self, selected, mode="anonymous"):
        return self.command(
            "derive", "--task", "read-page", "--tool", selected, "--review-read",
            "--endpoint", "https://read.example.invalid/mcp", "--auth", mode, "--output", str(self.target),
        )

    def test_anonymous_derivation_refuses_rebinding_other_reads_and_mutations(self):
        for fixture in ({"mutation": True}, {"referenced": False}):
            with self.subTest(fixture=fixture):
                selected = self.make_direct_bundle(**fixture)
                with self.assertRaisesRegex(exchange.ExchangeError, "Anonymous setup.*dedicated fresh alias"):
                    self.derive_direct(selected)
                self.assertFalse(self.target.exists())

    def test_child_only_target_cannot_become_a_root_connection(self):
        selected = self.make_direct_bundle(child=True)
        for mode in ("anonymous", "bearer", "oauth"):
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(exchange.ExchangeError, "existing alias to the root.*dedicated fresh alias"):
                    self.derive_direct(selected, mode)

    def test_same_anonymous_endpoint_requires_compatible_protocol_and_is_idempotent(self):
        selected = self.make_direct_bundle(anonymous=True, protocol="2025-03-26")
        with self.assertRaisesRegex(exchange.ExchangeError, "pins another MCP protocol.*dedicated fresh alias"):
            self.derive_direct(selected)
        for explicit_null in (False, True):
            with self.subTest(explicit_null=explicit_null):
                selected = self.make_direct_bundle(
                    anonymous=True, protocol="2025-06-18", explicit_null=explicit_null,
                )
                raw = self.derive_direct(selected)
                original, manifest, _ = exchange.sources(self.original.read_bytes())
                derived, _, _ = exchange.sources(raw)
                self.assertEqual(json.loads(original["setup.json"]), json.loads(derived["setup.json"]))
                source_policy = yaml.safe_load(original[manifest["entryFlow"]])["mcp"]["policies"]
                derived_policy = yaml.safe_load(derived[manifest["entryFlow"]])["mcp"]["policies"]
                self.assertEqual(derived_policy["isolated-read.inspect_page"], source_policy["isolated-read.inspect_page"])
                self.target.write_bytes(raw)
                self.original = self.target
                self.assertEqual(self.derive_direct(selected), raw)

    def test_read_alias_roundtrip_preserves_mutation_and_setup(self):
        portable = json.loads(self.command("export", "--task", "read-page", "--tool", "e2llm.read_page"))
        self.assertEqual(portable["fieldOwnership"]["fromInput"], ["browser"])
        self.assertEqual(portable["fieldOwnership"]["fromVars"], ["tabId"])
        self.assertEqual(exchange.discovery(exchange.encoded(portable))[0], catalog())
        original = self.original.read_bytes()
        initial_files, manifest, _ = exchange.sources(original)
        raw = self.derive()
        files, _, _ = exchange.sources(raw)
        plan = yaml.safe_load(files[manifest["entryFlow"]])
        baseline = yaml.safe_load(initial_files[manifest["entryFlow"]])
        self.assertEqual(plan["mcp"]["policies"]["e2llm.act"], baseline["mcp"]["policies"]["e2llm.act"])
        self.assertEqual(plan["nodes"], baseline["nodes"])
        self.assertEqual(plan["mcp"]["policies"]["isolated-read.read_page"]["descriptorSha256"],
                         catalog()["descriptorSha256"])
        original_setup = json.loads(initial_files["setup.json"])
        setup = json.loads(files["setup.json"])
        self.assertEqual(setup["models"], original_setup["models"])
        self.assertEqual(setup["connections"]["e2llm"], original_setup["connections"]["e2llm"])
        self.assertEqual(setup["input"]["toolArguments"]["isolated-read.read_page"],
                         original_setup["input"]["toolArguments"]["e2llm.read_page"])
        self.assertEqual(exchange.sha(files["setup.json"]), plan["setup"]["sha256"])
        self.assertEqual(self.original.read_bytes(), original)
        self.target.write_bytes(raw)
        self.original = self.target
        self.assertEqual(self.derive(), raw)
        self.assertTrue(json.loads(self.command("export", "--task", "read-page", "--tool",
                                                "isolated-read.read_page"))["descriptorMatchesPin"])

    def test_portable_review_binds_original_and_allows_only_its_exact_derived_result(self):
        original = self.original
        portable = self.command("export", "--task", "read-page", "--tool", "e2llm.read_page")
        self.catalog.write_bytes(portable)
        expected = self.derive()
        self.target.write_bytes(expected)
        self.original = self.target
        self.assertEqual(self.derive("--reviewed-source", str(original)), expected)
        files, manifest, _ = exchange.sources(expected)
        prompt = next(path for path in files if path.endswith(".md"))
        files[prompt] += b"Changed instructions."
        self.original = self.root / "changed.tar"
        self.original.write_bytes(exchange.pack_bundle(files, manifest["entryFlow"], manifest["taskRegistry"]))
        with self.assertRaisesRegex(exchange.ExchangeError, "original to verify"):
            self.derive()
        with self.assertRaisesRegex(exchange.ExchangeError, "differs from the exact result"):
            self.derive("--reviewed-source", str(original))
        self.original = original
        altered = json.loads(portable)
        altered["fieldOwnership"]["fromVars"] = []
        self.catalog.write_bytes(exchange.encoded(altered))
        with self.assertRaisesRegex(exchange.ExchangeError, "field ownership"):
            self.derive()

    def test_playground_profile_reimports_same_bundle(self):
        portable = self.command("export", "--task", "read-page", "--tool", "e2llm.read_page")
        remote = exchange.discovery(portable)
        selected = exchange.plan_playground(
            "workflow", "ReadOnly", "https://read.example.invalid/mcp", "Selected read", remote,
        )["resource"]
        selected["metadata"]["resourceVersion"] = "123"
        snapshot = self.root / "playground.json"
        snapshot.write_bytes(exchange.encoded(selected))
        profile = self.root / "profile.json"
        profile.write_bytes(exchange.dispatch(exchange.parser().parse_args([
            "playground-read", "--configmap", str(snapshot), "--key", "ReadOnly",
            "--namespace", "workflow", "--auth", "bearer",
        ])))
        self.assertEqual(self.command(
            "derive", "--task", "read-page", "--tool", "e2llm.read_page",
            "--profile", str(profile), "--review-read", "--output", str(self.target),
        ), self.derive())

    def test_anonymous_derive_pins_endpoint_and_reimports_the_exact_bundle(self):
        original = self.original
        self.catalog.write_bytes(self.command("export", "--task", "read-page", "--tool", "e2llm.read_page"))
        endpoint = "https://read.example.invalid/mcp"
        flags = ["--task", "read-page", "--tool", "e2llm.read_page", "--review-read", "--output", str(self.target)]
        expected = self.command("derive", *flags, "--endpoint", endpoint, "--auth", "anonymous")
        files, manifest, _ = exchange.sources(expected)
        plan = yaml.safe_load(files[manifest["entryFlow"]])
        setup = json.loads(files["setup.json"])
        self.assertEqual(setup["connections"]["isolated-read"], {"url": endpoint, "auth": "anonymous"})
        self.assertEqual(plan["mcp"]["policies"]["isolated-read.read_page"]["descriptorProtocolVersion"],
                         catalog()["protocolVersion"])
        self.assertEqual(plan["mcp"]["policies"]["isolated-read.read_page"]["descriptorSha256"],
                         catalog()["descriptorSha256"])
        self.assertEqual(plan["setup"]["sha256"], exchange.sha(files["setup.json"]))
        self.target.write_bytes(expected)
        self.original = self.target
        profile = self.root / "profile.json"
        profile.write_bytes(exchange.encoded(exchange.connection(endpoint, "anonymous")))
        self.assertEqual(self.command("derive", *flags, "--profile", str(profile),
                                      "--reviewed-source", str(original)), expected)

    def test_refuse_required_argument_drift_and_reclassified_read(self):
        self.catalog.write_bytes(exchange.encoded(catalog(extra=True)))
        with self.assertRaisesRegex(exchange.ExchangeError, "required model fields"):
            self.derive()
        self.catalog.write_bytes(exchange.encoded(catalog(destructive=True)))
        with self.assertRaisesRegex(exchange.ExchangeError, "conflict"):
            self.derive()

    def test_no_implicit_new_model_grant(self):
        self.original = exchange.ROOT / "apps/android/app/src/main/assets/flows/text-summary.tar"
        self.catalog.write_bytes(exchange.encoded(catalog(name="catalog_read")))
        prompt = self.root / "reviewed.md"
        prompt.write_text("Call the approved isolated-read catalog_read tool before reporting.\n")
        flags = ["--task", "summarize-text", "--endpoint", "https://read.example.invalid/mcp",
                 "--auth", "bearer", "--review-read", "--add-read", "--prompt-file", str(prompt),
                 "--output", str(self.target)]
        with self.assertRaisesRegex(exchange.ExchangeError, "at least two steps"):
            self.command("derive", *flags)
        files, manifest, _ = exchange.sources(self.original.read_bytes())
        registry_path = manifest["taskRegistry"]
        registry = yaml.safe_load(files[registry_path])
        registry["tasks"]["summarize-text"]["loop"]["maxSteps"] = 2
        files[registry_path] = yaml.safe_dump(registry).encode()
        self.original = self.root / "two-step-coder.tar"
        self.original.write_bytes(exchange.pack_bundle(files, manifest["entryFlow"], registry_path))
        raw = self.command("derive", *flags)
        self.target.write_bytes(raw)
        self.original = self.target
        self.assertEqual(self.command("derive", *flags), raw)


if __name__ == "__main__":
    unittest.main()
