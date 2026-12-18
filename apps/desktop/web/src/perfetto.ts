import { ApiError, type Api } from "./api";

const maxBuffer = 32 * 1024 * 1024;
const handshakeTimeout = 60_000;
const idleTransferTimeout = 120_000;
const failure = (message: string) => new ApiError(message, 0, "VIEWER_UNAVAILABLE");

/** Recheck the server's operator-selected address before making any connection. */
export function viewerAddress(address?: string): URL | undefined {
  if (!address) return;
  try {
    const url = new URL(address);
    const loopback = url.hostname === "localhost" || url.hostname === "[::1]" ||
      /^127(?:\.\d{1,3}){3}$/.test(url.hostname);
    if ((url.protocol !== "https:" && !(url.protocol === "http:" && loopback)) ||
      !url.hostname || url.hostname === location.hostname || url.username || url.password ||
      url.search || url.hash || !url.pathname.endsWith("/")) return;
    return url;
  } catch {
    return;
  }
}

export function embeddedViewerAddress(address: string): string {
  const url = viewerAddress(address);
  if (!url || url.pathname !== "/perfetto/") {
    throw failure("The configured viewer is outside the approved Perfetto directory.");
  }
  url.hash = "!/?mode=embedded";
  return url.href;
}

function available(frame: HTMLIFrameElement, target: Window) {
  return frame.isConnected && frame.contentWindow === target && !target.closed;
}

function ready(frame: HTMLIFrameElement, target: Window, origin: string, signal: AbortSignal) {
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
      if (available(frame, target) && e.source === target && e.origin === origin && e.data === "PONG") finish();
    };
    const abort = () => finish(failure("Opening the viewer was cancelled."));
    const send = () => {
      if (!available(frame, target)) return finish(failure("Viewer closed. You can still download the trace."));
      target.postMessage("PING", origin);
    };
    const ping = window.setInterval(send, 200);
    const timeout = window.setTimeout(() => finish(failure(
      "The configured viewer did not respond. Download the trace to open it manually.",
    )), handshakeTimeout);
    window.addEventListener("message", receive);
    signal.addEventListener("abort", abort, { once: true });
    if (signal.aborted) abort();
    else send();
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

/** The parent keeps the authenticated fetch and relays only the trace bytes.
 * The receiving frame gets no Desktop API address, token, or run ID.
 */
export async function openViewer(
  api: Api, path: string, frame: HTMLIFrameElement, address: string, signal: AbortSignal,
) {
  const origin = new URL(embeddedViewerAddress(address)).origin;
  const target = frame.contentWindow;
  if (!target || !available(frame, target)) throw failure("The viewer is unavailable.");
  await ready(frame, target, origin, signal);

  // Hold the transfer until EOF or cancellation, with bounded backpressure.
  // In particular a frame that never consumes its stream must release the
  // authenticated export slot when closed or when reads stop progressing.
  const controller = new AbortController();
  let timeout: number | undefined;
  let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
  let finished!: () => void;
  let failed!: (error: unknown) => void;
  const completion = new Promise<void>((resolve, reject) => {
    finished = resolve;
    failed = reject;
  });
  void completion.catch(() => {});
  const progress = () => {
    window.clearTimeout(timeout);
    timeout = window.setTimeout(() => controller.abort(failure(
      "Trace transfer stopped progressing. Download the trace to open it manually.",
    )), idleTransferTimeout);
  };
  const abort = () => controller.abort(signal.reason ?? failure("Viewer closed."));
  const interrupted = () => {
    failed(controller.signal.reason);
    void reader?.cancel().catch(() => {});
  };
  signal.addEventListener("abort", abort, { once: true });
  controller.signal.addEventListener("abort", interrupted, { once: true });
  if (signal.aborted) abort();

  try {
    progress();
    const response = await api<Response>(path, {
      signal: controller.signal, headers: { Accept: "application/octet-stream" },
    });
    if (!response.body || controller.signal.aborted || !available(frame, target)) {
      await response.body?.cancel();
      throw failure("Trace transfer interrupted. You can still download the trace.");
    }
    const source = response.body.getReader();
    reader = source;
    // Verify that there is a nonempty trace before signalling the viewer.
    let next = await source.read();
    while (!next.done && !next.value.byteLength) next = await source.read();
    if (next.done) throw failure("The trace is empty.");
    let first: Uint8Array | undefined = next.value;
    progress();
    const stream = new ReadableStream<Uint8Array>({
      async pull(sink) {
        try {
          if (controller.signal.aborted) throw controller.signal.reason;
          const chunk = first ? { value: first, done: false } : await source.read();
          first = undefined;
          if (chunk.done) {
            sink.close();
            finished();
          } else {
            if (chunk.value.length) progress();
            sink.enqueue(chunk.value);
          }
        } catch (error) {
          sink.error(error);
          failed(error);
        }
      },
      cancel(reason) {
        failed(failure("Trace transfer interrupted. You can still download the trace."));
        return source.cancel(reason);
      },
    }, { highWaterMark: 0 });
    if (controller.signal.aborted || !available(frame, target)) throw failure("Viewer closed.");
    const meta = { title: "trollm run", localOnly: true, shareable: false };
    try {
      target.postMessage({ perfetto: { ...meta, stream } }, origin, [stream]);
    } catch {
      if (stream.locked) throw failure("Could not transfer this trace. Download it to open it manually.");
      const buffer = await boundedBuffer(stream);
      if (controller.signal.aborted || !available(frame, target)) throw failure("Viewer closed.");
      target.postMessage({ perfetto: { ...meta, buffer } }, origin, [buffer]);
    }
    await completion;
  } catch (error) {
    if (controller.signal.aborted && !signal.aborted) throw controller.signal.reason;
    throw error;
  } finally {
    window.clearTimeout(timeout);
    signal.removeEventListener("abort", abort);
    controller.signal.removeEventListener("abort", interrupted);
    if (reader) {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }
}
