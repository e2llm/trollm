#!/usr/bin/env python3
"""Build the portable editor and stage the pinned, on-demand Perfetto UI."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import tomllib
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[4]
WEB = ROOT / "apps/flow-review/web"
sys.path.insert(0, str(ROOT / "scripts"))
from android.make_apk_notices import license_files, rust_toolchain_notices

PERFETTO = "https://github.com/google/perfetto/releases/download/v59.1/perfetto-ui.zip"
DIGEST = "df4433f5d8d98d2c490249870944c819ff85206f61e55e5983bbcc2338c83904"
NOTICE = "9b569417be9f195f8ffa709a23836c4e0f880b2752b09653baa8a98d3b02db3a"
TARGET = "wasm32-unknown-unknown"


def download():
    for attempt in range(3):
        try:
            with urllib.request.urlopen(PERFETTO, timeout=90) as response:
                return response.read(17229697)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def without_trace_cache(data):
    # In v59.1 localOnly stops sharing but the buffer and file readers can
    # still store a copy for seven days. Leave the viewer's recent list empty.
    start = data.index(b"//#region ../../ui/src/core/cache_manager.ts")
    end = data.index(b"//#endregion", start)
    hooks = (b"cacheTrace", b"tryGetTrace", b"getRecentCachedTraces", b"deleteCachedTrace")
    if not all(b"async function " + hook + b"(" in data[start:end] for hook in hooks):
        raise ValueError("Unexpected Perfetto trace cache interface")
    return data[:start] + b"""// Modified by trollm. Keep traces in memory only.
    async function cacheTrace() { return false; }
    async function tryGetTrace() { return undefined; }
    async function getRecentCachedTraces() { return []; }
    async function deleteCachedTrace() { return false; }
    """ + data[end + len(b"//#endregion"):]


def open_trollm_groups(data):
    """Expand this exporter's groups once in the pinned viewer's ready hook."""
    hook = b"const rootLevelChildren = trace.defaultWorkspace.children;"
    if data.count(hook) != 1:
        raise ValueError("Unexpected Perfetto global group initialization")
    # Leave other recordings, custom workspaces and later user toggles alone.
    # Use the workspace tree so this runs once at trace readiness and
    # does not depend on icon names, screen size or the virtualized rows.
    return data.replace(hook, hook + b"""
                // Modified by trollm. Show the run and each worker on first open.
                const runs = rootLevelChildren.filter((track) => track.name.startsWith("trollm run "));
                if (runs.length) {
                    for (const track of rootLevelChildren) {
                        if (track.name === "System") track.expand();
                    }
                    for (const run of runs) {
                        run.expand();
                        for (const worker of run.children) worker.expand();
                    }
                }""")


def local_loader(data, script):
    # Embedded viewers cannot assume third-party storage is available. Keep
    # SQL history and UI state in their own document, including on Android.
    # Install before the loader accesses preferences. A standalone viewer can
    # still keep its settings when the browser permits it.
    script = b"""'use strict';
function useEphemeralStorage() {
  if (self !== top || location.origin === 'https://trace.trollm.invalid') return true;
  try { return !window.localStorage || !window.sessionStorage; }
  catch { return true; }
}
if (useEphemeralStorage()) {
  for (const property of ['localStorage', 'sessionStorage']) {
    const values = new Map();
    Object.defineProperty(window, property, {value: Object.freeze({
      get length() { return values.size; },
      getItem(key) { return values.get(String(key)) ?? null; },
      setItem(key, value) { values.set(String(key), String(value)); },
      removeItem(key) { values.delete(String(key)); },
      key(index) { return Array.from(values.keys())[index] ?? null; },
      clear() { values.clear(); }
    })});
  }
  // The Android emulator shell can request Perfetto's own Canvas 2D
  // renderer. Keep this preference local to that one embedded document.
  if (location.origin === 'https://trace.trollm.invalid' &&
      window.frameElement?.dataset.renderer === 'canvas2d') {
    window.localStorage.setItem('perfettoFeatureFlags', JSON.stringify({webglRendering: 'OVERRIDE_FALSE'}));
  }
}
""" + script
    # The upstream error page prints localStorage and offers to clear all
    # data for the origin, including unrelated apps hosted on the same site.
    start = script.index(b"const storageJson = JSON.stringify(window.localStorage);")
    end = script.index(b"// If the frontend doesn't come up", start)
    script = (script[:start] + b"// Modified by trollm. Leave site storage alone.\n"
              + b"        clearTimeout(errTimerId);\n      }\n      " + script[end:])
    start = data.index(b"<pre>", data.index(b'<div id="app_load_failure">'))
    end = data.index(b"</pre>", start)
    data = (data[:start] + b"<pre><span>Perfetto could not load</span>\n\n"
            + b"Check your connection and reopen the file.\n"
            + b"Your saved trace is unchanged.\n<div id=app_load_failure_err></div>\n" + data[end:])
    # Chrome's address bar can leave the embedded viewer only 240 CSS
    # pixels in landscape. Keep the main time axis and the tracks usable.
    # Standalone Perfetto windows retain their full controls at any size.
    script += b'\nif (self !== top) document.documentElement.classList.add("trollm-embedded");\n'
    data = data.replace(b"</head>", b"""<style>
    @media (max-height: 340px) {
      .trollm-embedded .pf-timeline-page__overview { display: none; }
    }
    @media (max-height: 260px) {
      .trollm-embedded .pf-statusbar { display: none; }
    }
  </style></head>""", 1)
    return data, script


def viewer(archive):
    if hashlib.sha256(archive).hexdigest() != DIGEST:
        raise ValueError("Wrong Perfetto UI archive SHA-256")
    with zipfile.ZipFile(io.BytesIO(archive)) as package:
        frontend = None
        for name in sorted(package.namelist()):
            if name.startswith("service_worker.") or name.endswith("/"):
                continue
            data = package.read(name)
            if name.endswith("/frontend_bundle.js"):
                # The pinned viewer attempts a Google-internal extension script
                # at startup, even when embedded. Keep the empty local defaults.
                start = data.index(b'var SCRIPT_LOAD_TIMEOUT_MS = 5e3;\n\tvar SCRIPT_URL = "https://storage.cloud.google.com/perfetto-ui-internal/')
                globals_start = data.index(b"function loadLegacyUserscript() {", start)
                loader = data.index(b"const scriptLoaded = defer();", globals_start)
                end = data.index(b"return scriptLoaded;", loader) + len(b"return scriptLoaded;")
                data = (data[:start] + b"// Modified by trollm. Omit the Google-internal userscript.\n\t"
                        + data[globals_start:loader] + b"return Promise.resolve(globals);" + data[end:])
                # Always use the packaged Trace Processor. Avoid even a blocked
                # request to a local RPC server when starting the embedded UI.
                probe = b"checkHttpRpcConnection().then(() => {"
                if data.count(probe) != 1:
                    raise ValueError("Unexpected Perfetto RPC bootstrap")
                data = data.replace(probe, b"Promise.resolve().then(() => {")
                # Keep the upstream password field, without a token-shaped example.
                example = b'placeholder: "github_pat_' + b'x' * 36 + b'"'
                if data.count(example) != 1:
                    raise ValueError("Unexpected Perfetto token placeholder")
                data = data.replace(example, b'placeholder: "GitHub access token"')
                data = without_trace_cache(data)
                data = open_trollm_groups(data)
                frontend = "sha256-" + base64.b64encode(hashlib.sha256(data).digest()).decode()
            if name.endswith("/manifest.json"):
                if not frontend:
                    raise ValueError("Missing Perfetto frontend")
                manifest = json.loads(data)
                manifest["resources"]["frontend_bundle.js"] = frontend
                data = json.dumps(manifest, indent=2).encode()
            if name.endswith("index.html"):
                # Keep the bootstrap separate so inline scripts can stay blocked.
                prefix = name.removesuffix("index.html")
                pattern = rb'<script type="text/javascript">(.*?)</script>'
                script, = re.findall(pattern, data, flags=re.S)
                data, script = local_loader(data, script)
                yield "perfetto/" + prefix + "loader.js", script
                policy = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
                          "worker-src 'self' blob:; img-src 'self' data: blob:; "
                          "style-src 'self' 'unsafe-inline'; connect-src 'self' blob:; "
                          "object-src 'none'; base-uri 'none'; form-action 'none'")
                data = re.sub(pattern, b'<script src="loader.js"></script>', data, flags=re.S)
                data = data.replace(b'<head>', ('<head><!-- Modified by trollm to load local assets only. -->'
                                                '<meta http-equiv="Content-Security-Policy" '
                                                'content="' + policy + '">').encode())
            yield "perfetto/" + name, data
    notice = (ROOT / "licenses/upstream/perfetto-v59.1-LICENSE.txt").read_bytes()
    if hashlib.sha256(notice).hexdigest() != NOTICE:
        raise ValueError("Perfetto LICENSE changed")
    yield "perfetto/LICENSE.txt", notice


def editor_build(sysroot):
    # Rust embeds source locations in panic messages even in release Wasm.
    # Use stable labels for the checkout and the local toolchain/cache.
    env = os.environ.copy()
    paths = {}
    for directory, label in [
        (ROOT, "trollm"),
        (env.get("CARGO_HOME", Path.home() / ".cargo"), "cargo"),
        (env.get("CARGO_TARGET_DIR", "target"), "target"),
        (sysroot, "rust"),
    ]:
        path = ROOT / directory
        for base in (path, path.resolve()):
            if base != base.parent:
                paths[str(base)] = label
    # rustc uses the last matching prefix. CI can put Cargo inside the checkout.
    flags = env.get("CARGO_ENCODED_RUSTFLAGS")
    options = flags.split("\x1f") if flags else shlex.split(env.get("RUSTFLAGS", ""))
    options.extend(f"--remap-path-prefix={p}={paths[p]}" for p in sorted(paths, key=len))
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(options)
    return env, paths


def check_editor_paths(wasm, paths):
    for path in paths:
        prefix = os.fsencode(path + os.sep)
        # The container builds in /src. A remapped path such as
        # cargo/registry/src/.../serde/src/lib.rs contains that substring
        # twice, but neither occurrence starts an absolute source path.
        if re.search(rb"(?<![a-zA-Z0-9_.+-])" + re.escape(prefix), wasm):
            raise ValueError("Local build path in editor Wasm")


def editor():
    sysroot = Path(subprocess.check_output(["rustc", "--print", "sysroot"], cwd=ROOT, text=True).strip())
    env, paths = editor_build(sysroot)
    command = ["cargo", "build", "-p", "trollm-flow", "--lib", "--target", TARGET,
               "--locked", "--release", "--message-format=json-render-diagnostics"]
    result = subprocess.check_output(command, cwd=ROOT, env=env)
    notices = [(ROOT / "LICENSE").read_bytes()]
    manifests = set()
    module = None
    for line in result.splitlines():
        message = json.loads(line)
        if message["reason"] != "compiler-artifact":
            continue
        if message["target"]["name"] == "trollm_flow":
            module, = [Path(p) for p in message["filenames"] if p.endswith(".wasm")]
        else:
            manifests.add(Path(message["manifest_path"]))
    if not module or not manifests:
        raise ValueError("Cargo produced no editor or dependency information")
    for path in sorted(manifests, key=lambda p: p.parent.name):
        pkg = tomllib.loads(path.read_text())["package"]
        notices.append(f'{pkg["name"]} {pkg["version"]}'.encode())
        files = license_files(path.parent)
        if not files:
            raise ValueError("Missing license for " + pkg["name"])
        notices.extend(p.read_bytes() for p in files)
    notices.extend(data for _, data in rust_toolchain_notices(sysroot))
    wasm = module.read_bytes()
    check_editor_paths(wasm, paths)
    yield "editor/trollm-flow.wasm", wasm
    yield "editor/LICENSE.txt", b"\n\n".join(notices)
    yield "editor/text-summary.tar", (ROOT / "apps/android/app/src/main/assets/flows/text-summary.tar").read_bytes()


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--archive", type=Path, help="Cached official perfetto-ui.zip")
    cli.add_argument("--out", type=Path, default=WEB / "node_modules/.cache/trollm-editor")
    args = cli.parse_args()
    receipt = {}
    for source in [editor(), viewer(args.archive.read_bytes() if args.archive else download())]:
        for name, data in source:
            dest = args.out / name
            if not dest.resolve().is_relative_to(args.out.resolve()) or name in receipt:
                raise ValueError("Invalid browser asset path")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            receipt[name] = hashlib.sha256(data).hexdigest()
    (args.out / "receipt.json").write_text(json.dumps(receipt, sort_keys=True) + "\n")
    print(f'Staged {len(receipt)} editor and viewer assets.')


if __name__ == "__main__":
    main()
