import { useCallback, useState } from "react";
import { runPath, type Api, type Run } from "./api";
import { flowHref, Problem, ReadFailure, runHref, useResource } from "./common";
import { t, useNotice, type Notice } from "./i18n";
import "./replay.css";

export interface ReplayRequest {
  sourceRunId: string;
  sourceJournalSha256: string;
  flowSha256: string;
  installationSha256: string;
}

export type StartReplay = (request: ReplayRequest) => Promise<Notice>;

interface Model {
  slot: string;
  engine: string;
  sha256: string;
  ctx: number;
  temperature: number;
  topP: number;
}

interface Identity {
  entryFlowSha256: string;
  installationSha256: string;
  journalSha256?: string;
}

interface Preview extends Identity {
  journalSha256: string;
  input: string;
  incomplete: boolean;
  uncertainMutation: boolean;
  modelsReady: boolean;
  models: Model[];
  revisions: { title: string; version: number; flowSha256: string; installationSha256: string }[];
}

interface Transition {
  seq: number;
  plan: string;
  from: string;
  to: string;
  key: string;
  resumeAt: string | null;
}

interface RequestLocation {
  seq: number;
  node: string;
  slot: string;
  requestPromptSha256?: string;
  grammarSha256?: string | null;
}

interface Summary {
  runId: string;
  entryFlowSha256: string;
  journalSha256: string;
  outcome: "succeeded" | "failed" | "cancelled" | "partial";
  modelCalls: number;
  finishReasons: Record<string, number>;
  tokensIn: number | null;
  tokensOut: number | null;
  modelMs: number | null;
  route: Transition[];
  requests: (RequestLocation & {
    tokensIn: number | null; tokensOut: number | null; ms: number | null; finishReason: string;
  })[];
}

interface Tool {
  server: string;
  tool: string;
  argsSha256?: string;
  actualArgsSha256?: string;
}

interface Stop extends Tool {
  node: string;
  seq: number;
  reason: "changed-arguments" | "exhausted" | "absent" | "unavailable";
}

interface Change<T> {
  position: number;
  source: T | null;
  replay: T | null;
}

interface Comparison {
  source: Summary;
  replay: Summary;
  matchedResults: number;
  unusedSourceResults: number;
  simulatedMutations: number;
  sourceUncertainMutation: boolean;
  promptPinsAvailable: boolean;
  firstReplayStop: Stop | null;
  firstToolDifference: Change<Tool> | null;
  firstTransitionDifference: Change<Transition> | null;
  firstRequestDifference: Change<RequestLocation> | null;
  sourceCalls: (Tool & { requestSeq: number; resultSeq: number | null })[];
  matches: { sourceRequestSeq: number; replayResultSeq: number; simulatedMutation: boolean }[];
}

interface Result {
  comparison: Comparison;
  sourceReport: string | null;
  replayReport: string | null;
  sourceInstallationSha256: string;
  replayInstallationSha256: string;
  models: Model[];
}

function Pins({ entryFlowSha256, installationSha256, journalSha256 }: Identity) {
  return <dl className="replay-pins">
    <dt>{t("replay.entry")}</dt><dd><code dir="ltr">{entryFlowSha256}</code></dd>
    <dt>{t("replay.installation")}</dt><dd><code dir="ltr">{installationSha256}</code></dd>
    {journalSha256 && <><dt>{t("replay.journal")}</dt><dd><code dir="ltr">{journalSha256}</code></dd></>}
  </dl>;
}

function Models({ models }: { models: Model[] }) {
  if (!models.length) return <p className="muted">{t("model.none")}</p>;
  return <ul className="requirements">{models.map((model) => <li key={model.slot}>
    <strong><bdi>{model.slot}</bdi> · <bdi>{model.engine}</bdi></strong>
    <code dir="ltr">{model.sha256}</code>
    <p>{t("replay.settings", { context: model.ctx, temperature: model.temperature, topP: model.topP })}</p>
  </li>)}</ul>;
}

function Setup({ api, id, start }: { api: Api; id: string; start: StartReplay }) {
  const load = useCallback((signal: AbortSignal) =>
    api<Preview>(`${runPath(id)}/replay`, { signal }), [api, id]);
  const { value, loading, error, refresh } = useResource(load);
  const [selected, select] = useState("");
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useNotice();
  if (error) return <ReadFailure text={error} retry={refresh} />;
  if (loading || !value) return <p role="status">{t("replay.verify")}</p>;
  const revision = value.revisions.find((candidate) => candidate.installationSha256 === selected);
  return <form className="form-stack" onSubmit={async (event) => {
    event.preventDefault();
    if (!revision || sending || !value.modelsReady) return;
    setSending(true);
    setProblem("");
    try {
      setProblem(await start({
        sourceRunId: id,
        sourceJournalSha256: value.journalSha256,
        flowSha256: revision.flowSha256,
        installationSha256: revision.installationSha256,
      }));
    } finally {
      setSending(false);
    }
  }}>
    <p>{t("replay.intro")}</p>
    <div className="replay-pair">
      <div>
        <h3>{t("replay.input")}</h3>
        <div className="report-text replay-input" dir="auto">{value.input || "—"}</div>
      </div>
      <div className="panel-stack">
        <label>{t("replay.revision")}
          <select required value={selected} disabled={sending} onChange={(event) => {
            select(event.target.value);
            setProblem("");
          }}>
            <option value="">{t("replay.select")}</option>
            {value.revisions.map((candidate) =>
              <option dir="auto" key={candidate.installationSha256} value={candidate.installationSha256}>
                {candidate.title} · {t("library.version", { version: candidate.version })} · {candidate.installationSha256.slice(0, 12)}
                {candidate.installationSha256 === value.installationSha256 && ` · ${t("replay.current")}`}
              </option>)}
          </select>
        </label>
        <a href="#import">{t("library.import")}</a>
      </div>
    </div>
    {value.incomplete && <p className="notice">{t("replay.incomplete")}</p>}
    {value.uncertainMutation && <p className="notice">{t("replay.uncertain")}</p>}
    <div className="replay-pair">
      <div><h3>{t("replay.current")}</h3><Pins {...value} /></div>
      {revision && <div><h3>{t("replay.revision")}</h3>
        <Pins entryFlowSha256={revision.flowSha256} installationSha256={revision.installationSha256} />
      </div>}
    </div>
    <h3>{t("ui.localModels")}</h3>
    <Models models={value.models} />
    {!value.modelsReady && <ReadFailure text={t("request.replayModels")} retry={refresh} />}
    <p className="muted">{t("replay.private")}</p>
    {problem && <Problem>{problem}</Problem>}
    <div className="actions">
      <button disabled={!revision || sending || !value.modelsReady}>{sending ? t("input.starting") : t("replay.start")}</button>
      {(problem || !value.modelsReady) && <a href={flowHref(value.entryFlowSha256)}>{t("inspect.prepare")}</a>}
    </div>
  </form>;
}

function transition(step: Transition) {
  return `${step.plan} / ${step.from} → ${step.to} · ${step.key}${step.resumeAt ? " → " + step.resumeAt : ""}`;
}

function toolKey(call: Tool) {
  if (!call.server || !call.tool) return "—";
  return `${call.server}.${call.tool} · ${call.actualArgsSha256 ?? call.argsSha256 ?? "—"}`;
}

function Difference<T>({ title, change, show }: { title: string; change: Change<T>; show: (step: T) => string }) {
  return <div className="replay-difference">
    <h3>{title}</h3>
    <div className="replay-pair">
      <div><small>{t("replay.source")}</small><p><code dir="ltr">{change.source ? show(change.source) : "—"}</code></p></div>
      <div><small>{t("replay.title")}</small><p><code dir="ltr">{change.replay ? show(change.replay) : "—"}</code></p></div>
    </div>
  </div>;
}

function Differences({ data }: { data: Comparison }) {
  const { firstReplayStop: stop, firstTransitionDifference: route,
    firstRequestDifference: request, firstToolDifference: tool } = data;
  const reasons = {
    "changed-arguments": "replay.changed", exhausted: "replay.exhausted",
    absent: "replay.absent", unavailable: "replay.unavailable",
  } as const;
  return <div className="panel-stack">
    <h2>{t("replay.divergence")}</h2>
    {stop && <div className="notice problem">
      <strong>{t("replay.stopAt", { node: stop.node, event: stop.seq })}</strong>
      <span>{t(reasons[stop.reason])}</span>
      {stop.tool && <code dir="ltr">{toolKey(stop)}</code>}
    </div>}
    {!data.promptPinsAvailable && <p className="notice">{t("replay.noPins")}</p>}
    {request && <Difference change={request} title={t("replay.modelDiff", { position: request.position })}
      show={(r) => `#${r.seq} · ${r.node} / ${r.slot} · requestPromptSha256 ${r.requestPromptSha256 ?? "—"} · grammarSha256 ${r.grammarSha256 ?? "—"}`} />}
    {tool && <Difference change={tool} title={t("replay.toolDiff", { position: tool.position })} show={toolKey} />}
    {route && <Difference change={route} title={t("replay.routeDiff", { position: route.position })} show={transition} />}
    {!stop && !request && !tool && !route && data.promptPinsAvailable && <p>{t("replay.noDiff")}</p>}
  </div>;
}

function RunSummary({ title, run, report }: { title: string; run: Summary; report: string | null }) {
  const outcomes = {
    succeeded: "run.completed", failed: "run.failed", cancelled: "run.cancelled", partial: "replay.partial",
  } as const;
  return <section className="replay-summary panel-stack">
    <h3>{title}</h3>
    <dl className="replay-measures">
      <dt>{t("replay.outcome")}</dt><dd>{t(outcomes[run.outcome])}</dd>
      <dt>{t("replay.modelCalls")}</dt><dd>{run.modelCalls}</dd>
      <dt>{t("replay.tokensIn")}</dt><dd>{run.tokensIn ?? "—"}</dd>
      <dt>{t("replay.tokensOut")}</dt><dd>{run.tokensOut ?? "—"}</dd>
      <dt>{t("replay.modelTime")}</dt><dd>{run.modelMs ?? "—"}</dd>
      <dt>{t("replay.finishes")}</dt>
      <dd dir="ltr">{Object.entries(run.finishReasons).map(([reason, count]) => `${reason} × ${count}`).join(", ") || "—"}</dd>
    </dl>
    <div>
      <strong>{t("run.report")}</strong>
      {report ? <div className="report-text" dir="auto">{report}</div> : <p className="muted">{t("replay.noReport")}</p>}
    </div>
    {!!run.route.length && <details><summary>{t("replay.route")} · {run.route.length}</summary>
      <ol className="replay-list" dir="ltr">{run.route.map((step) => <li key={step.seq}>{transition(step)}</li>)}</ol>
    </details>}
    {!!run.requests.length && <details><summary>{t("replay.modelCalls")} · {run.modelCalls}</summary>
      <ol className="replay-list">{run.requests.map((request) => <li key={request.seq}>
        <code dir="ltr">#{request.seq} · {request.node} / {request.slot} · {request.finishReason}</code>
        <p className="subtle">{t("replay.tokensIn")} {request.tokensIn ?? "—"} · {t("replay.tokensOut")} {request.tokensOut ?? "—"} · {t("replay.modelTime")} {request.ms ?? "—"}</p>
      </li>)}</ol>
    </details>}
  </section>;
}

interface TextPreview {
  text: string | null;
  truncated: boolean;
}

function Content({ label, preview }: { label: string; preview: TextPreview | null }) {
  return <div>
    <strong>{label}</strong>
    {preview?.text != null
      ? <pre className="source">{preview.text}</pre>
      : <p>{t("inspect.unavailable")}</p>}
    {preview?.truncated && <p className="notice">{t("replay.truncated")}</p>}
  </div>;
}

function CallDetail({ api, id, seq }: { api: Api; id: string; seq: number }) {
  const load = useCallback((signal: AbortSignal) => api<{
    arguments: TextPreview | null; result: TextPreview | null;
  }>(`${runPath(id)}/recorded-calls/${seq}`, { signal }), [api, id, seq]);
  const { value, loading, error, refresh } = useResource(load);
  if (error) return <ReadFailure text={error} retry={refresh} />;
  if (loading || !value) return <p role="status">{t("replay.verify")}</p>;
  return <div className="replay-pair">
    <Content label={t("replay.arguments")} preview={value.arguments} />
    <Content label={t("replay.result")} preview={value.result} />
  </div>;
}

const pageSize = 10;

function Calls({ api, data }: { api: Api; data: Comparison }) {
  const [offset, setOffset] = useState(0);
  const [open, reveal] = useState<number>();
  const calls = data.sourceCalls;
  const matches = new Map(data.matches.map((item) => [item.sourceRequestSeq, item]));
  if (!calls.length) return null;
  function move(next: number) {
    reveal(undefined);
    setOffset(next);
  }
  return <div className="panel-stack">
    <h2>{t("replay.calls")}</h2>
    <ul className="requirements">{calls.slice(offset, offset + pageSize).map((call) => {
      const match = matches.get(call.requestSeq);
      const active = open === call.requestSeq;
      return <li key={call.requestSeq}>
        <div className="section-heading">
          <strong><bdi>{call.server}.{call.tool}</bdi></strong>
          {match?.simulatedMutation && <span className="pill">{t("replay.simulated")}</span>}
          <button className="secondary compact" aria-expanded={active}
            onClick={() => reveal(active ? undefined : call.requestSeq)}>
            {t(active ? "replay.hide" : "replay.reveal")}
          </button>
        </div>
        <p>{t("replay.events", {
          request: call.requestSeq, result: call.resultSeq ?? "—", replay: match?.replayResultSeq ?? "—",
        })}</p>
        <code className="subtle" dir="ltr">{call.argsSha256}</code>
        {active && <CallDetail api={api} id={data.source.runId} seq={call.requestSeq} />}
      </li>;
    })}</ul>
    {calls.length > pageSize && <div className="actions">
      <button className="secondary compact" disabled={offset === 0}
        onClick={() => move(offset - pageSize)}>{t("replay.previous")}</button>
      <span dir="ltr">{offset + 1}–{Math.min(offset + pageSize, calls.length)} / {calls.length}</span>
      <button className="secondary compact" disabled={offset + pageSize >= calls.length}
        onClick={() => move(offset + pageSize)}>{t("replay.next")}</button>
    </div>}
  </div>;
}

function ComparisonView({ api, id }: { api: Api; id: string }) {
  const load = useCallback((signal: AbortSignal) => api<Result>(`${runPath(id)}/comparison`, { signal }), [api, id]);
  const { value, error, loading, refresh } = useResource(load);
  if (error) return <ReadFailure text={error} retry={refresh} />;
  if (loading || !value) return <p role="status">{t("replay.comparing")}</p>;
  const data = value.comparison;
  return <>
    <p>{t("replay.coverage", {
      matched: data.matchedResults, unused: data.unusedSourceResults, writes: data.simulatedMutations,
    })}</p>
    {data.sourceUncertainMutation && <p className="notice">{t("replay.uncertain")}</p>}
    <Differences data={data} />
    <p className="muted">{t("replay.explain")}</p>
    <div className="replay-pair">
      <RunSummary title={t("replay.source")} run={data.source} report={value.sourceReport} />
      <RunSummary title={t("replay.title")} run={data.replay} report={value.replayReport} />
    </div>
    <details>
      <summary>{t("replay.details")}</summary>
      <div className="replay-pair">
        <div><h3>{t("replay.source")}</h3><Pins {...data.source} installationSha256={value.sourceInstallationSha256} /></div>
        <div><h3>{t("replay.title")}</h3><Pins {...data.replay} installationSha256={value.replayInstallationSha256} /></div>
      </div>
      <Models models={value.models} />
    </details>
    <Calls api={api} data={data} />
  </>;
}

export function ReplayPanel({ api, run, start }: { api: Api; run: Run; start: StartReplay }) {
  const [open, setOpen] = useState(false);
  if (run.replayOf) {
    const closed = !run.workerActive && (run.phase === "succeeded" || run.phase === "failed");
    return <section className="panel panel-stack replay" aria-labelledby="replay-heading">
      <div className="section-heading">
        <h2 id="replay-heading">{t(closed ? "replay.compare" : "replay.title")}</h2>
        <a href={runHref(run.replayOf)}>{t("replay.source")}</a>
      </div>
      {closed ? <ComparisonView api={api} id={run.id} />
        : <p>{t(!run.workerActive ? "replay.interrupted" : run.phase === "paused" ? "replay.paused" : "replay.running")}</p>}
    </section>;
  }
  if (!run.recordedTools) return <p className="subtle">{t("replay.missing")}</p>;
  return <section className="panel panel-stack replay" aria-labelledby="replay-heading">
    <div className="section-heading">
      <h2 id="replay-heading">{t("replay.recorded")}</h2>
      <button className="secondary" onClick={() => setOpen(!open)} aria-expanded={open}>
        {t(open ? "replay.close" : "replay.open")}
      </button>
    </div>
    {open && <Setup api={api} id={run.id} start={start} />}
  </section>;
}
