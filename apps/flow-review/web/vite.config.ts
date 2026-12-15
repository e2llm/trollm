import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig, type Plugin } from "vite";
import { bundleInventoryPlugin } from "./scripts/bundle-inventory.mjs";

const assets = resolve("node_modules/.cache/trollm-editor");
function offlineFiles(): Plugin {
  return {
    name: "trollm-offline-files",
    apply: "build",
    enforce: "post",
    generateBundle(_options, bundle) {
      const files = Object.keys(bundle).sort();
      const loader = readFileSync("scripts/offline.js", "utf8");
      const hash = createHash("sha256").update(loader);
      for (const name of files) {
        const part = bundle[name];
        hash
          .update(name)
          .update(part.type === "chunk" ? part.code : part.source);
      }
      const editor = [
        "index.html",
        "editor/text-summary.tar",
        "editor/trollm-flow.wasm",
        ...files.filter((f) => f.startsWith("assets/")),
      ];
      const viewer = files.filter((f) => f.startsWith("perfetto/"));
      const source =
        "const EDITOR_BUILD=" +
        JSON.stringify(hash.digest("hex")) +
        ", EDITOR_FILES=" +
        JSON.stringify(editor) +
        ", VIEWER_FILES=" +
        JSON.stringify(viewer) +
        ";\n" +
        loader;
      this.emitFile({ type: "asset", fileName: "offline.js", source });
    },
  };
}

function editorAssets(): Plugin {
  return {
    name: "trollm-editor-assets",
    apply: "build",
    generateBundle() {
      const files = JSON.parse(
        readFileSync(resolve(assets, "receipt.json"), "utf8"),
      );
      for (const [fileName, digest] of Object.entries(files)) {
        if (!/^(editor|perfetto)\//.test(fileName) || fileName.includes(".."))
          throw new Error("Unsafe asset path");
        const source = readFileSync(resolve(assets, fileName));
        if (createHash("sha256").update(source).digest("hex") !== digest)
          throw new Error("Editor asset changed");
        this.emitFile({ type: "asset", fileName, source });
      }
    },
  };
}

export default defineConfig({
  base: "./",
  publicDir: assets,
  plugins: [editorAssets(), offlineFiles(), bundleInventoryPlugin()],
  server: { proxy: { "/api": "http://127.0.0.1:8080" } },
  build: { copyPublicDir: false, chunkSizeWarningLimit: 700 },
});
