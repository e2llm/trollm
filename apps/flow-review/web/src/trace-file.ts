import { t } from "./i18n";
// Transfer independent, bounded buffers. Relaying the browser's native
// File.stream() triggered a Perfetto crash on long captures in Firefox ESR.
const blockSize = 8 * 1024 * 1024;

export function traceFile(file: Blob): ReadableStream<Uint8Array> {
  let position = 0;
  let cancelled = false;
  return new ReadableStream<Uint8Array>(
    {
      async pull(controller) {
        if (position < file.size) {
          const end = Math.min(position + blockSize, file.size);
          const block = await file.slice(position, end).arrayBuffer();
          if (cancelled) return;
          if (block.byteLength !== end - position) {
            throw new Error(t("traces.incomplete"));
          }
          position = end;
          controller.enqueue(new Uint8Array(block));
        }
        if (position === file.size) controller.close();
      },
      cancel() {
        cancelled = true;
      },
    },
    { highWaterMark: 0 },
  );
}
