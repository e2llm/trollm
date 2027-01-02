#!/usr/bin/env python3
"""Exchange reviewed MCP requirements, discovery descriptors and Playground references."""

import argparse
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unicodedata
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/android"))
from bundle_paths import archive_path, pack_bundle  # noqa: E402

PROTOCOLS = ("2025-03-26", "2025-06-18", "2025-11-25", "2026-07-28")
DISCOVERY = "trollm.mcp-discovery.v1"
CATALOG_DISCOVERY = "trollm.mcp-discovery.v2"
MANIFEST = "trollm.mcp-exchange.v1"
PROFILE = "trollm.mcp-connection.v1"
AUTH_MODES = ("anonymous", "bearer", "oauth")
PLAYGROUND = "gen-ai-aa-mcp-servers"
MAX_JSON = 1024 * 1024
MAX_DESCRIPTOR = 4 * MAX_JSON
# Allow JSON quoting of the native descriptor, the bounded catalog, and
# portable reviews' field ownership and schema-derived name lists.
MAX_RECEIPT = 24 * MAX_JSON
MAX_BUNDLE = 64 * 1024 * 1024
HINTS = {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}
SHA = r"[a-f0-9]{64}"
ALIAS = r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
KEY = r"[A-Za-z0-9][-A-Za-z0-9_.]{0,252}"
NAMESPACE = r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?"


class ExchangeError(ValueError):
    pass


def check(condition, message):
    if not condition:
        raise ExchangeError(message)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def unique(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs), "Duplicate document key.")
    return obj


def reject_nonfinite(_):
    raise ExchangeError("Invalid non-finite JSON value.")


def document(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject_nonfinite)


class SourceLoader(yaml.SafeLoader):
    # Keep YAML 1.2 string spellings used by the native serde_yaml reader.
    yaml_implicit_resolvers = {
        first: [(tag, expression) for tag, expression in rules if tag not in {
            "tag:yaml.org,2002:bool", "tag:yaml.org,2002:int", "tag:yaml.org,2002:float",
            "tag:yaml.org,2002:timestamp",
        }]
        for first, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


SourceLoader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
                                   "tTfF")
SourceLoader.add_implicit_resolver("tag:yaml.org,2002:int",
                                   re.compile(r"^[-+]?(?:0|[1-9][0-9]*|0[xob][0-9a-fA-F]+)$"), "-+0123456789")
SourceLoader.add_implicit_resolver("tag:yaml.org,2002:float",
                                   re.compile(r"^[-+]?(?:(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?|"
                                              r"[0-9]+[eE][-+]?[0-9]+)$"), "-+0123456789.")


def yaml_integer(loader, node):
    value = loader.construct_scalar(node)
    base = 0 if value.lstrip("-+").startswith(("0x", "0o", "0b")) else 10
    return int(value, base)


SourceLoader.add_constructor("tag:yaml.org,2002:int", yaml_integer)


def yaml_mapping(loader, node):
    if isinstance(node, yaml.MappingNode):
        loader.flatten_mapping(node)
    return unique(loader.construct_pairs(node))


SourceLoader.add_constructor("tag:yaml.org,2002:map", yaml_mapping)


def read_file(path, maximum=MAX_JSON):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        check(stat.S_ISREG(st.st_mode) and st.st_size <= maximum, "Expected a bounded regular file.")
        data = stream.read(maximum + 1)
    check(len(data) <= maximum, "Input grew beyond its size bound.")
    return data


def write(path, data):
    if path is None:
        sys.stdout.buffer.write(data)
        return
    # Keep a partial write private, even on interruption. Link the complete
    # file without replacing anything another invocation has already published.
    with tempfile.NamedTemporaryFile(dir=Path(path).parent, prefix=".mcp-") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
        try:
            os.link(stream.name, path)
        except FileExistsError:
            check(read_file(path, MAX_BUNDLE) == data, "Output exists with different bytes.")


def matched(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def endpoint(value):
    check(isinstance(value, str) and value.startswith("https://") and len(value) <= 2048
          and not any(ord(c) <= 32 or c == "\\" for c in value), "Invalid HTTPS endpoint.")
    uri = urlsplit(value)
    check(uri.scheme == "https" and uri.hostname and uri.username is None and uri.password is None
          and uri.port != 0 and "?" not in value and "#" not in value,
          "Require HTTPS without embedded credentials, query or fragment.")
    return value


def connection(url, auth, issuer=None):
    check(auth in AUTH_MODES, "Select anonymous, bearer or oauth; credentials remain in the runtime vault.")
    check(issuer is None or auth == "oauth", "Only OAuth takes an issuer.")
    profile = {"format": PROFILE, "endpoint": endpoint(url), "auth": auth}
    if issuer is not None:
        profile["issuerUrl"] = endpoint(issuer)
    return profile


def validate_annotations(annotations):
    check(isinstance(annotations, dict) and annotations.keys() <= HINTS
          and all(type(hint) is bool for hint in annotations.values()), "Invalid standard capability hints.")


def catalog_name(name):
    if not isinstance(name, str) or not name.strip():
        return False
    try:
        return len(name.encode("utf-8")) <= 128 and all(unicodedata.category(char) != "Cc" for char in name)
    except UnicodeEncodeError:
        return False


def validate_catalog(receipt, descriptor, annotations):
    catalog = receipt["catalog"]
    check(isinstance(catalog, list) and 1 <= len(catalog) <= 1024
          and len(catalog) == receipt["visibleTools"], "Invalid or incomplete discovery catalog.")
    previous = ""
    selected = None
    for tool in catalog:
        check(isinstance(tool, dict) and set(tool) == {"name", "descriptorSha256", "annotations"}
              and catalog_name(tool["name"]) and tool["name"] > previous
              and matched(SHA, tool["descriptorSha256"]), "Invalid or unordered discovery catalog entry.")
        validate_annotations(tool["annotations"])
        previous = tool["name"]
        if previous == descriptor["name"]:
            selected = tool
    check(selected is not None and selected["descriptorSha256"] == receipt["descriptorSha256"]
          and selected["annotations"] == annotations, "Selected descriptor disagrees with the discovery catalog.")


def discovery(raw):
    check(len(raw) <= MAX_RECEIPT, "Discovery receipt exceeds its byte bound.")
    value = document(raw)
    portable_tool = None
    portable_pin = None
    if isinstance(value, dict) and value.get("format") == MANIFEST:
        portable_tool = value.get("tool", "")
        portable_pin = value.get("authoredDescriptorSha256")
        check(isinstance(portable_tool, str) and value.get("fieldOwnership", {}).get("authoredClass") == "read",
              "Portable descriptor must describe an explicitly authored read.")
        value = value.get("discovery")
    fields = {
        "format", "serverAlias", "protocolVersion", "visibleTools", "descriptorSha256", "descriptorJson", "endpointSha256",
    }
    check(isinstance(value, dict) and value.get("format") in (DISCOVERY, CATALOG_DISCOVERY),
          "Invalid native MCP discovery receipt.")
    includes_catalog = value["format"] == CATALOG_DISCOVERY
    if includes_catalog:
        fields.add("catalog")
    check(set(value) == fields and matched(ALIAS, value["serverAlias"])
          and value["serverAlias"] not in {"local", "flow"}
          and matched(SHA, value["endpointSha256"]) and value["protocolVersion"] in PROTOCOLS
          and type(value["visibleTools"]) is int and 0 < value["visibleTools"] <= 65536
          and isinstance(value["descriptorJson"], str) and matched(SHA, value["descriptorSha256"]),
          "Invalid native MCP discovery receipt.")
    descriptor_json = value["descriptorJson"]
    check(len(descriptor_json) <= MAX_DESCRIPTOR, "Selected descriptor exceeds its UTF-8 byte bound.")
    descriptor_raw = descriptor_json.encode("utf-8")
    check(len(descriptor_raw) <= MAX_DESCRIPTOR, "Selected descriptor exceeds its UTF-8 byte bound.")
    check(sha(descriptor_raw) == value["descriptorSha256"], "Descriptor fingerprint mismatch.")
    desc = document(descriptor_raw)
    check(isinstance(desc, dict) and {"name", "inputSchema"} <= desc.keys()
          <= {"name", "inputSchema", "outputSchema", "annotations"}
          and matched(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", desc["name"])
          and isinstance(desc["inputSchema"], dict)
          and ("outputSchema" not in desc or isinstance(desc["outputSchema"], dict)), "Invalid selected descriptor.")
    annotations = desc.get("annotations", {})
    validate_annotations(annotations)
    if includes_catalog:
        validate_catalog(value, desc, annotations)
    check(portable_tool is None or portable_tool.partition(".")[2] == desc["name"],
          "Portable manifest and discovery select different tools.")
    check(portable_pin is None or portable_pin == value["descriptorSha256"],
          "Portable manifest has an unresolved descriptor drift.")
    return value, desc


def native(path, inspector):
    command = [str(Path(inspector).resolve()), str(path)] if inspector else [
        "cargo", "run", "--quiet", "--locked", "-p", "trollm-flow-review",
        "--example", "tool_requirements", "--", str(path),
    ]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, timeout=180, check=False)
    check(result.returncode == 0 and len(result.stdout) <= MAX_JSON, "Native inspector rejected the bundle.")
    inventory = document(result.stdout)
    check(inventory.get("format") == "trollm.tool-requirements.v1", "Unsupported native tool inventory.")
    return inventory


def sources(raw):
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        members = {}
        for item in archive:
            check(item.isreg() and len(members) < 4096, "Bundle contains unexpected members.")
            name = archive_path(item.name)
            check(name not in members, "Bundle contains duplicate members.")
            with archive.extractfile(item) as file:
                members[name] = file.read()
    manifest_raw = members.pop("manifest.json")
    manifest = document(manifest_raw)
    check(manifest.get("format") == "trollm.flow-bundle.v1", "An installable bundle is required.")
    expected = unique([(entry["path"], entry["sha256"]) for entry in manifest["files"]])
    check(set(members) == set(expected)
          and all(sha(raw) == expected[name] for name, raw in members.items()), "Bundle file fingerprint mismatch.")
    return members, manifest, sha(manifest_raw)


def bundle(path, inspector, scratch):
    raw = read_file(path, MAX_BUNDLE)
    snapshot = scratch / "input.tar"
    write(snapshot, raw)
    inventories = native(snapshot, inspector)
    files, manifest, manifest_sha = sources(raw)
    return inventories, files, manifest, manifest_sha


def setup_state(files, plan_path, plan):
    reference = plan.get("setup")
    if reference is None:
        return None, {}
    path = archive_path(PurePosixPath(plan_path).parent / archive_path(reference["path"]))
    check(sha(files[path]) == reference["sha256"], "Setup fingerprint mismatch.")
    return path, document(files[path])


def setup_constraints(setup, tool):
    binding = setup.get("input", {}).get("toolArguments", {}).get(tool, {})
    return {field: sorted(binding.get(field, ())) for field in ("fixed", "fromInput", "forbid", "require")}


def portable(inventory, manifest_sha, task, tool, setup, remote=None):
    requirements = inventory["tasks"].get(task, {}).get("tools", {})
    grant = requirements.get(tool)
    check(isinstance(grant, dict), "Selected tool is absent from the referenced task.")
    setup_fields = setup_constraints(setup, tool)
    result = {
        "format": MANIFEST, "bundleManifestSha256": manifest_sha, "task": task, "tool": tool,
        "execution": inventory["tasks"][task]["execution"], "fieldOwnership": grant,
        "setupFieldConstraints": setup_fields,
    }
    if remote:
        receipt, desc = remote
        check(tool.partition(".")[2] == desc["name"], "Selected catalog tool differs from the authored tool.")
        result["discovery"] = receipt
        result["fieldReview"] = field_review(grant, setup_fields, desc)
    return result


def field_review(grant, setup_fields, desc):
    schema = desc["inputSchema"]
    properties = schema.get("properties", {})
    required = schema.get("required", [])
    check(isinstance(properties, dict) and isinstance(required, list)
          and all(isinstance(field, str) for field in required), "Invalid advertised argument properties.")
    fields = set(properties)
    known = {item for field in ("fixed", "fromInput", "fromVars") for item in grant[field]}
    model = grant["modelFields"]
    omitted = set(setup_fields["forbid"])
    known.update(setup_fields["fixed"])
    known.update(setup_fields["fromInput"])
    selected_required = set(required) | set(setup_fields["require"])
    allowed_model = fields if model is None else set(model)
    return {
        "advertisedFields": sorted(fields), "requiredFields": sorted(selected_required),
        "undeclaredSelectedFields": sorted((known | set(model or ()) | selected_required) - fields),
        "unavailableRequiredFields": sorted(selected_required - ((known | allowed_model) - omitted)),
        "implicitRequiredModelFields": sorted(selected_required - known) if model is None else [],
    }


def compare(first, second):
    old, old_descriptor = first
    new, new_descriptor = second
    result = {
        "descriptorChanged": old["descriptorSha256"] != new["descriptorSha256"],
        "toolChanged": old_descriptor["name"] != new_descriptor["name"],
        "inputSchemaChanged": old_descriptor["inputSchema"] != new_descriptor["inputSchema"],
        "outputSchemaChanged": old_descriptor.get("outputSchema") != new_descriptor.get("outputSchema"),
        "hintsChanged": old_descriptor.get("annotations") != new_descriptor.get("annotations"),
        "requiredAdded": sorted(set(new_descriptor["inputSchema"].get("required", ()))
                                - set(old_descriptor["inputSchema"].get("required", ()))),
        "requiredRemoved": sorted(set(old_descriptor["inputSchema"].get("required", ()))
                                  - set(new_descriptor["inputSchema"].get("required", ()))),
        "serverScopeChanged": old["visibleTools"] != new["visibleTools"],
        "endpointChanged": old["endpointSha256"] != new["endpointSha256"],
        "protocolChanged": old["protocolVersion"] != new["protocolVersion"],
    }
    if "catalog" in old and "catalog" in new:
        previous = {tool["name"]: tool for tool in old["catalog"]}
        current = {tool["name"]: tool for tool in new["catalog"]}
        added = sorted(current.keys() - previous.keys())
        removed = sorted(previous.keys() - current.keys())
        changed = sorted(name for name in previous.keys() & current.keys() if previous[name] != current[name])
        result["catalogComparison"] = {"available": True, "added": added, "removed": removed, "changed": changed}
        result["serverScopeChanged"] = bool(added or removed or changed)
    elif "catalog" in old or "catalog" in new:
        result["catalogComparison"] = {"available": False}
    return result


def reviewed_read(desc):
    hints = desc.get("annotations", {})
    check(hints.get("readOnlyHint") is not False and hints.get("destructiveHint") is not True,
          "Catalog hints conflict with the explicit read policy.")


def set_equal(mapping, key, value):
    check(key not in mapping or mapping[key] == value, "Target configuration conflicts with an existing entry.")
    mapping[key] = value


def edit_prompt(files, registry_path, task, old_alias, new_alias, tool_name, explicit):
    if explicit is None and old_alias == new_alias:
        return
    check(isinstance(task.get("prompt"), str), "Model task prompt is unavailable.")
    original_path = PurePosixPath(archive_path(task["prompt"]))
    parent = PurePosixPath(registry_path).parent
    original = files[archive_path(parent / original_path)]
    if explicit is None:
        prompt = original.decode("utf-8")
        pattern = r'("server"\s*:\s*")' + re.escape(old_alias) + r'("\s*,\s*"tool"\s*:\s*"' + re.escape(tool_name) + r'")'
        updated, count = re.subn(pattern, lambda match: match[1] + new_alias + match[2], prompt)
        check(count > 0 or old_alias not in prompt, "Provide a reviewed prompt that uses the selected alias.")
        if count == 0:
            return
        content = updated.encode("utf-8")
    else:
        content = read_file(explicit)
        check(bool(content.strip()), "Reviewed prompt is empty.")
        content.decode("utf-8")
    path = original_path.with_name(f"{original_path.stem}.{new_alias}{original_path.suffix}")
    files_path = archive_path(parent / path)
    set_equal(files, files_path, content)
    task["prompt"] = archive_path(path)


def same_anonymous_connection(connection, endpoint):
    target = {"url": endpoint, "auth": "anonymous"}
    return connection in (target, {**target, "issuerUrl": None})


def patch_setup(setup, old_tool, new_tool, alias, profile):
    connections = setup.setdefault("connections", {})
    target = {"url": profile["endpoint"], "auth": profile["auth"]}
    if "issuerUrl" in profile:
        target["issuerUrl"] = profile["issuerUrl"]
    if profile["auth"] != "anonymous" or not same_anonymous_connection(connections.get(alias), profile["endpoint"]):
        set_equal(connections, alias, target)
    arguments = setup.get("input", {}).get("toolArguments", {})
    if old_tool in arguments:
        set_equal(arguments, new_tool, deepcopy(arguments[old_tool]))


def serve_source(policy):
    serve = policy.get("serveFrom")
    return serve.get("fetchedBy") if isinstance(serve, dict) else None


def derive(args, existing, remote, profile, scratch):
    before, files, manifest, _ = existing
    receipt, desc = remote
    alias, tool_name = receipt["serverAlias"], desc["name"]
    check(sha(endpoint(profile["endpoint"]).encode("utf-8")) == receipt["endpointSha256"],
          "Discover the selected destination endpoint with the intended identity before adoption.")
    old_tool = args.tool
    new_tool = f"{alias}.{tool_name}"
    check(args.review_read, "Explicit operator selection of a read policy is required.")
    reviewed_read(desc)
    if args.baseline_discovery:
        delta = compare(discovery(read_file(args.baseline_discovery, MAX_RECEIPT)), remote)
        check(not any(delta[key] for key in ("descriptorChanged", "protocolChanged")),
              "Descriptor or protocol drift requires independent review before adoption.")
    check(args.task in before["tasks"], "Task must be referenced by the original flow.")
    task_grants = before["tasks"][args.task]["tools"]
    plan_path, registry_path = manifest["entryFlow"], manifest["taskRegistry"]
    plan = yaml.load(files[plan_path], Loader=SourceLoader)
    registry = yaml.load(files[registry_path], Loader=SourceLoader)
    tasks = registry["tasks"]
    task = tasks[args.task]
    children = [yaml.load(data, Loader=SourceLoader) for name, data in files.items()
                if name.endswith(".flow.yaml") and name != plan_path]
    child_connections = {
        server["name"] for child in children for server in child.get("mcp", {}).get("servers", [])
    }
    setup_path, setup = setup_state(files, plan_path, plan)
    check(setup_path, "A verified setup descriptor is required to preserve an explicit connection profile.")
    mcp = plan.setdefault("mcp", {})
    policies = mcp.setdefault("policies", {})
    old_policy = policies.get(old_tool, {})
    new_policy = policies.get(new_tool, {})
    policy_sets = [policies, *(child.get("mcp", {}).get("policies", {}) for child in children)]
    other_tools = {
        tool for task_ref, definition in tasks.items() for tool in definition.get("tools", [])
        if task_ref != args.task or tool not in (old_tool, new_tool)
    }
    if args.add_read:
        check(old_tool is None and task.get("model") == "coder" and args.prompt_file,
              "A new read grant requires a tool-free coder and an explicitly reviewed prompt.")
        check(before["tasks"][args.task]["execution"] == "model"
              and (not task_grants or set(task_grants) == {new_tool})
              and task.get("loop", {}).get("maxSteps", 0) >= 2,
              "A newly granted coder needs an authored model loop of at least two steps.")
    else:
        check(isinstance(old_tool, str) and old_tool.partition(".")[2] == tool_name,
              "Use the same tool name when replacing an existing remote grant.")
        check(not (old_tool != new_tool and old_tool in task_grants and new_tool in task_grants),
              "Selected task already grants both source and target tools.")
    already_granted = new_tool in task_grants and (old_tool == new_tool or old_tool not in task_grants)
    if already_granted:
        pinned = new_policy.get("descriptorSha256")
        if pinned is not None:
            check(pinned == receipt["descriptorSha256"], "Existing descriptor pin differs.")
    if args.add_read:
        policy = {"class": "read", "timeoutS": 30}
        source_grant = {"kind": "remote", "authoredClass": "read", "modelFields": None,
                        "fixed": [], "fromInput": [], "fromVars": []}
    else:
        source_grant = task_grants.get(old_tool) or task_grants.get(new_tool)
        check(source_grant and source_grant["kind"] == "remote" and source_grant["authoredClass"] == "read",
              "Select an explicitly authored remote read grant.")
        policy = deepcopy(old_policy or new_policy)
        check(policy.get("class") == "read", "Selected runtime policy is not read.")
        check(policy.get("descriptorSha256", receipt["descriptorSha256"]) == receipt["descriptorSha256"],
              "Existing descriptor pin differs.")
    check(policy.get("descriptorProtocolVersion",receipt["protocolVersion"]) == receipt["protocolVersion"],
          "Reviewed MCP protocol differs from the existing policy.")
    policy["descriptorSha256"] = receipt["descriptorSha256"]
    policy["descriptorProtocolVersion"] = receipt["protocolVersion"]
    check(new_tool not in other_tools or new_policy == policy,
          "The target policy is shared by another task; select a dedicated alias.")
    if old_tool == new_tool:
        check(not new_policy.get("descriptorSha256") or new_policy == policy, "The existing tool pin differs.")
    else:
        check(not new_policy or new_policy == policy, "Target read policy collides with an existing policy.")
    policies[new_tool] = policy

    review = field_review(source_grant, setup_constraints(setup, old_tool or new_tool), desc)
    check(not review["undeclaredSelectedFields"] and not review["unavailableRequiredFields"],
          "Advertised argument fields do not fit the selected task bindings and setup constraints.")
    check(args.add_read or set(review["implicitRequiredModelFields"]) <= set(args.allow_required_model_field),
          "Review newly required model fields explicitly with --allow-required-model-field.")
    servers = mcp.setdefault("servers", [])
    same = [server for server in servers if server["name"] == alias]
    check(len(same) <= 1 and (not same or same[0]["url"] == profile["endpoint"]),
          "Alias already has another endpoint; use a distinct read alias to preserve other tools.")
    check(all(other_policy.get("descriptorProtocolVersion") in (None, receipt["protocolVersion"])
              for declared in policy_sets for name, other_policy in declared.items() if name.startswith(alias + ".")),
          "The alias already pins another MCP protocol; select a dedicated fresh alias.")
    other_sources = {
        source for declared in policy_sets for name, other_policy in declared.items()
        if name in other_tools and (source := serve_source(other_policy)) is not None
    }
    alias_in_use = any(name.startswith(alias + ".") for name in other_tools | other_sources)
    if not same:
        check(alias not in child_connections and not alias_in_use,
              "Bringing an existing alias to the root can enable other tools; select a dedicated fresh alias.")
    if profile["auth"] == "anonymous" and alias_in_use:
        existing_connection = setup.get("connections", {}).get(alias)
        check(same_anonymous_connection(existing_connection, profile["endpoint"]),
              "Anonymous setup would affect another grant on this alias; select a dedicated fresh alias.")
    if not same:
        servers.append({"name": alias, "url": profile["endpoint"]})
    patch_setup(setup, old_tool, new_tool, alias, profile)

    if already_granted:
        if args.prompt_file:
            active = files[archive_path(PurePosixPath(registry_path).parent / archive_path(task["prompt"]))]
            if old_tool == new_tool and new_policy.get("descriptorSha256") is None:
                edit_prompt(files, registry_path, task, alias, alias, tool_name, args.prompt_file)
            else:
                check(active == read_file(args.prompt_file), "Repeat uses a different reviewed prompt.")
    elif args.add_read:
        task["tools"] = [new_tool]
        edit_prompt(files, registry_path, task, None, alias, tool_name, args.prompt_file)
    else:
        task["tools"] = [new_tool if tool == old_tool else tool for tool in task["tools"]]
        bindings = task.get("toolArguments", {})
        if old_tool in bindings:
            set_equal(bindings, new_tool, bindings.pop(old_tool))
        if before["tasks"][args.task]["execution"] == "model":
            edit_prompt(files, registry_path, task, old_tool.partition(".")[0], alias, tool_name, args.prompt_file)

    if old_tool and old_tool != new_tool:
        old_alias = old_tool.partition(".")[0]
        grants = {name for entry in tasks.values() for name in entry.get("tools", [])}
        used_as_source = any(serve_source(policy) == old_tool for declared in policy_sets for policy in declared.values())
        if old_tool not in grants and not used_as_source:
            policies.pop(old_tool, None)
            setup.get("input", {}).get("toolArguments", {}).pop(old_tool, None)
            # Child declarations can still require the original connection.
            remaining = grants | {tool for declared in policy_sets for tool in declared}
            if old_alias not in child_connections and not any(name.startswith(old_alias + ".") for name in remaining):
                mcp["servers"] = [srv for srv in servers if srv["name"] != old_alias]
                setup["connections"].pop(old_alias, None)

    setup_bytes = encoded(setup)
    plan["setup"]["sha256"] = sha(setup_bytes)
    files[setup_path] = setup_bytes
    for path, value in ((plan_path, plan), (registry_path, registry)):
        files[path] = yaml.safe_dump(value, allow_unicode=True, sort_keys=False).encode("utf-8")
    derived = pack_bundle(files, plan_path, registry_path)
    check(len(derived) <= MAX_BUNDLE, "Derived bundle exceeds the native reader bound.")
    output = scratch / "derived.tar"
    write(output, derived)
    after = native(output, args.inspector)
    expected = deepcopy(before)
    tools = expected["tasks"][args.task]["tools"]
    if old_tool != new_tool and old_tool in tools:
        del tools[old_tool]
    tools[new_tool] = source_grant
    check(after == expected, "Native tool requirements changed outside the approved read grant.")
    return derived


def playground_entry(configmap, key, namespace=None):
    check(isinstance(configmap, dict) and configmap.get("apiVersion") == "v1" and configmap.get("kind") == "ConfigMap",
          "Expected a Kubernetes ConfigMap.")
    meta = configmap.get("metadata", {})
    check(meta.get("name") == PLAYGROUND and (namespace is None or meta.get("namespace") == namespace),
          "The snapshot names a different Playground ConfigMap or namespace.")
    data = configmap.get("data", {})
    check(isinstance(data, dict) and key not in configmap.get("binaryData", {}),
          "The selected key already has binary data or invalid data.")
    return meta, data.get(key)


def server_reference(raw):
    check(isinstance(raw, str) and len(raw.encode("utf-8")) <= MAX_JSON, "The Playground key is unavailable.")
    ref = document(raw.encode("utf-8"))
    check(isinstance(ref, dict) and set(ref) == {"url", "description"} and isinstance(ref["description"], str),
          "Expected a Playground MCP server reference with url and description.")
    endpoint(ref["url"])
    return ref


def plan_playground(namespace, key, url, description, remote, snapshot=None, broader=False, replace=False):
    check(matched(NAMESPACE, namespace) and matched(KEY, key), "Use an explicit namespace and case-sensitive ConfigMap key.")
    endpoint(url)
    check(isinstance(description, str) and 0 < len(description.encode("utf-8")) <= 4096
          and bool(description.strip()), "Supply a bounded description.")
    receipt, desc = remote
    reviewed_read(desc)
    check(sha(url.encode("utf-8")) == receipt["endpointSha256"],
          "Playground endpoint differs from the authenticated discovery address.")
    check(receipt["visibleTools"] == 1 or broader,
          "Playground registers every visible tool; use a filtered endpoint or explicitly approve broader scope.")
    ref = {"url": url, "description": description}
    data = {key: encoded(ref).decode("utf-8")}
    if snapshot is None:
        return {"operation": "create", "resource": {
            "apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": PLAYGROUND, "namespace": namespace}, "data": data,
        }}
    meta, previous = playground_entry(snapshot, key, namespace)
    check(isinstance(meta.get("resourceVersion"), str) and meta["resourceVersion"],
          "Use a live resourceVersion for a guarded update.")
    if previous is not None and server_reference(previous) == ref:
        return {"operation": "noop"}
    check(previous is None or replace, "Existing case-sensitive key differs; review a replacement explicitly.")
    return {"operation": "merge-patch", "patch": {"metadata": {"resourceVersion": meta["resourceVersion"]}, "data": data}}


class ExchangeParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs, allow_abbrev=False)

    def error(self, message):
        # argparse diagnostics can echo arbitrary arguments or entire payloads.
        self.exit(2, "Invalid exchange arguments. See exchange.py --help for usage and an example.\n")


def parser():
    cli = ExchangeParser(
        description=__doc__,
        epilog="Example: exchange.py compare --before previous.json --after current.json. "
               "Local files only. Use --inspector to select an existing native bundle reader. "
               "Exit 0 on success, 1 on validation or I/O failure, 2 for invalid usage.",
    )
    with (ROOT / "Cargo.toml").open("rb") as source:
        version = tomllib.load(source)["workspace"]["package"]["version"]
    cli.add_argument("--version", action="version", version=f"%(prog)s {version}")
    commands = cli.add_subparsers(dest="command", required=True)
    to_export = commands.add_parser("export", help="Inspect one bundle grant and optionally attach its reviewed receipt.")
    to_derive = commands.add_parser("derive", help="Write a separate reviewed read-only bundle.")
    for subcommand in (to_export, to_derive):
        subcommand.add_argument("--bundle", required=True, type=Path)
        subcommand.add_argument("--task", required=True)
        subcommand.add_argument("--tool", required=subcommand is to_export)
        subcommand.add_argument("--inspector", type=Path)
        subcommand.add_argument("--discovery", required=subcommand is to_derive, type=Path)
    to_export.add_argument("--output", type=Path)
    to_derive.add_argument("--output", required=True, type=Path)
    to_derive.add_argument("--reviewed-source", type=Path, help="Original reviewed bundle when checking a previously derived result")
    for flag in ("review-read", "add-read"):
        to_derive.add_argument(f"--{flag}", action="store_true")
    for flag in ("profile", "prompt-file", "baseline-discovery"):
        to_derive.add_argument(f"--{flag}", type=Path)
    drift = commands.add_parser("compare", help="Compare two discovery receipts and print JSON.")
    for flag in ("before", "after"):
        drift.add_argument(f"--{flag}", type=Path, required=True)
    playground = commands.add_parser("playground-plan", help="Print a proposed server ConfigMap without applying it.")
    for flag in ("namespace", "key", "endpoint", "description"):
        playground.add_argument(f"--{flag}", required=True)
    playground.add_argument("--discovery", type=Path, required=True)
    playground.add_argument("--current", type=Path)
    playground.add_argument("--allow-broader-scope", action="store_true")
    playground.add_argument("--replace-key", action="store_true")
    read = commands.add_parser("playground-read", help="Read a local ConfigMap file and print a connection profile.")
    read.add_argument("--configmap", type=Path, required=True)
    read.add_argument("--key", required=True)
    read.add_argument("--namespace")
    for subcommand in (to_derive, read):
        subcommand.add_argument("--auth", choices=AUTH_MODES, required=subcommand is read)
        subcommand.add_argument("--issuer")
    to_derive.add_argument("--endpoint")
    to_derive.add_argument("--allow-required-model-field", action="append", default=[])
    return cli


def authored_contract(existing, task, tool, remote):
    inventory, files, manifest, manifest_sha = existing
    plan_path = manifest["entryFlow"]
    plan = yaml.load(files[plan_path], Loader=SourceLoader)
    _, setup = setup_state(files, plan_path, plan)
    contract = portable(inventory, manifest_sha, task, tool, setup, remote)
    pin = plan.get("mcp", {}).get("policies", {}).get(tool, {}).get("descriptorSha256")
    if pin:
        contract["authoredDescriptorSha256"] = pin
        if remote:
            contract["descriptorMatchesPin"] = pin == remote[0]["descriptorSha256"]
    return contract


def dispatch(args):
    if args.command == "compare":
        before = discovery(read_file(args.before, MAX_RECEIPT))
        after = discovery(read_file(args.after, MAX_RECEIPT))
        return encoded(compare(before, after))
    if args.command == "playground-read":
        check(matched(KEY, args.key), "Invalid ConfigMap key.")
        _, raw = playground_entry(document(read_file(args.configmap)), args.key, args.namespace)
        return encoded(connection(server_reference(raw)["url"], args.auth, args.issuer))
    raw = read_file(args.discovery, MAX_RECEIPT) if args.discovery else None
    remote = discovery(raw) if raw is not None else None
    if args.command == "playground-plan":
        snapshot = document(read_file(args.current)) if args.current else None
        return encoded(plan_playground(args.namespace, args.key, args.endpoint, args.description, remote,
                                       snapshot, args.allow_broader_scope, args.replace_key))
    with tempfile.TemporaryDirectory(prefix="trollm-mcp-exchange-") as directory:
        scratch = Path(directory)
        existing = bundle(args.bundle, args.inspector, scratch)
        if args.command == "export":
            return encoded(authored_contract(existing, args.task, args.tool, remote))
        if args.profile:
            check(not any((args.endpoint, args.auth, args.issuer)), "Use a connection profile or explicit connection flags.")
            explicit = document(read_file(args.profile))
            profile = connection(explicit.get("endpoint"), explicit.get("auth"), explicit.get("issuerUrl"))
            check(profile == explicit, "Unsupported connection profile fields.")
        else:
            profile = connection(args.endpoint, args.auth, args.issuer)
        review = document(raw)
        if review.get("format") != MANIFEST:
            check(args.reviewed_source is None, "An original reviewed source applies only to a portable review.")
            return derive(args, existing, remote, profile, scratch)
        check(args.tool == review.get("tool") and args.task == review.get("task") and not args.add_read,
              "The selected task and original tool must match the portable review.")
        source = existing
        repeat = existing[3] != review.get("bundleManifestSha256")
        if repeat:
            check(args.reviewed_source, "Bundle differs from the reviewed source; provide its original to verify an already derived result.")
            originals = scratch / "reviewed-source"
            originals.mkdir()
            source = bundle(args.reviewed_source, args.inspector, originals)
        check(authored_contract(source, args.task, args.tool, remote) == review,
              "Original bundle, field ownership or setup differs from its portable review.")
        result = derive(args, source, remote, profile, scratch)
        if repeat:
            check(result == read_file(scratch / "input.tar", MAX_BUNDLE),
                  "Bundle differs from the exact result derived from the original portable review.")
        return result


def main():
    cli = parser()
    args = cli.parse_args()
    try:
        if args.command == "derive":
            check(args.bundle.resolve() != args.output.resolve(), "Derived output must be a different archive path.")
        write(getattr(args, "output", None), dispatch(args))
    except ExchangeError as exc:
        cli.exit(1, f"{exc}\n")
    except (AttributeError, KeyError, OSError, ValueError, RuntimeError, TypeError, RecursionError,
            tarfile.TarError, yaml.YAMLError, subprocess.SubprocessError):
        cli.exit(1, "Could not read, validate or write the selected MCP exchange inputs.\n")


if __name__ == "__main__":
    main()
