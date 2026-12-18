import { useCallback, useEffect, useRef, useState } from "react";
import { json, message, runPath, type Api, type PerfettoInfo, type Run, type RunEvent, type RunUpdates } from "./api";
import { PageTitle, Problem, ReadFailure, runLabel, useResource } from "./common";
import { embeddedViewerAddress, openViewer, viewerAddress } from "./perfetto";

const retainedEvents = 160;

interface Observation extends RunUpdates {
  omitted: number;
}

const pollRun = (page: Observation) =>
  page.hasMore ? 150 : page.run.workerActive || page.run.phase === "running" ? 1200 : false;

type Action = "pause" | "resume" | "cancel";

export function RunView({ api, id, title }: { api: Api; id: string; title: (sha: string) => string }) {
  const last = useRef<Observation | null>(null);
  const load = useCallback(async (signal: AbortSignal) => {
    const previous = last.current;
    const after = previous?.nextSeq ?? 0;
    const page = await api<RunUpdates>(`${runPath(id)}?after=${after}`, { signal });
    if (signal.aborted) throw signal.reason;
    const events = [...(previous?.events ?? []), ...page.events.filter((event) => event.seq > after)];
    const dropped = Math.max(events.length - retainedEvents, 0);
    const next: Observation = {
      ...page,
      hasMore: page.hasMore && page.nextSeq > after,
      nextSeq: Math.max(after, page.nextSeq),
      events: dropped ? events.slice(-retainedEvents) : events,
      omitted: (previous?.omitted ?? 0) + dropped,
    };
    last.current = next;
    return next;
  }, [api, id]);
  const page = useResource(load, pollRun);
  const [sending, setSending] = useState<Action>();
  const [waiting, setWaiting] = useState<Action>();
  const [error, setError] = useState("");
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [copy, setCopy] = useState("");
  const observation = page.value;
  const run = observation?.run;
  const terminal = run?.phase === "succeeded" || run?.phase === "failed";
  const waitResolved = terminal || run?.phase === "interrupted" ||
    (waiting === "pause" && run?.phase === "paused");

  useEffect(() => {
    if (waitResolved) setWaiting(undefined);
  }, [waitResolved]);

  async function act(action: Action) {
    if (sending || page.loading || page.error) return;
    setSending(action);
    setConfirmCancel(false);
    setError("");
    try {
      const { run: updated } = await api<{ run: Run }>(`${runPath(id)}/action`, json("POST", { action }));
      if ((action === "pause" && updated.phase === "running") ||
          (action === "cancel" && updated.phase !== "failed" && updated.phase !== "succeeded")) {
        setWaiting(action);
      }
    } catch (error) {
      setWaiting(undefined);
      setError(message(error));
    } finally {
      page.refresh();
      setSending(undefined);
    }
  }

  async function copyReport() {
    if (!run?.report) return;
    try {
      await navigator.clipboard.writeText(run.report);
      setCopy("Report copied.");
    } catch {
      setCopy("Clipboard access is unavailable. You can select and copy the report text.");
    }
  }

  const disabled = !!sending || page.loading || !!page.error;
  const canPause = run?.phase === "running" && run.workerActive;
  const canResume = run?.canResume === true;
  const canCancel = !!run?.workerActive && (run.phase === "running" || run.phase === "paused");

  return <>
    <a className="back" href="#history">← Run history</a>
    {page.loading && !run && <p role="status">Loading run…</p>}
    {page.error && <ReadFailure text={page.error} retry={page.refresh} />}
    {observation && run && <>
      <PageTitle title={title(run.flowSha256)} actions={<span className={`pill ${run.phase}`} role="status">{runLabel(run)}</span>} />
      {run.report && <section className="panel report-panel" aria-labelledby="report-heading">
        <div className="section-heading">
          <h2 id="report-heading">Run report</h2>
          <button className="secondary compact" onClick={() => void copyReport()}>Copy report</button>
        </div>
        <div className="report-text">{run.report}</div>
        <div className="subtle" role="status">{copy}</div>
      </section>}
      {run.phase === "succeeded" && !run.report && <p className="notice">The run finished without a saved report.</p>}
      {(!terminal || canResume) && <section className="panel" aria-labelledby="progress-heading">
        <h2 id="progress-heading">Run progress</h2>
        <div role="status" className="run-status">
          {run.activity || statusText(run.phase)}
        </div>
        {waiting === "pause" && <p className="muted" role="status">Pause requested. The run will pause at its next safe point.</p>}
        {waiting === "cancel" && <p className="muted" role="status">Cancellation requested. The run is stopping.</p>}
        <div className="actions">
          {canPause && <button className="secondary" disabled={disabled || !!waiting} onClick={() => void act("pause")}>Pause run</button>}
          {canResume && <button disabled={disabled || !!waiting} onClick={() => void act("resume")}>Resume run</button>}
          {canCancel && !confirmCancel && <button className="quiet" disabled={disabled || waiting === "cancel"} onClick={() => setConfirmCancel(true)}>Cancel run…</button>}
        </div>
        {confirmCancel && <div className="notice">
          <p>Stop this run? Any changes already made in connected services will remain.</p>
          <div className="actions">
            <button className="danger" disabled={disabled} onClick={() => void act("cancel")}>Cancel run</button>
            <button className="secondary" onClick={() => setConfirmCancel(false)}>Keep run</button>
          </div>
        </div>}
      </section>}
      {error && <Problem>{error}</Problem>}
      {run.error && run.error !== "Cancelled." && <Problem>{run.error}</Problem>}
      {!run.workerActive && <PerfettoPanel key={run.lastSeq} api={api} id={id} />}
      <Activity events={observation.events} omitted={observation.omitted} more={observation.hasMore} />
    </>}
  </>;
}

function PerfettoPanel({ api, id }: { api: Api; id: string }) {
  const path = `${runPath(id)}/perfetto`;
  const load = useCallback((signal: AbortSignal) => api<PerfettoInfo>(`${path}/info`, { signal }), [api, path]);
  const trace = useResource(load);
  const [busy, setBusy] = useState(false);
  const [viewer, setViewer] = useState<string>();
  const [viewerBusy, setViewerBusy] = useState(false);
  const frame = useRef<HTMLIFrameElement>(null);
  const viewerAbort = useRef<AbortController | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [error, setError] = useState("");
  const download = useRef<AbortController | null>(null);
  useEffect(() => () => download.current?.abort(), []);

  useEffect(() => {
    if (!viewer || !frame.current) return;
    const controller = new AbortController();
    viewerAbort.current = controller;
    setViewerBusy(true);
    void openViewer(api, path, frame.current, viewer, controller.signal).catch((error) => {
      if (!controller.signal.aborted) {
        setError(message(error));
        setViewer(undefined);
      }
    }).finally(() => {
      if (viewerAbort.current === controller) {
        viewerAbort.current = null;
        setViewerBusy(false);
      }
    });
    return () => {
      controller.abort();
      if (viewerAbort.current === controller) {
        viewerAbort.current = null;
        setViewerBusy(false);
      }
    };
  }, [api, path, viewer]);

  function closeViewer() {
    viewerAbort.current?.abort();
    setViewer(undefined);
    setViewerBusy(false);
  }

  async function saveTrace() {
    if (download.current) return;
    const controller = new AbortController();
    download.current = controller;
    setBusy(true);
    setError("");
    try {
      const response = await api<Response>(path, {
        signal: controller.signal,
        headers: { Accept: "application/octet-stream" },
      });
      const blob = await response.blob();
      if (controller.signal.aborted) return;
      if (!blob.size) {
        setError("The trace file was empty. Try exporting it again.");
        return;
      }
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = `trollm-${id}.pftrace`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    } catch (error) {
      if (!controller.signal.aborted) setError(message(error));
    } finally {
      download.current = null;
      setBusy(false);
    }
  }

  async function deleteTrace() {
    setBusy(true);
    setError("");
    try {
      await api(path, { method: "DELETE" });
      trace.refresh();
    } catch (error) {
      setError(message(error));
    } finally {
      setBusy(false);
      setConfirmDelete(false);
    }
  }

  const info = trace.value;
  if (trace.error) return <ReadFailure text={`Trace information unavailable. ${trace.error}`} retry={trace.refresh} />;
  if (!info || info.active || (!info.workers && !info.unavailable)) return null;
  const partial = info.incompleteWorkers || info.droppedBoundaries || info.droppedPolls;
  const viewerUrl = viewerAddress(info.viewerUrl);
  const canEmbed = info.viewerEmbedded === true && viewerUrl?.pathname === "/perfetto/";
  return <section className="panel panel-stack" aria-labelledby="trace-heading">
    <div className="section-heading">
      <h2 id="trace-heading">Perfetto trace</h2>
      <div className="actions">
        {info.workers > 0 && canEmbed && !viewer && <button className="secondary compact" disabled={busy || viewerBusy || trace.loading || confirmDelete}
          onClick={() => { setError(""); setViewer(viewerUrl!.href); }}>View in Perfetto</button>}
        {info.workers > 0 && <button className="secondary compact" disabled={busy || viewerBusy || trace.loading || confirmDelete}
          onClick={() => void saveTrace()}>Download Perfetto trace</button>}
        {!confirmDelete && <button className="quiet compact" disabled={busy || viewerBusy || !!viewer || trace.loading}
          onClick={() => setConfirmDelete(true)}>Delete trace…</button>}
      </div>
    </div>
    {info.workers > 0 && viewerUrl && <p className="muted">
      {canEmbed && <>View in Perfetto passes the trace to the trusted viewer at {viewerUrl.href} in your browser. </>}
      <a href={viewerUrl.href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">Open viewer separately</a>
      {" to open a downloaded trace."}
    </p>}
    {viewer && <div className="perfetto-frame">
      <div className="section-heading">
        <button className="secondary compact" onClick={closeViewer}>Close viewer</button>
        {viewerBusy && <p role="status">Opening Perfetto and transferring trace…</p>}
      </div>
      <iframe
        key={viewer}
        ref={frame}
        title="Perfetto trace viewer"
        src={embeddedViewerAddress(viewer)}
        sandbox="allow-scripts allow-same-origin"
        referrerPolicy="no-referrer"
      />
    </div>}
    {info.workers > 0 && <p className="muted">
      Saved activity from {info.workers} {info.workers === 1 ? "worker" : "workers"}.
      Open the .pftrace file in Perfetto to inspect the timeline.
    </p>}
    {info.unavailable && <p className="notice">Some trace data could not be recorded or read.</p>}
    {!!partial && <p className="notice">Partial trace · Incomplete workers {info.incompleteWorkers}
      {" · "}Known dropped events {info.droppedBoundaries} · Missed polls {info.droppedPolls}</p>}
    {confirmDelete && <div className="notice">
      <p>Delete this run’s local trace data and stop recording on future resumes?</p>
      <div className="actions">
        <button className="danger" disabled={busy} onClick={() => void deleteTrace()}>Delete trace</button>
        <button className="secondary" disabled={busy} onClick={() => setConfirmDelete(false)}>Keep trace</button>
      </div>
    </div>}
    {error && <Problem>{error}</Problem>}
  </section>;
}

function statusText(phase: Run["phase"]) {
  switch (phase) {
    case "interrupted": return "The run stopped before it finished.";
    case "paused": return "The run is paused.";
    case "failed": return "Saved progress is available.";
    default: return "The run is in progress.";
  }
}

function Activity({ events, omitted, more }: { events: RunEvent[]; omitted: number; more: boolean }) {
  return <details className="panel activity">
    <summary>Technical activity</summary>
    {omitted > 0 && <p className="muted">Earlier activity is omitted from this view.</p>}
    {events.length > 0 ? <ol className="event-list">
      {events.map((event) => <li key={event.seq}><span>{event.type}</span><span>{event.text}</span></li>)}
    </ol> : <p className="muted">No activity has been recorded yet.</p>}
    {more && <p className="muted" role="status">Reading saved activity…</p>}
  </details>;
}
