#!/usr/bin/env python3
"""Stage the reviewed editor distribution and verify its exact APK/AAB payload."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import tomllib
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "apps/flow-review/web"
SHELL = ROOT / "apps/android/app/src/main/assets/embedded/trace-shell"
MAX_BYTES = 96 * 1024 * 1024
REQUIRED = {
    "index.html", "offline.js", "third-party-notices.txt",
    "editor/trollm-flow.wasm", "editor/text-summary.tar", "editor/LICENSE.txt",
    "perfetto/index.html", "perfetto/loader.js", "perfetto/LICENSE.txt",
}
ALLOWED = re.compile(
    r"(?:assets/[A-Za-z0-9_-][A-Za-z0-9._-]*\.(?:js|css|webp)|"
    r"perfetto/v[0-9][A-Za-z0-9.-]+/(?:[a-zA-Z0-9_-]+/)*"
    r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(?:css|html|js|json|md|png|wasm|woff2))"
)


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def regular(root, relative):
    path = root / relative
    if path.is_symlink() or not path.is_file() or path.resolve() != root.resolve() / relative:
        raise ValueError(f"Expected an ordinary embedded asset: {relative}")
    return path


def payload(dist):
    inventory = regular(dist, "bundle-inventory.json")
    info = json.loads(inventory.read_bytes())
    if (info["schema"] != "trollm.web-bundle-inventory.v2"
            or info["lockSha256"] != digest(WEB / "package-lock.json")
            or info["policySha256"] != digest(WEB / "scripts/audit-policy.json")):
        raise ValueError("Rebuild the browser bundle with the current lock and audit policy")
    seen, files, size = set(), {}, 0
    for entry in info["files"]:
        name = entry["path"]
        if name in seen:
            raise ValueError("Duplicate embedded asset")
        seen.add(name)
        if name == "audit-prebuild.json":
            continue
        if name not in REQUIRED and ALLOWED.fullmatch(name) is None:
            raise ValueError(f"Unexpected embedded asset {name}")
        path = regular(dist, name)
        size += path.stat().st_size
        if size > MAX_BYTES or not path.stat().st_size or digest(path) != entry["sha256"]:
            raise ValueError(f"Invalid embedded asset {name}")
        target = name if name.startswith("perfetto/") else "editor/" + name
        files[target] = path
    if not (REQUIRED <= seen and any(p.startswith("assets/index-") and p.endswith(".js") for p in seen)
            and any(p.startswith("assets/flow.worker-") and p.endswith(".js") for p in seen)
            and all(any(p.endswith("/" + leaf) for p in seen)
                    for leaf in ("frontend_bundle.js", "trace_processor.wasm", "trace_processor_memory64.wasm"))):
        raise ValueError("Incomplete Flow Editor or Perfetto distribution")
    if digest(files["editor/editor/text-summary.tar"]) != digest(
        ROOT / "apps/android/app/src/main/assets/flows/text-summary.tar"
    ):
        raise ValueError("The bundled starter differs from the Android starter")
    return files


def inventory(files):
    app_version = tomllib.loads((ROOT / "Cargo.toml").read_text())["workspace"]["package"]["version"]
    rows = [{"path": name, "bytes": file.stat().st_size, "sha256": digest(file)}
            for name, file in sorted(files.items())]
    editor_hash = hashlib.sha256(b"trollm.android-embedded-editor.v1\0")
    perfetto = set()
    for row in rows:
        if row["path"].startswith("editor/"):
            editor_hash.update(f'{row["path"]}\t{row["bytes"]}\t{row["sha256"]}\n'.encode())
        elif row["path"].startswith("perfetto/v"):
            perfetto.add(row["path"].split("/")[1])
    if len(perfetto) != 1:
        raise ValueError("Expected exactly one pinned Perfetto build")
    return (json.dumps({"format": 1, "version": app_version, "files": rows,
                        "editorRevision": editor_hash.hexdigest(), "perfettoRevision": perfetto.pop()},
                       sort_keys=True, separators=(",", ":")) + "\n").encode()


def stage(dist, dest):
    if not (dist / "bundle-inventory.json").exists():
        raise ValueError("Build apps/flow-review/web first. See apps/android/README.md")
    files = payload(dist)
    if dest.is_symlink() or dest.name != "embedded":
        raise ValueError("Expected an embedded output directory")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        out = Path(tmp) / "embedded"
        for name, source in files.items():
            current = out / name
            current.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, current)
        (out / "inventory.json").write_bytes(inventory(files))
        if dest.exists():
            shutil.rmtree(dest)
        out.rename(dest)
    return len(files)


def verify_package(package, dist, *, bundle=False):
    files = payload(dist)
    expected = {name: (path.stat().st_size, digest(path)) for name, path in files.items()}
    manifest = inventory(files)
    expected["inventory.json"] = (len(manifest), hashlib.sha256(manifest).hexdigest())
    for source in SHELL.rglob("*"):
        if source.is_file():
            name = source.relative_to(SHELL).as_posix()
            path = regular(SHELL, name)
            expected["trace-shell/" + name] = (path.stat().st_size, digest(path))
    if not any(n.startswith("trace-shell/") and n.endswith(".html") for n in expected):
        raise ValueError("Missing native trace shell")
    prefix = ("base/" if bundle else "") + "assets/embedded/"
    with ZipFile(package) as archive:
        for info in archive.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            name = info.filename[len(prefix):]
            record = expected.pop(name, None)
            if record is None or info.file_size != record[0]:
                raise ValueError(f"Unexpected or altered embedded asset {name}")
            with archive.open(info) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != record[1]:
                    raise ValueError(f"Changed embedded asset {name}")
    if expected:
        raise ValueError("Missing embedded assets: " + ", ".join(sorted(expected)[:3]))
    return len(files)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, default=WEB / "dist")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--stage", type=Path)
    action.add_argument("--apk", type=Path)
    action.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    if args.stage:
        count = stage(args.dist, args.stage)
    else:
        count = verify_package(args.apk or args.bundle, args.dist, bundle=bool(args.bundle))
    print(f"Verified {count} browser assets for Android")
