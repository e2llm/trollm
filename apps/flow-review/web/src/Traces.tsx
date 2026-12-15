import { useEffect, useRef, useState } from "react";
import { traceFile } from "./trace-file";

const maxBuffer = 32 * 1024 * 1024;

export function Traces() {
  const [file, setFile] = useState<File>();
  const [error, setError] = useState("");
  const [ready, setReady] = useState(false);
  const frame = useRef<HTMLIFrameElement>(null);

  useEffect(() => {
    if (!file) return;
    const target = frame.current?.contentWindow;
    if (!target) return;
    const origin = location.origin;
    let cancelled = false;
    const timer = window.setInterval(
      () => target.postMessage("PING", origin),
      200,
    );
    function stop() {
      window.clearInterval(timer);
      window.clearTimeout(limit);
      window.removeEventListener("message", receive);
    }
    function failed(message: string) {
      stop();
      setError(message);
      setFile(undefined);
    }
    const limit = window.setTimeout(
      () =>
        failed(
          "Perfetto did not finish loading. Check the connection or open the saved file on another device.",
        ),
      60000,
    );
    async function receive(event: MessageEvent) {
      if (
        !target ||
        !file ||
        event.source !== target ||
        event.origin !== origin ||
        event.data !== "PONG"
      )
        return;
      stop();
      // Only the pinned, same-origin frame receives the selected file.
      const meta = { title: file.name, localOnly: true, shareable: false };
      try {
        const stream = traceFile(file);
        target.postMessage(
          { perfetto: { ...meta, stream, bytesTotal: file.size } },
          origin,
          [stream],
        );
        setReady(true);
        return;
      } catch {
        if (file.size > maxBuffer) {
          failed(
            "This browser cannot stream the trace. For files over 32 MiB, use a browser with stream transfer or open it on a desktop.",
          );
          return;
        }
      }
      try {
        const buffer = await file.arrayBuffer();
        if (cancelled) return;
        target.postMessage({ perfetto: { ...meta, buffer } }, origin, [buffer]);
        setReady(true);
      } catch {
        if (!cancelled)
          failed("The trace could not be read. Your saved file is unchanged.");
      }
    }
    window.addEventListener("message", receive);
    return () => {
      cancelled = true;
      stop();
    };
  }, [file]);

  if (file)
    return (
      <div className="trace-view">
        <div className="trace-bar">
          <button onClick={() => setFile(undefined)}>‹ Close trace</button>
          <span>{file.name}</span>
          <small>{Math.ceil(file.size / 1024).toLocaleString()} KiB</small>
        </div>
        {!ready && <p role="status">Loading Perfetto on this device…</p>}
        <iframe
          ref={frame}
          title="Perfetto trace viewer"
          src="perfetto/#!/?mode=embedded"
          referrerPolicy="no-referrer"
        />
      </div>
    );

  return (
    <div className="editor-home trace-home">
      <div className="intro">
        <div>
          <p className="eyebrow">Perfetto · v59.1</p>
          <h1>Where did the time go?</h1>
          <p>
            Open a recorded run and follow model loading, generation, tool calls
            and device readings on the same timeline.
          </p>
        </div>
      </div>
      <section className="editor-box trace-select">
        <h2>Open a trace on this device</h2>
        <p>
          Perfetto loads when you choose a file. The trace stays in your
          browser. Larger recordings may need a desktop.
        </p>
        <label className="file-button primary-action">
          Open trace file…
          <input
            type="file"
            accept=".pftrace,.perfetto-trace"
            aria-label="Open trace file"
            onChange={(e) => {
              const chosen = e.target.files?.[0];
              e.target.value = "";
              if (!chosen) return;
              setError("");
              setReady(false);
              if (
                !chosen.size ||
                !/\.(pftrace|perfetto-trace)$/i.test(chosen.name)
              ) {
                setError("Choose a nonempty Perfetto trace file.");
                return;
              }
              if (typeof WebAssembly === "undefined") {
                setError(
                  "This browser cannot run Perfetto. Open the file on another device.",
                );
                return;
              }
              setFile(chosen);
            }}
          />
        </label>
        {error && (
          <p className="editor-error" role="alert">
            {error}
          </p>
        )}
      </section>
      <section className="editor-box">
        <h2>Get a trace from trollm</h2>
        <p>
          <strong>Android</strong> · Choose Measurements only before running. In
          Run history, open the stopped run and select Save Perfetto trace.
        </p>
        <p>
          <strong>Linux desktop</strong> · Select Record a Perfetto trace in
          preparation. Download the file from History.
        </p>
        <p>
          Durations can overlap. An interrupted capture may have open intervals
          and missing readings.
        </p>
      </section>
    </div>
  );
}
