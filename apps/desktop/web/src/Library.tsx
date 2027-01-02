import { useNotice, t } from "./i18n";
import { CaseReport } from "./CaseReport";
import { useCallback, useState, type FormEvent } from "react";
import { flowPath, json, message, type Revision, type Api, type Flow, type Run } from "./api";
import { flowHref, PageTitle, Problem, ReadFailure, runHref, runLabel, useResource } from "./common";
import type { PendingStart } from "./session";

export function Library({ flows, revisions, api, refresh }: {
  flows: Flow[]; revisions: Revision[]; api: Api; refresh: () => void;
}) {
  const [error, setError] = useNotice();
  const [saving, setSaving] = useState(false);
  async function activate(revision: Revision) {
    setSaving(true);
    setError("");
    try {
      await api(flowPath(revision.flowSha256) + "/activate", json("POST", { installationSha256: revision.installationSha256 }));
      refresh();
    } catch (failure) {
      setError(message(failure));
    } finally {
      setSaving(false);
    }
  }
  const choices = new Map(revisions.map((r) => [r.flowSha256, r]));
  const sorted = flows.filter((f) => choices.get(f.sha256)?.active !== false).sort((a, b) =>
    Number(b.id === "text-summary") - Number(a.id === "text-summary") ||
    a.title.localeCompare(b.title),
  );

  return <>
    <PageTitle
      title={t("library.title")}
      description={t("library.description")}
      actions={<a className="button secondary" href="#import">{t("library.import")}</a>}
    />
    {error && <p role="alert">{error}</p>}
    {sorted.length ? (
      <ul className="flow-grid">
        {sorted.map((flow) => (
          <li className={`panel flow-card${flow.id === "text-summary" ? " featured" : ""}`} key={flow.sha256}>
            <div>
              <h2 dir="auto"><a href={flowHref(flow.sha256)}>{flow.title}</a></h2>
              {flow.description && <p dir="auto">{flow.description}</p>}
            </div>
            {choices.get(flow.sha256)?.active && <details>
              <summary>{t("library.revisions")}</summary>
              <p>{t("library.revisionHint")}</p>
              {revisions.filter((r) => r.flowId === flow.id).sort((a, b) => b.version - a.version).map((r) =>
                <div key={r.flowSha256} className="revision-choice">
                  <a dir="auto" href={flowHref(r.flowSha256)}>{flows.find((f) => f.sha256 === r.flowSha256)?.title} · v{r.version} · {r.installationSha256.slice(0, 12)}</a>
                  {r.active ? <strong>{t("library.active")}</strong> :
                    <button className="secondary" disabled={saving} onClick={() => void activate(r)}>{t("library.activate")}</button>}
                </div>)}
            </details>}
            <div className="card-footer">
              {flow.version && <span>{t("library.version", { version: flow.version })}</span>}
              <a className="button secondary" href={flowHref(flow.sha256)} aria-label={t("library.open", { name: flow.title })}>
                {t("library.openFlow")} <span aria-hidden="true">↗</span>
              </a>
            </div>
          </li>
        ))}
      </ul>
    ) : <div className="panel"><p>{t("library.empty")}</p></div>}
  </>;
}

export function ImportFlow({ api, installed }: { api: Api; installed: (flow: Flow) => void }) {
  const [file, setFile] = useState<File>();
  const [error, setError] = useNotice();
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!file || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await api<{ flow: Flow }>("/flows/import", {
        method: "POST",
        headers: { "Content-Type": "application/x-tar" },
        body: file,
      });
      installed(result.flow);
    } catch (error) {
      setError(message(error));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <a className="back" href="#"><span aria-hidden="true" className="back-arrow">←</span> {t("library.title")}</a>
    <PageTitle title={t("import.title")} description={t("import.description")} />
    <form onSubmit={submit} className="panel form-stack narrow">
      <p className="muted">{t("import.trust")}</p>
      <label>{t("import.bundle")}
        <input type="file" accept=".tar,application/x-tar" required disabled={busy} onChange={(event) => setFile(event.target.files?.[0])} />
      </label>
      {error && <Problem>{error}</Problem>}
      <div className="actions"><button disabled={!file || busy}>{busy ? t("import.importing") : t("import.import")}</button></div>
    </form>
  </>;
}

const pollHistory = () => 5000;

export function History({
  api,
  flows,
  pending,
  clearPending,
}: {
  api: Api;
  flows: Flow[];
  pending: PendingStart | null;
  clearPending: () => void;
}) {
  const load = useCallback((signal: AbortSignal) => api<{ runs: Run[] }>("/runs", { signal }), [api]);
  const history = useResource(load, pollHistory);
  const [confirm, setConfirm] = useState(false);

  return <>
    <PageTitle title={t("history.title")} description={t("history.description")} />
    {pending && <section className="notice" aria-labelledby="start-review">
      <h2 id="start-review">{t("history.unconfirmed")}</h2>
      <p>{t("history.review")}</p>
      {confirm ? <>
        <p>{t("history.mayRepeat")}</p>
        <div className="actions">
          <button type="button" className="secondary" disabled={!history.value || !!history.error} onClick={clearPending}>{t("history.allow")}</button>
          <button type="button" className="quiet" onClick={() => setConfirm(false)}>{t("history.block")}</button>
        </div>
      </> : <button type="button" className="secondary" disabled={!history.value || !!history.error} onClick={() => setConfirm(true)}>{t("history.reviewed")}</button>}
    </section>}
    <CaseReport />
    {history.loading && <p role="status">{t("history.loading")}</p>}
    {history.error && <ReadFailure text={history.error} retry={history.refresh} />}
    {history.value && (history.value.runs.length ? (
      <ul className="panel rows">
        {history.value.runs.map((run) => (
          <li key={run.id} className="list-row">
            <a dir="auto" href={runHref(run.id)}>{flows.find((flow) => flow.sha256 === run.flowSha256)?.title ?? t("history.saved")}</a>
            <div className="actions">
              {run.replayOf && <a className="pill" href={runHref(run.id)}>{t("replay.title")}</a>}
              {run.recordedTools && <a className="pill" href={runHref(run.id)}>{t("replay.recorded")}</a>}
              <span className={`pill ${run.phase}`}>{runLabel(run)}</span>
            </div>
          </li>
        ))}
      </ul>
    ) : <div className="panel"><p>{t("history.empty")}</p></div>)}
  </>;
}
