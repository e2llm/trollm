import type { Inspection } from "./model";

export interface ModelPin {
  label: string;
  engine: string;
  sha256: string;
  ctx: number;
  sizeBytes: number;
  url: string;
}
export interface Settings {
  title: string;
  description: string;
  label: string;
  placeholder: string;
  before: string;
  after: string;
  model: string;
  ctx: number;
  temperature: number;
  topP: number;
  maxOutputTokens: number;
  generationTimeoutS: number | null;
  timeoutS: number;
  maxTokensTotal: number;
}
export interface FlowDocument {
  id: string;
  personal: boolean;
  version: number;
  revision: string;
  settings: Settings;
  step: string;
  slot: string;
  shareLimit: number | null;
}
export interface Opened {
  document: FlowDocument;
  catalogue: ModelPin[];
}
export interface Saved {
  document: FlowDocument;
  archive: string;
}
let worker: Worker | undefined;
let serial = 0;
const running = new Map<
  number,
  {
    accept: (reply: unknown) => void;
    fail: (error: Error) => void;
    timer: number;
  }
>();
function failed() {
  worker?.terminate();
  worker = undefined;
  for (const call of running.values()) {
    clearTimeout(call.timer);
    call.fail(
      new Error(
        "Local validation stopped. Try a smaller file or use the self-hosted reviewer.",
      ),
    );
  }
  running.clear();
}

export function call<T>(request: unknown): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    if (typeof Worker === "undefined" || typeof WebAssembly === "undefined")
      throw new Error(
        "This browser cannot run the editor. Download the starter or open your bundle in the self-hosted reviewer.",
      );
    if (!worker) {
      worker = new Worker(new URL("./flow.worker.ts", import.meta.url), {
        type: "module",
      });
      worker.onerror = failed;
      worker.onmessage = ({ data }) => {
        const request = running.get(data.id);
        if (!request) return;
        running.delete(data.id);
        clearTimeout(request.timer);
        if (data.reply.error) request.fail(new Error(data.reply.error));
        else request.accept(data.reply);
      };
    }
    const id = ++serial;
    running.set(id, {
      accept: (reply) => resolve(reply as T),
      fail: reject,
      timer: window.setTimeout(failed, 30000),
    });
    worker.postMessage({
      id,
      request,
      module: new URL("editor/trollm-flow.wasm", document.baseURI).href,
    });
  });
}

export async function encode(file: Blob) {
  if (!file.size || file.size > 2 * 1024 * 1024)
    throw new Error(
      "Choose a nonempty bundle up to 2 MiB. For larger files, use the self-hosted reviewer.",
    );
  const bytes = new Uint8Array(await file.arrayBuffer());
  let text = "";
  for (let i = 0; i < bytes.length; i += 16384)
    text += String.fromCharCode(...bytes.subarray(i, i + 16384));
  return btoa(text);
}

export function download(archive: string, fileName: string) {
  const bytes = Uint8Array.from(atob(archive), (c) => c.charCodeAt(0));
  const url = URL.createObjectURL(
    new Blob([bytes], { type: "application/x-tar" }),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = fileName;
  document.body.append(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 60000);
}

export async function inspectLocal(
  files: { path: string; content: string }[],
  entryFlow?: string,
  taskRegistry?: string,
) {
  return (
    await call<{ inspection: Inspection }>({
      action: "review",
      sources: { files, entryFlow, taskRegistry },
    })
  ).inspection;
}

export async function inspectBundle(file: File) {
  return (
    await call<{ inspection: Inspection }>({
      action: "inspect",
      archive: await encode(file),
    })
  ).inspection;
}

export interface Draft {
  key: string;
  id: string;
  base: string;
  baseInstallation?: string;
  // Authored parent of the most recent local export, independent of the
  // server's current head and of an Android installation approval.
  authoredBase?: string | null;
  settings: Settings;
  savedAt: number;
}

export function newId() {
  return (
    "personal-" +
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
      b.toString(16).padStart(2, "0"),
    ).join("")
  );
}

function storage<T>(
  operation: (store: IDBObjectStore) => IDBRequest<T>,
  mode: IDBTransactionMode,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const db = indexedDB.open("trollm-flow-editor", 1);
    db.onupgradeneeded = () =>
      db.result.createObjectStore("drafts", { keyPath: "key" });
    db.onerror = () => reject(db.error);
    db.onblocked = () =>
      reject(new Error("Close any other editor tabs and try again."));
    db.onsuccess = () => {
      const handle = db.result;
      try {
        const transaction = handle.transaction("drafts", mode);
        const result = operation(transaction.objectStore("drafts"));
        transaction.oncomplete = () => resolve(result.result);
        transaction.onabort = () => reject(transaction.error);
      } catch (error) {
        reject(error);
      } finally {
        handle.close();
      }
    };
  });
}

export const drafts = {
  all: () =>
    storage<Draft[]>((s) => s.getAll(), "readonly").then((rows) =>
      rows.sort((a, b) => b.savedAt - a.savedAt),
    ),
  put: (draft: Draft) => storage((s) => s.put(draft), "readwrite"),
  remove: (key: string) => storage((s) => s.delete(key), "readwrite"),
};
