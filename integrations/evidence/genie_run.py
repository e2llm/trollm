#!/usr/bin/env python3
"""Run one profile on an explicitly selected, already provisioned Android device."""

import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import shlex
import subprocess
import uuid

import genie_profile
import protocol

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", re.ASCII)
REMOTE = re.compile(r"/data/local/tmp/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*", re.ASCII)
PROPERTIES = {"manufacturer": "ro.product.manufacturer", "model": "ro.product.model",
              "soc": "ro.soc.model", "firmware": "ro.build.fingerprint",
              "androidSdk": "ro.build.version.sdk", "abi": "ro.product.cpu.abi"}


def run(args):
    root = args.staged_directory
    protocol.require(REMOTE.fullmatch(root) and not {".", ".."}.intersection(root.split("/")),
                     "Expected a dedicated staged directory under /data/local/tmp.")
    protocol.require(all(NAME.fullmatch(name) for name in (args.config, args.prompt, args.compiled_model))
                     and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", args.serial), "Invalid staged filename or serial.")
    protocol.require(5 <= args.timeout <= 900, "Profile timeout must be between 5 and 900 seconds.")
    protocol.require(not args.output.exists(), "Output directory already exists.")
    adb = [args.adb, "-s", args.serial]

    def device(command, timeout=15, stdout=subprocess.PIPE):
        return subprocess.run(adb + ["exec-out", command], check=True, timeout=timeout,
                              stdout=stdout, stderr=subprocess.DEVNULL).stdout

    paths = {
        "config": args.config, "prompt": args.prompt, "compiledModel": args.compiled_model,
        "runner": "genie-t2t-run", "genieLibrary": "libGenie.so", "htpLibrary": "libQnnHtp.so",
    }
    local = {key: args.local_directory / name for key, name in paths.items()}
    provenance = {
        "format": "trollm.genie-profile-provenance.v1",
        "runtime": {"qairtVersion": args.qairt_version, "backend": "QnnHtp"},
        "device": {key: device(f"getprop {name}").decode("utf-8").strip() for key, name in PROPERTIES.items()},
        "model": {"name": args.model_name, "revision": args.model_revision, "precision": args.precision},
        "run": {"loadState": args.load_state,
                "captureTimestampUtc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
        "sha256": {},
    }
    provenance["device"]["androidSdk"] = int(provenance["device"]["androidSdk"])
    for key, path in local.items():
        local_sha = genie_profile.file_hash(path, genie_profile.DIGESTS[key])
        remote = shlex.quote(root + "/" + paths[key])
        device_sha = device(f"sha256sum {remote}", args.timeout).decode("ascii").split()[0]
        protocol.require(device_sha == local_sha, f"Staged {key} bytes differ from the local participant.")
        provenance["sha256"][key] = local_sha

    config = protocol.document(genie_profile.read(local["config"], genie_profile.LIMIT))
    dialog = config["dialog"]
    engine = dialog["engine"]
    protocol.require(engine["backend"]["type"] == "QnnHtp"
                     and engine["model"]["binary"]["ctx-bins"] == [args.compiled_model],
                     "This runner supports one directly pinned QNN HTP context binary.")
    # Reject incomplete provenance before invoking the vendor executable.
    provenance["sha256"]["profile"] = "0" * 64
    genie_profile.parse_provenance(provenance)
    temporary = ".trollm-genie-profile-" + uuid.uuid4().hex + ".json"
    remote_profile = shlex.quote(root + "/" + temporary)
    try:
        command = (f"cd {shlex.quote(root)} && test ! -e {shlex.quote(temporary)} && "
                   "export LD_LIBRARY_PATH=. ADSP_LIBRARY_PATH=. && "
                   f"./genie-t2t-run -c {shlex.quote(args.config)} --prompt_file {shlex.quote(args.prompt)} "
                   f"--profile {shlex.quote(temporary)}")
        device(command, args.timeout, stdout=subprocess.DEVNULL)
        raw = device(f"head -c {genie_profile.LIMIT + 1} {remote_profile}")
        protocol.require(0 < len(raw) <= genie_profile.LIMIT, "Observed profile exceeds its bound.")
    finally:
        # Remove only this invocation's unique scratch filename.
        try:
            device(f"rm -f {remote_profile}", 10)
        except (OSError, subprocess.SubprocessError):
            pass

    provenance["sha256"]["profile"] = hashlib.sha256(raw).hexdigest()
    observed = {
        "format": "trollm.genie-device-profile.v1",
        "source": "operator-attested-physical-device",
        "computeEvidence": "profile-and-config-bound; hardware residency requires independent backend evidence",
        "contextTokens": dialog["context"]["size"],
        "provenance": provenance,
        "observed": genie_profile.parse_genie(protocol.document(raw)),
    }
    genie_profile.verify_normalized(observed)
    args.output.mkdir(mode=0o700)
    (args.output / "original-profile.json").write_bytes(raw)
    (args.output / "verified-profile.json").write_bytes(protocol.canonical(observed) + b"\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--serial", required=True)
    parser.add_argument("--staged-directory", required=True)
    parser.add_argument("--local-directory", type=Path, required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--compiled-model", required=True)
    parser.add_argument("--qairt-version", required=True)
    parser.add_argument("--model-name", required=True)
    parser.add_argument("--model-revision", required=True)
    parser.add_argument("--precision", required=True)
    parser.add_argument("--load-state", choices=("cold", "warm", "unknown"), default="unknown")
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        run(args)
    except protocol.EvidenceError as error:
        parser.exit(1, f"Genie device profile refused: {error}\n")
    except (OSError, KeyError, IndexError, ValueError, subprocess.SubprocessError):
        parser.exit(1, "Genie device profile failed. Check the selected device and staged bundle.\n")


if __name__ == "__main__":
    main()
