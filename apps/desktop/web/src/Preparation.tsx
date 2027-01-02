import { useNotice, notice, type Notice, t, hostStatus, current, type MessageKey } from "./i18n";
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import {
  connectionPath, flowPath, json, message, type Api, type ConnectionStatus,
  type Flow, type InputField, type ModelStatus, type Preparation,
} from "./api";
import { ConnectedTools } from "./ConnectedTools";
import { inspectHref, PageTitle, Problem, ReadFailure, useResource } from "./common";

export interface Draft {
  text: string;
  fields: ReadonlyMap<string, string>;
}

export const emptyDraft: Draft = { text: "", fields: new Map() };

const modelLabels: Record<ModelStatus["status"], MessageKey> = {
  missing: "model.required",
  "local-file": "model.local",
  unsupported: "model.unavailable",
  downloading: "model.downloading",
  paused: "model.paused",
  ready: "model.ready",
  error: "model.failed",
};

function size(bytes: number) {
  const unit = bytes >= 1024 ** 3 ? "GiB" : "MiB";
  const value = bytes / 1024 ** (unit === "GiB" ? 3 : 2);
  return `${new Intl.NumberFormat(current().code, { maximumFractionDigits: 1 }).format(value)} ${unit}`;
}

function Models({ api, sha, models, refresh, setChanging }: {
  api: Api;
  sha: string;
  models: ModelStatus[];
  refresh: () => void;
  setChanging: (change: boolean) => void;
}) {
  const [working, setWorking] = useState("");
  const [error, setError] = useNotice();

  async function update(slot: string, action: "download" | "pause") {
    setWorking(slot);
    setChanging(true);
    setError("");
    try {
      await api(`${flowPath(sha)}/models/${encodeURIComponent(slot)}/${action}`, { method: "POST" });
    } catch (error) {
      setError(message(error));
    } finally {
      refresh();
      setChanging(false);
      setWorking("");
    }
  }

  return <section className="panel" aria-labelledby="models-heading">
    <h2 id="models-heading">{models.some((model) => model.hostedRevision) ? t("model.title") : t("ui.localModels")}</h2>
    {models.some((model) => model.hostedRevision) && <p className="muted">
      {t("model.hostedWarning")}
    </p>}
    {models.length === 0 ? <p className="muted">{t("model.none")}</p> : (
      <ul className="requirements">
        {models.map((model) => {
          const offline = model.url === `urn:sha256:${model.sha256}`;
          const file = offline && model.status === "local-file" && /^[a-f0-9]{64}$/.test(model.sha256)
            && Number.isSafeInteger(model.sizeBytes) && model.sizeBytes > 0
            ? `models/${model.sha256}-${model.sizeBytes}.gguf` : null;
          const progress = model.sizeBytes > 0 ? Math.min(model.downloadedBytes / model.sizeBytes, 1) : 0;
          return <li key={model.slot}>
            <div className="requirement-heading">
              <div>
                <strong dir="auto">{model.name}</strong>
                {model.hostedRevision && <p className="subtle">{t("model.revision", { revision: model.hostedRevision })}</p>}
                {model.sizeBytes > 0 && <p className="subtle">{size(model.sizeBytes)}</p>}
              </div>
              <span className={`pill ${model.status}`}>{model.hostedRevision
                ? model.status === "ready" ? t("model.hosted") : t("model.hostedUnavailable")
                : offline && model.status === "downloading" ? t("model.verifying") : t(modelLabels[model.status])}</span>
            </div>
            {!offline && (model.status === "downloading" || model.status === "paused") && <>
              <progress aria-label={t("model.progress", { name: model.name })} max={1} value={progress} />
              <p className="subtle">{Math.floor(progress * 100)}% · {t("model.amount", { downloaded: size(model.downloadedBytes), total: size(model.sizeBytes) })}</p>
            </>}
            {file && <p className="subtle">
              {t("model.localFileHint")}<br /><bdi dir="ltr"><code>{file}</code></bdi>
            </p>}
            {model.error && (!file || model.error !== `Place this verified GGUF in the desktop data directory at ${file}.`) &&
              <p className="error-text">{hostStatus(model.error)}</p>}
            {!offline && model.status !== "ready" && model.status !== "unsupported" && <button
              type="button"
              className="secondary compact"
              disabled={!!working}
              onClick={() => void update(model.slot, model.status === "downloading" ? "pause" : "download")}
            >{working === model.slot ? t("model.updating") :
                model.status === "downloading" ? t("model.pause") :
                model.status === "paused" ? t("model.resume") :
                model.status === "error" ? t("model.retry") : t("model.download")}</button>}
          </li>;
        })}
      </ul>
    )}
    {error && <Problem>{error}</Problem>}
  </section>;
}

function httpUrl(value: string, httpsOnly = false): string | null {
  const authority = value.match(/^https?:\/\/([^/?#]+)/i)?.[1];
  if (!authority || authority.includes("@") || /[\s\p{Cc}\\]/u.test(value)) return null;
  try {
    const url = new URL(value);
    if (!url.hostname || (httpsOnly && url.protocol !== "https:")) return null;
    return url.href;
  } catch {
    return null;
  }
}

function Connection({
  api, connection, defaults, statusConfirmed, refresh, setChanging, toolCheck,
}: {
  api: Api;
  connection: ConnectionStatus;
  toolCheck: ReactNode;
  defaults?: NonNullable<Flow["setup"]>["connections"][string];
  statusConfirmed: boolean;
  refresh: () => void;
  setChanging: (change: boolean) => void;
}) {
  const [override, setOverride] = useState<string>();
  const [mode, setMode] = useState<"bearer" | "anonymous">(connection.mode === "anonymous" && !defaults?.auth ? "anonymous" : "bearer");
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [authorization, setAuthorization] = useState("");
  const [error, setError] = useNotice();
  const [disconnect, setDisconnect] = useState(false);
  const url = override ?? (connection.url || defaults?.url || "");
  const path = connectionPath(connection.name);
  const allowOAuth = defaults?.auth !== "bearer";
  const allowManual = defaults?.auth !== "oauth";
  const signInPending = connection.pending === true;

  useEffect(() => {
    if (statusConfirmed && !signInPending) setAuthorization("");
  }, [signInPending, statusConfirmed]);

  async function connect(action: "save" | "oauth" | "disconnect") {
    if (busy) return;
    const endpoint = url.trim();
    if (action !== "disconnect" && !httpUrl(endpoint, true)) {
      setError(notice("connection.invalidUrl"));
      return;
    }
    if (action === "save" && mode === "bearer" && !token) {
      setError(notice("connection.tokenRequired"));
      return;
    }
    setBusy(true);
    setChanging(true);
    setError("");
    setAuthorization("");
    try {
      if (action === "oauth") {
        const result = await api<{ authorizationUrl: string }>(`${path}/oauth/start`, json("POST", { url: endpoint }));
        const safe = httpUrl(result.authorizationUrl, true);
        if (!safe) throw new Error("Unexpected authorization URL");
        setAuthorization(safe);
      } else if (action === "save") {
        await api(path, json("PUT", { url: endpoint, mode, ...(mode === "bearer" ? { token } : {}) }));
        setOverride(undefined);
      } else {
        await api(path, { method: "DELETE" });
        setDisconnect(false);
        setOverride(undefined);
      }
    } catch (error) {
      setError(message(error));
    } finally {
      setToken("");
      setBusy(false);
      refresh();
      setChanging(false);
    }
  }

  return <li>
    <div className="requirement-heading">
      <strong dir="auto">{connection.name}</strong>
      <span className={`pill ${connection.connected ? "ready" : ""}`}>
        {connection.connected ? t("connection.connected") : t("connection.required")}
      </span>
    </div>
    {connection.status && <p className="subtle">{hostStatus(connection.status)}</p>}
    {!busy && !signInPending && !token && url === connection.url && toolCheck}
    <details open={connection.connected ? undefined : true} onToggle={(event) => {
      if (!event.currentTarget.open) setToken("");
    }}>
      <summary>{connection.connected ? t("connection.manage") : t("connection.setup")}</summary>
      <form className="form-stack connection-form" onSubmit={(event) => {
        event.preventDefault();
        if (allowManual) void connect("save");
      }}>
        <label>{t("connection.url")}
          <input
            type="url" value={url} required autoComplete="off" spellCheck={false}
            disabled={busy} onChange={(event) => {
              setOverride(event.target.value);
              setAuthorization("");
            }}
          />
        </label>
        {allowOAuth && <div className="actions">
          <button type="button" className="secondary compact" disabled={busy} onClick={() => void connect("oauth")}>
            {t("connection.signIn")}
          </button>
        </div>}
        {authorization && signInPending && <div className="notice">
          <p>{t("connection.return")}</p>
          <div className="actions">
            <a className="button secondary compact" href={authorization} target="_blank" rel="noopener noreferrer">{t("connection.openSignIn")} ↗</a>
            <button type="button" className="quiet" onClick={refresh}>{t("connection.refresh")}</button>
          </div>
        </div>}
        {allowManual && <details open={defaults?.auth === "bearer" || undefined} onToggle={(event) => {
          if (!event.currentTarget.open) setToken("");
        }}>
          <summary>{t("connection.manual")}</summary>
          <div className="form-stack connection-form">
            {!defaults?.auth && <label>{t("connection.auth")}
              <select value={mode} onChange={(event) => {
                setMode(event.target.value === "anonymous" ? "anonymous" : "bearer");
                setToken("");
              }} disabled={busy}>
                <option value="bearer">{t("connection.bearer")}</option>
                <option value="anonymous">{t("connection.anonymous")}</option>
              </select>
            </label>}
            {mode === "bearer" && <label>{t("connection.bearer")}
              <input type="password" autoComplete="off" spellCheck={false} value={token} disabled={busy} onChange={(event) => setToken(event.target.value)} />
            </label>}
            <div className="actions">
              <button className="secondary compact" disabled={busy || (mode === "bearer" && !token)}>{t("connection.save")}</button>
            </div>
          </div>
        </details>}
        {connection.connected && (disconnect ? (
          <div className="notice">
            <p>{t("connection.remove", { name: connection.name })}</p>
            <div className="actions">
              <button type="button" className="danger compact" disabled={busy} onClick={() => void connect("disconnect")}>{t("connection.disconnect")}</button>
              <button type="button" className="quiet" onClick={() => setDisconnect(false)}>{t("connection.keep")}</button>
            </div>
          </div>
        ) : <div className="actions">
          <button type="button" className="quiet" disabled={busy} onClick={() => setDisconnect(true)}>{t("connection.disconnectPrompt")}</button>
        </div>)}
      </form>
    </details>
    {error && <Problem>{error}</Problem>}
  </li>;
}

function fieldError(field: InputField, value: string) {
  const text = value.trim();
  if (field.required && !text) return t("input.required");
  if ([...text].length > field.maxLength) return t("input.length", { count: field.maxLength });
  if (field.kind === "url" && text && !httpUrl(text)) {
    return t("input.invalidUrl");
  }
  return "";
}

function pollPreparation(value: Preparation) {
  if (value.models.some((model) => model.status === "downloading") ||
      value.connections.some((connection) => !connection.connected)) return 2500;
  return !value.canStart && value.models.every((model) => model.status === "ready") ? 5000 : false;
}

export function Prepare({
  api, sha, draft, updateDraft, pending, starting, start,
}: {
  api: Api;
  sha: string;
  draft: Draft;
  updateDraft: (draft: Draft) => void;
  pending: boolean;
  starting: boolean;
  start: (input: string, recordToolCalls: boolean, recordPerfetto: boolean) => Promise<Notice>;
}) {
  const load = useCallback((signal: AbortSignal) => api<Preparation>(flowPath(sha), { signal }), [api, sha]);
  const resource = useResource(load, pollPreparation);
  const [changing, setChanging] = useState(0);
  const [error, setError] = useNotice();
  const [validation, setValidation] = useState(false);
  const [recordToolCalls, setRecordToolCalls] = useState(false);
  const [recordPerfetto, setRecordPerfetto] = useState(false);
  const markChanging = (change: boolean) => setChanging((count) => count + (change ? 1 : -1));

  useEffect(() => {
    const onFocus = () => resource.refresh();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [resource.refresh]);

  const preparation = resource.value;
  const traceAllowed = preparation?.flow.setup?.diagnosticCapture !== "off";
  const input = preparation?.flow.setup?.input;
  const fields = input?.fields;
  const ready = !!preparation?.canStart && !resource.loading && !resource.error && !changing;
  const exactInput = () => fields
    ? JSON.stringify(Object.fromEntries(fields.map((field) => [field.key, draft.fields.get(field.key) ?? ""])))
    : draft.text;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready || pending || starting) return;
    setError("");
    setValidation(true);
    if (fields?.some((field) => fieldError(field, draft.fields.get(field.key) ?? ""))) {
      setError(notice("input.check"));
      return;
    }
    if (!fields && input && !draft.text.trim()) {
      setError(notice("input.textRequired"));
      return;
    }
    const raw = exactInput();
    if (new TextEncoder().encode(raw).byteLength > 65536) {
      setError(notice("input.size"));
      return;
    }
    setError(await start(raw, recordToolCalls, traceAllowed && recordPerfetto));
  }

  return <>
    <a className="back" href="#"><span aria-hidden="true" className="back-arrow">←</span> {t("library.title")}</a>
    {resource.loading && !preparation && <p role="status">{t("input.loading")}</p>}
    {resource.error && <ReadFailure text={resource.error} retry={resource.refresh} />}
    {preparation && <>
      <PageTitle
        title={preparation.flow.title}
        description={preparation.flow.description}
        actions={<a className="button secondary" href={inspectHref(sha)}>{t("inspect.title")}</a>}
      />
      <div className="prepare-grid">
        <form className="panel input-panel form-stack" noValidate onSubmit={submit}>
          <h2>{fields ? input?.label || t("input.title") : t("input.title")}</h2>
          {fields ? fields.map((field) => {
            const value = draft.fields.get(field.key) ?? "";
            const problem = validation ? fieldError(field, value) : "";
            const update = (value: string) => updateDraft({ ...draft, fields: new Map(draft.fields).set(field.key, value) });
            return <label key={field.key}>
              <span>{field.label}{field.required && <span className="required" aria-hidden="true"> *</span>}</span>
              {field.kind === "text" && field.maxLength > 250 ? <textarea dir="auto"
                rows={4} value={value} required={field.required} placeholder={field.placeholder}
                aria-invalid={!!problem} aria-describedby={problem ? `input-help-${field.key}` : undefined}
                disabled={starting} onChange={(event) => update(event.target.value)}
              /> : <input
                type="text" dir={field.kind === "url" ? "ltr" : "auto"} inputMode={field.kind === "url" ? "url" : "text"}
                value={value} required={field.required} placeholder={field.placeholder}
                aria-invalid={!!problem} aria-describedby={problem ? `input-help-${field.key}` : undefined}
                disabled={starting} onChange={(event) => update(event.target.value)}
              />}
              {problem && <span id={`input-help-${field.key}`} className="error-text">{problem}</span>}
            </label>;
          }) : <label>
            {input?.label || t("input.text")}
            <textarea dir="auto"
              rows={8} placeholder={input?.placeholder} value={draft.text} required={!!input}
              disabled={starting} onChange={(event) => updateDraft({ ...draft, text: event.target.value })}
            />
          </label>}
          {error && <Problem>{error}</Problem>}
          <div className="start-area">
            {pending && !starting && <p className="notice">{t("input.review")} <a href="#history">{t("input.history")}</a></p>}
            {!preparation.canStart && preparation.blockers.length > 0 && <div className="muted">
              <p>{t("input.before")}</p>
              <ul className="blockers">{preparation.blockers.map((blocker, index) => <li key={index}>{hostStatus(blocker)}</li>)}</ul>
            </div>}
            <label className="recording-choice">
              <input type="checkbox" checked={recordToolCalls} disabled={starting || pending}
                aria-describedby="recording-storage" onChange={(event) => setRecordToolCalls(event.target.checked)}
              />
              <span>{t("input.saveTools")}</span>
            </label>
            <p className="muted" id="recording-storage">
              {t("input.toolsWarning")}
            </p>
            {traceAllowed && <>
              <label className="recording-choice">
                <input type="checkbox" checked={recordPerfetto} disabled={starting || pending}
                  aria-describedby="perfetto-storage" onChange={(event) => setRecordPerfetto(event.target.checked)}
                />
                <span>{t("input.trace")}</span>
              </label>
              <p className="muted" id="perfetto-storage">
                {t("input.traceWarning")}
              </p>
            </>}
            <div className="actions">
              <button disabled={!ready || pending || starting}>{starting ? t("input.starting") : t("input.start")}</button>
              {ready && !starting && !pending && <span className="muted">{t("input.ready")}</span>}
            </div>
          </div>
        </form>
        <div className="panel-stack">
          <Models api={api} sha={sha} models={preparation.models} refresh={resource.refresh} setChanging={markChanging} />
          {preparation.connections.length > 0 && <section className="panel" aria-labelledby="connections-heading">
            <h2 id="connections-heading">{t("connection.title")}</h2>
            <ul className="requirements">{preparation.connections.map((connection) => {
              const defaults = preparation.flow.setup?.connections[connection.name];
              const selection = preparation.toolCheckIds?.[connection.name];
              const toolCheck = selection && connection.connected && !resource.error && !resource.loading &&
                <ConnectedTools key={selection} api={api} sha={sha} selection={selection} connection={connection} />;
              if (defaults?.auth === "anonymous") return <li key={connection.name}>
                <div className="requirement-heading">
                  <strong dir="auto">{connection.name}</strong>
                  <span className="pill ready">{t("connection.public")}</span>
                </div>
                <p className="subtle" dir="ltr">{connection.url}</p>
                {toolCheck}
              </li>;
              return <Connection
                key={connection.name} api={api} connection={connection} defaults={defaults} toolCheck={toolCheck}
                statusConfirmed={!resource.loading && !resource.error} refresh={resource.refresh} setChanging={markChanging}
              />;
            })}</ul>
          </section>}
        </div>
      </div>
    </>}
  </>;
}
