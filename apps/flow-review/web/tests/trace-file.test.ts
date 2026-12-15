import { expect, it, vi } from "vitest";
import { traceFile } from "../src/trace-file";

const block = 8 * 1024 * 1024;

it("reads large traces on demand without a whole-file buffer or lost boundary bytes", async () => {
  const slices = vi.fn(
    (start: number, end: number) =>
      new Blob([new Uint8Array(end - start).fill(start / block)]),
  );
  const source = { size: 5 * block + 19, slice: slices } as unknown as Blob;
  const reader = traceFile(source).getReader();
  expect(slices).not.toHaveBeenCalled();
  let received = 0;
  for (let index = 0; index <= 5; index++) {
    const { value, done } = await reader.read();
    expect(done).toBe(false);
    expect(slices).toHaveBeenCalledTimes(index + 1);
    expect(value?.byteLength).toBe(index === 5 ? 19 : block);
    expect(value?.at(0)).toBe(index);
    expect(value?.at(-1)).toBe(index);
    received += value!.byteLength;
  }
  expect((await reader.read()).done).toBe(true);
  expect(received).toBe(source.size);
});

it("closes cleanly at exact boundaries and after cancellation", async () => {
  const file = new Blob([new Uint8Array(block)]);
  const reader = traceFile(file).getReader();
  expect((await reader.read()).value?.length).toBe(block);
  expect((await reader.read()).done).toBe(true);
  const next = traceFile(file).getReader();
  await next.cancel();
  expect((await next.read()).done).toBe(true);
  expect((await traceFile(new Blob()).getReader().read()).done).toBe(true);
});

it("surfaces an interrupted read instead of silently sending a partial capture", async () => {
  const source = {
    size: 20,
    slice: () => new Blob(["partial"]),
  } as unknown as Blob;
  await expect(traceFile(source).getReader().read()).rejects.toThrow(
    /before the end/,
  );
});
