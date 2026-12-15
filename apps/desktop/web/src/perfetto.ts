import { ApiError, type Api } from "./api";

const maxBuffer = 32 * 1024 * 1024;
const failure = (message: string) => new ApiError(message, 0, "VIEWER_UNAVAILABLE");

function ready(viewer: Window, origin: string, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const finish = (error?: Error) => {
      clearInterval(ping);
      clearTimeout(timeout);
      window.removeEventListener("message", receive);
      signal.removeEventListener("abort", abort);
      if (error) reject(error);
      else resolve();
    };
    const receive = (e: MessageEvent) => {
      if (e.source === viewer && e.origin === origin && e.data === "PONG") finish();
    };
    const abort = () => finish(failure("Opening the viewer was cancelled."));
    const ping = window.setInterval(() => {
      if (viewer.closed) return finish(failure("Viewer closed. You can still download the trace."));
      viewer.postMessage("PING", origin);
    }, 200);
    const timeout = window.setTimeout(() => finish(failure("The viewer did not respond. Download the trace to open it manually.")), 60000);
    window.addEventListener("message", receive);
    signal.addEventListener("abort", abort, { once: true });
  });
}

async function boundedBuffer(stream: ReadableStream<Uint8Array>) {
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > maxBuffer) {
        await reader.cancel();
        throw failure("This browser cannot stream this trace. Download the file instead.");
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  if (!size) throw failure("The trace is empty.");
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.length;
  }
  return bytes.buffer;
}

export async function openViewer(api: Api, path: string, address: string, signal: AbortSignal) {
  const url = new URL(address);
  // This is a user-initiated popup to the operator-configured Perfetto UI.
  // Neither the run identifier nor a trace URL is included in the navigation.
  const viewer = window.open(url.href, "_blank");
  if (!viewer) throw failure("Allow pop-ups for this site or download the trace.");
  await ready(viewer, url.origin, signal);
  const response = await api<Response>(path, { signal, headers: { Accept: "application/octet-stream" } });
  const stream = response.body;
  if (!stream || signal.aborted || viewer.closed) {
    await stream?.cancel();
    throw failure("Trace transfer interrupted. You can still download the trace.");
  }
  const meta = { title: "trollm run", localOnly: true, shareable: false };
  try {
    viewer.postMessage({ perfetto: { ...meta, stream } }, url.origin, [stream]);
  } catch {
    if (stream.locked) throw failure("Could not transfer this trace. Download it to open it manually.");
    const buffer = await boundedBuffer(stream);
    if (!signal.aborted) viewer.postMessage({ perfetto: { ...meta, buffer } }, url.origin, [buffer]);
  }
}
