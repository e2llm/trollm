import { useNotice, notice, type Notice, t, current, productControls } from "./i18n";
import { useEffect, useRef, useState } from "react";
import { traceFile } from "./trace-file";

const maxBuffer = 32 * 1024 * 1024;

export function Traces() {
  const [file, setFile] = useState<File>();
  const [error, setError] = useNotice();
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
    function failed(message: Notice) {
      stop();
      setError(message);
      setFile(undefined);
    }
    const limit = window.setTimeout(
      () => failed(notice("traces.timeout")),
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
          failed(notice("traces.stream"));
          return;
        }
      }
      try {
        const buffer = await file.arrayBuffer();
        if (cancelled) return;
        target.postMessage({ perfetto: { ...meta, buffer } }, origin, [buffer]);
        setReady(true);
      } catch {
        if (!cancelled) failed(notice("traces.unreadable"));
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
          <button onClick={() => setFile(undefined)}>
            ‹ {t("traces.close")}
          </button>
          <span>{file.name}</span>
          <small>
            {Math.ceil(file.size / 1024).toLocaleString(current().code)} KiB
          </small>
        </div>
        {!ready && <p role="status">{t("traces.loading")}</p>}
        <iframe
          ref={frame}
          title={t("traces.viewer")}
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
          <h1>{t("traces.title")}</h1>
          <p>{t("traces.description")}</p>
        </div>
      </div>
      <section className="editor-box trace-select">
        <h2>{t("traces.open")}</h2>
        <p>{t("traces.hint")}</p>
        <label className="file-button primary-action">
          {t("traces.choose")}
          <input
            type="file"
            accept=".pftrace,.perfetto-trace"
            aria-label={t("traces.chooseLabel")}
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
                setError(notice("traces.empty"));
                return;
              }
              if (typeof WebAssembly === "undefined") {
                setError(notice("traces.unsupported"));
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
        <h2>{t("traces.instructions")}</h2>
        <p>
          <strong>Android</strong> · {t("traces.android", productControls())}
        </p>
        <p>
          <strong>{t("traces.desktop")}</strong> · {t("traces.linux", productControls())}
        </p>
        <p>{t("traces.intervals")}</p>
      </section>
    </div>
  );
}
