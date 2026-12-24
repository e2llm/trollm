#!/usr/bin/env python3
"""Check plan schemas/edges and complete reference registries and prompts.

Procurement is a design skeleton: its registry and evaluate-product subflow are
not supplied. Validate its schema/edges, but do not present it as executable.
"""
import json
import hashlib
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from flow_checks import validate_fixed_tool_arguments, validate_task_execution, validate_task_node

ROOT = Path(__file__).resolve().parents[1]


def location(path, fields=()):
    pointer = "/" + "/".join(str(field).replace("~", "~0").replace("/", "~1") for field in fields)
    return f"{path.relative_to(ROOT)}: {pointer}"


def fail(path, fields, cause):
    raise ValueError(f"{location(path, fields)}: {cause}")


def load_yaml(path):
    try:
        return yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as error:
        fail(path, (), error)


def load_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as error:
        fail(path, (), error)


def validate_schema(validator, value, path, fields=()):
    errors = sorted(validator.iter_errors(value), key=lambda error: str(error.absolute_path))
    if errors:
        raise ValueError("; ".join(
            f"{location(path, (*fields, *error.absolute_path))}: {error.message}"
            for error in errors
        ))


schema = json.loads((ROOT / "schemas/execution-plan.v1.schema.json").read_text())
Draft202012Validator.check_schema(schema)
validator = Draft202012Validator(schema)
task_result_schema = json.loads((ROOT / "schemas/task-result-artifact.v1.schema.json").read_text())
Draft202012Validator.check_schema(task_result_schema)
task_result_validator = Draft202012Validator(task_result_schema)
setup_validators = {}
for version in ("v1", "v2"):
    format_name = f"trollm.flow-setup.{version}"
    setup_schema = json.loads((ROOT / f"schemas/flow-setup.{version}.schema.json").read_text())
    Draft202012Validator.check_schema(setup_schema)
    setup_validators[format_name] = Draft202012Validator(setup_schema)
plans = {}
plan_paths = {}
flow_packages = [ROOT / "flows/starters", ROOT / "flows/diagnostics"]
packaged_plans = sorted(path for directory in flow_packages for path in directory.glob("*/*.flow.yaml"))
for path in sorted((ROOT / "flows/examples").glob("*.flow.yaml")) + packaged_plans:
    plan = load_yaml(path)
    validate_schema(validator, plan, path)
    if plan["id"] in plans:
        fail(path, ("id",), f"duplicate flow ID: {plan['id']}")
    plans[plan["id"]] = plan
    plan_paths[plan["id"]] = path
    if reference := plan.get("setup"):
        descriptor = (path.parent / reference["path"]).resolve()
        if not descriptor.is_relative_to(path.parent.resolve()) or not descriptor.is_file():
            fail(path, ("setup", "path"), "missing or escaping setup descriptor")
        data = descriptor.read_bytes()
        if hashlib.sha256(data).hexdigest() != reference["sha256"]:
            fail(path, ("setup", "sha256"), "setup descriptor SHA-256 mismatch")
        try:
            setup = json.loads(data)
        except ValueError as error:
            fail(descriptor, (), error)
        format_name = setup.get("format") if isinstance(setup, dict) else None
        if not isinstance(format_name, str) or format_name not in setup_validators:
            fail(descriptor, ("format",), f"unsupported setup descriptor format {format_name!r}")
        validate_schema(setup_validators[format_name], setup, descriptor)
        print(f"setup schema and pin OK: {descriptor.relative_to(ROOT)}")
    nodes = plan["nodes"]
    if plan["entryStep"] not in nodes:
        fail(path, ("entryStep",), "missing entry step")
    for node_id, node in nodes.items():
        prefix = ("nodes", node_id)
        edges = [((key,), node.get(key)) for key in ("onVerified", "onEmpty", "onComplete", "onLimit")]
        edges.extend((("onItemOutcome", key), value) for key, value in node.get("onItemOutcome", {}).items())
        edges.append((("onError", "then"), node.get("onError", {}).get("then")))
        edges.extend((("routes", key), value) for key, value in node.get("routes", {}).items())
        for key, route in node.get("routes", {}).items():
            if isinstance(route, dict) and route["status"] == "paused" and "resumeAt" not in route:
                fail(path, (*prefix, "routes", key, "resumeAt"), "paused route requires resumeAt")
        for fields, edge in edges:
            if isinstance(edge, dict) and "resumeAt" in edge:
                if edge["status"] != "paused" or edge["resumeAt"] not in nodes:
                    fail(path, (*prefix, *fields, "resumeAt"), "invalid resumeAt continuation")
            if isinstance(edge, str) and edge not in nodes:
                fail(path, (*prefix, *fields), f"unknown transition {edge}")
    print(f"schema and transitions OK: {path.relative_to(ROOT)}")

references = [(name, ROOT / "flows/tasks" / registry) for name, registry in (
    ("ticket-triage", "tickets.tasks.yaml"),
    ("minimal-summary", "minimal-summary.tasks.yaml"),
    ("bitnet-reasoning", "bitnet-reasoning.tasks.yaml"),
    ("prose-calculation", "prose-calculation.tasks.yaml"),
    ("adaptive-routing", "adaptive-routing.tasks.yaml"),
    ("record-lookup", "record-lookup.tasks.yaml"),
    ("direct-calculation", "direct-calculation.tasks.yaml"),
)]
# A flow package can contain reusable child plans sharing its root registry.
# Validate every plan above, then resolve each package from its named root.
references.extend((directory.name,
                   directory / f"{directory.name}.tasks.yaml")
                  for parent in flow_packages for directory in sorted(parent.glob("*/"))
                  if directory.is_dir() and (directory / f"{directory.name}.flow.yaml").is_file())
for root_flow, registry_path in references:
    registry = load_yaml(registry_path)
    if not isinstance(registry, dict) or registry.get("schemaVersion") != "ledger.task-registry.v1":
        fail(registry_path, ("schemaVersion",), "expected ledger.task-registry.v1")
    if not isinstance(registry.get("tasks"), dict):
        fail(registry_path, ("tasks",), "expected a task mapping")
    for name, task in registry["tasks"].items():
        prefix = ("tasks", name)
        if not isinstance(task, dict):
            fail(registry_path, prefix, "expected a task mapping")
        validate_schema(task_result_validator, task, registry_path, prefix)
        try:
            validate_task_execution(task, ROOT / "schemas")
            validate_fixed_tool_arguments(task, ROOT / "schemas")
        except ValidationError as error:
            fail(registry_path, (*prefix, *error.absolute_path), error.message)
        except (ValueError, KeyError, TypeError, OSError) as error:
            fail(registry_path, prefix, error)
        contract = task.get("outputContract", {})
        if not isinstance(contract, dict):
            fail(registry_path, (*prefix, "outputContract"), "expected a mapping")
        outputs = contract.get("outputs", {})
        if not isinstance(outputs, dict):
            fail(registry_path, (*prefix, "outputContract", "outputs"), "expected a mapping")
        for output_name, output in outputs.items():
            fields = (*prefix, "outputContract", "outputs", output_name)
            if not isinstance(output, dict):
                fail(registry_path, fields, "expected a mapping")
            if "schema" in output:
                if not ("fromArtifact" in output or output.get("from") == "model") or not isinstance(output["schema"], dict):
                    fail(registry_path, (*fields, "schema"), "schema requires a model/artifact output and JSON object")
                try:
                    Draft202012Validator.check_schema(output["schema"])
                except SchemaError as error:
                    fail(registry_path, (*fields, "schema", *error.absolute_path), error.message)
            if "view" in output:
                binding = {key: value for key, value in output.items() if key not in ("type", "schema")}
                validate_schema(Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/nodeOutputBinding"}), binding, registry_path, fields)
        if task.get("execution", "model") == "model":
            if not isinstance(task.get("prompt"), str):
                fail(registry_path, (*prefix, "prompt"), "expected a prompt path")
            prompt = (registry_path.parent / task["prompt"]).resolve()
            if not prompt.is_relative_to(registry_path.parent.resolve()) or not prompt.is_file():
                fail(registry_path, (*prefix, "prompt"), "missing or escaping prompt")

    pending, seen = [(root_flow, registry_path, ())], set()
    while pending:
        flow_id, parent_path, fields = pending.pop()
        if flow_id in seen:
            continue
        seen.add(flow_id)
        if flow_id not in plans:
            fail(parent_path, fields, f"missing subflow: {flow_id}")
        path = plan_paths[flow_id]
        for node_id, node in plans[flow_id]["nodes"].items():
            prefix = ("nodes", node_id)
            if node["kind"] == "task" and node["taskRef"] not in registry["tasks"]:
                fail(path, (*prefix, "taskRef"), f"missing task {node['taskRef']}")
            if node["kind"] == "task":
                task = registry["tasks"][node["taskRef"]]
                try:
                    validate_task_node(task, node, plans[flow_id]["models"])
                except ValueError as error:
                    fail(path, prefix, error)
            for key in ("body", "between"):
                if key in node:
                    pending.append((node[key]["flowRef"], path, (*prefix, key, "flowRef")))
    print(f"{root_flow} references and prompts OK ({len(seen)} flows)")
print("procurement: schema-only design skeleton (not an executable bundle)")

# Optional business descriptions are checked against their actual source package.
# They never become part of execution-plan YAML or runtime control flow.
presentation_schema = json.loads(
    (ROOT / "apps/flow-review/flow-review.schema.json").read_text()
)
Draft202012Validator.check_schema(presentation_schema)
presentation_validator = Draft202012Validator(presentation_schema)
for path in sorted((ROOT / "flows/starters").glob("*/flow-review.json")):
    presentation = load_json(path)
    validate_schema(presentation_validator, presentation, path)
    package_plans = [load_yaml(p) for p in path.parent.rglob("*.flow.yaml")]
    actual_nodes = {(p["id"], node) for p in package_plans for node in p["nodes"]}
    phase_ids, assigned = set(), set()
    for phase_index, phase in enumerate(presentation["phases"]):
        if phase["id"] in phase_ids:
            fail(path, ("phases", phase_index, "id"), f"duplicate presentation phase {phase['id']}")
        phase_ids.add(phase["id"])
        for ref_index, ref in enumerate(phase["nodes"]):
            key = (ref["flow"], ref["node"])
            if key not in actual_nodes or key in assigned:
                fail(path, ("phases", phase_index, "nodes", ref_index), f"unknown or duplicate phase reference {key}")
            assigned.add(key)
    print(f"presentation schema and phase references OK: {path.relative_to(ROOT)}")
