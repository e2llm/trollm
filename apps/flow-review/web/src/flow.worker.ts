// The module owns the buffer. Always get the current memory after a call,
// since growing linear memory invalidates previously created JS views.
type Exports = {
  memory: WebAssembly.Memory;
  request_buffer: (length: number) => number;
  process_request: () => number;
  response_buffer: () => number;
};

async function load(url: string) {
  const response = await fetch(url, { credentials: "omit" });
  if (!response.ok)
    throw new Error(
      "The local editor could not load. Reconnect and try again.",
    );
  const module = await WebAssembly.instantiate(await response.arrayBuffer());
  return module.instance.exports as unknown as Exports;
}
let instance: Promise<Exports> | undefined;
self.onmessage = async ({ data }) => {
  try {
    // Concurrent requests share a single load. A failed first fetch must
    // leave the next user action free to try again in this same worker.
    const wasm = await (instance ??= load(data.module).catch((error) => {
      instance = undefined;
      throw error;
    }));
    const input = new TextEncoder().encode(JSON.stringify(data.request));
    const ptr = wasm.request_buffer(input.length);
    if (!ptr)
      throw new Error(
        "This file exceeds the browser limit. Use the self-hosted reviewer for large packages.",
      );
    new Uint8Array(wasm.memory.buffer, ptr, input.length).set(input);
    const length = wasm.process_request();
    const bytes = new Uint8Array(
      wasm.memory.buffer,
      wasm.response_buffer(),
      length,
    );
    self.postMessage({
      id: data.id,
      reply: JSON.parse(new TextDecoder().decode(bytes)),
    });
  } catch (error) {
    self.postMessage({
      id: data.id,
      reply: {
        error:
          error instanceof Error ? error.message : "Browser validation failed.",
      },
    });
  }
};
