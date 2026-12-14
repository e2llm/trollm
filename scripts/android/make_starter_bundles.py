"""Reproduce bundled starters from their portable checked-in sources."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import tarfile

import yaml
from bundle_paths import archive_path, read_bundle_files, registry_prompt_paths

REPO = Path(__file__).resolve().parents[2]
SOURCE = REPO / "flows/starters/text-summary"
ASSET = REPO / "apps/android/app/src/main/assets/flows/text-summary.tar"
FILES = ("text-summary.flow.yaml", "text-summary.tasks.yaml", "setup.json", "prompts/minimal-summary.md")
BROWSER_SOURCE = REPO / "flows/starters/browser-summary"
BROWSER_ASSET = ASSET.with_name("browser-summary.tar")
BROWSER_FILES = ("browser-summary.flow.yaml", "browser-summary.tasks.yaml", "setup.json",
                 "prompts/open-page.md", "prompts/read-page.md", "prompts/summarize-page.md")
CHECK_TOTAL_SOURCE = REPO / "flows/starters/check-total"
CHECK_TOTAL_ASSET = ASSET.with_name("check-total.tar")
CHECK_TOTAL_FILES = ("check-total.flow.yaml", "check-total.tasks.yaml", "setup.json",
                     "prompts/sum.md", "prompts/advise.md", "prompts/report.md")
MODEL_CHECK_SOURCE = REPO / "flows/diagnostics/hardware-model-check"
MODEL_CHECK_ASSET = MODEL_CHECK_SOURCE / "hardware-model-check.tar"
STARTERS = {"text-summary": (SOURCE, ASSET, FILES),
            "browser-summary": (BROWSER_SOURCE, BROWSER_ASSET, BROWSER_FILES),
            "check-total": (CHECK_TOTAL_SOURCE, CHECK_TOTAL_ASSET, CHECK_TOTAL_FILES)}


def build_bundle(source=SOURCE, *, starter="text-summary"):
    names = STARTERS[starter][2]
    if source == SOURCE and starter != "text-summary":
        source = STARTERS[starter][0]
    # Keep source bytes unchanged, but select prompt payloads from actual model
    # tasks. Explicit direct tasks need no placeholder prompt file.
    files = read_bundle_files(source, [name for name in names
                                      if not archive_path(name).startswith("prompts/")])
    registry_path = f"{starter}.tasks.yaml"
    registry = yaml.safe_load(files[registry_path])
    prompts = registry_prompt_paths(registry, registry_path)
    if set(prompts) & set(files):
        raise ValueError("Prompt path collides with a bundle source file")
    files.update(read_bundle_files(source, prompts))
    flow = yaml.safe_load(files[f"{starter}.flow.yaml"])
    pin = flow["setup"]
    if pin["path"] != "setup.json" or pin["sha256"] != hashlib.sha256(files["setup.json"]).hexdigest():
        raise ValueError("Setup changed: update the checked-in root flow's setup SHA-256 pin.")
    return encode_bundle(files, f"{starter}.flow.yaml", registry_path)


def build_hardware_model_check():
    name = "hardware-model-check"
    plan_name, registry_name = f"{name}.flow.yaml", f"{name}.tasks.yaml"
    files = read_bundle_files(MODEL_CHECK_SOURCE, [plan_name, registry_name, "setup.json"])
    pin = yaml.safe_load(files[plan_name])["setup"]
    if pin != {"path": "setup.json", "sha256": hashlib.sha256(files["setup.json"]).hexdigest()}:
        raise ValueError("Hardware model check setup differs from its flow pin")
    setup = json.loads(files["setup.json"])
    references = read_bundle_files(MODEL_CHECK_SOURCE, ["references.json"])["references.json"]
    if setup["diagnosticEvaluation"]["casePackSha256"] != hashlib.sha256(references).hexdigest():
        raise ValueError("Hardware model check references differ from its setup pin")
    prompts = registry_prompt_paths(yaml.safe_load(files[registry_name]), registry_name)
    if set(prompts) & set(files) or "references.json" in prompts:
        raise ValueError("Hardware model check prompts must be separate from the reference answers")
    files.update(read_bundle_files(MODEL_CHECK_SOURCE, prompts))
    return encode_bundle(files, plan_name, registry_name)


def build_attachment_example():
    name = "shared-file-inspection"
    source = REPO / "flows/diagnostics" / name
    plan_name, registry_name = f"{name}.flow.yaml", f"{name}.tasks.yaml"
    files = read_bundle_files(source, [plan_name, registry_name, "setup.json"])
    pin = yaml.safe_load(files[plan_name])["setup"]
    if pin != {"path": "setup.json", "sha256": hashlib.sha256(files["setup.json"]).hexdigest()}:
        raise ValueError("Attachment example setup differs from its flow pin")
    return encode_bundle(files, plan_name, registry_name)


def build_bitnet_pilot():
    name = "bitnet-reasoning"
    plan_name, registry_name = f"{name}.flow.yaml", f"{name}.tasks.yaml"
    examples, tasks = REPO / "flows/examples", REPO / "flows/tasks"
    files = read_bundle_files(examples, [plan_name])
    pin = yaml.safe_load(files[plan_name])["setup"]
    files.update(read_bundle_files(examples, [pin["path"]]))
    if hashlib.sha256(files[pin["path"]]).hexdigest() != pin["sha256"]:
        raise ValueError("BitNet setup differs from its flow pin")
    files.update(read_bundle_files(tasks, [registry_name]))
    prompts = registry_prompt_paths(yaml.safe_load(files[registry_name]), registry_name)
    if set(prompts) & set(files):
        raise ValueError("Prompt path collides with a bundle source file")
    files.update(read_bundle_files(tasks, prompts))
    return encode_bundle(files, plan_name, registry_name)


def encode_bundle(files, entry_flow, registry_path):
    manifest = {
        "format": "trollm.flow-bundle.v1", "entryFlow": entry_flow,
        "taskRegistry": registry_path,
        "files": [{"path": path, "sha256": hashlib.sha256(data).hexdigest()}
                  for path, data in sorted(files.items())],
    }
    files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for path, data in sorted(files.items()):
            member = tarfile.TarInfo(path)
            member.size, member.mode = len(data), 0o644
            archive.addfile(member, io.BytesIO(data))
    return output.getvalue()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--starter", choices=STARTERS)
    group.add_argument("--bitnet-pilot", action="store_true", help="Build the optional BitNet example into --output.")
    group.add_argument("--attachment-example", action="store_true", help="Build the importable file inspection example into --output.")
    group.add_argument("--hardware-model-check", action="store_true", help="Build the embedded diagnostic workload.")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", action="store_true", help="Check an existing asset without writing it.")
    args = parser.parse_args(argv)
    if args.bitnet_pilot:
        if not args.output:
            parser.error("--bitnet-pilot requires an explicit --output")
        bundles = [(args.output, build_bitnet_pilot())]
    elif args.attachment_example:
        if not args.output:
            parser.error("--attachment-example requires an explicit --output")
        bundles = [(args.output, build_attachment_example())]
    elif args.hardware_model_check:
        bundles = [(args.output or MODEL_CHECK_ASSET, build_hardware_model_check())]
    else:
        # An explicit output retains the original single text-starter CLI behavior.
        selected = [args.starter or "text-summary"] if args.starter or args.output else STARTERS
        bundles = [(args.output or STARTERS[name][1], build_bundle(starter=name)) for name in selected]
        if not args.starter and not args.output:
            bundles.append((MODEL_CHECK_ASSET, build_hardware_model_check()))
            bundles.append((REPO / "examples/bitnet-reasoning.tar", build_bitnet_pilot()))
    for output, data in bundles:
        if args.check:
            if not output.is_file() or output.read_bytes() != data:
                parser.error("Bundle asset differs from source; regenerate it with this script.")
        else:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
