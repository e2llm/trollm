import { t } from "./i18n";
import { useCallback, useState } from "react";
import { flowPath, type Api, type Inspection, type InspectionNode } from "./api";
import { flowHref, PageTitle, ReadFailure, useResource } from "./common";

function ToolPermissions({ tools }: { tools?: string[] }) {
  if (!Array.isArray(tools)) {
    return <p className="muted">{t("inspect.noPermissions")}</p>;
  }
  return <>
    <p>{t("inspect.tools")}</p>
    {tools.length ? <ul>{tools.map((tool, index) => <li key={index}>{tool}</li>)}</ul> :
      <p className="muted">{t("inspect.none")}</p>}
  </>;
}

function StepDetails({ node, inspection }: { node: InspectionNode; inspection: Inspection }) {
  if (node.kind === "foreach") {
    const body = node.body?.flowRef;
    const between = node.between?.flowRef;
    return <>
      {body ? <p>
        {t("inspect.perItem")} · {body}
        {!inspection.plans.some((plan) => plan.id === body) && <span className="muted"> · {t("inspect.unavailable")}</span>}
      </p> : <p className="muted">{t("inspect.noPerItem")}</p>}
      {between && <p>
        {t("inspect.between")} · {between}
        {!inspection.plans.some((plan) => plan.id === between) && <span className="muted"> · {t("inspect.unavailable")}</span>}
      </p>}
    </>;
  }
  if (node.kind === "end") {
    return <p>{t("inspect.end")}{node.outcome && <> · {node.outcome}</>}</p>;
  }
  if (node.kind !== "task") {
    return <p className="muted">{t("inspect.noDetails")}</p>;
  }

  const tasks = inspection.registry?.tasks;
  const task = node.taskRef && tasks && Object.hasOwn(tasks, node.taskRef) ? tasks[node.taskRef] : undefined;
  return <>
    {node.taskRef && <p>{t("inspect.task")} · {node.taskRef}</p>}
    {task?.model && <p>{t("inspect.model")} · {task.model}</p>}
    {task?.prompt && <p>{t("inspect.prompt")} · {task.prompt}</p>}
    <ToolPermissions tools={task?.tools} />
    {node.promptSupplement && <pre>{node.promptSupplement}</pre>}
  </>;
}

export function Inspect({ api, sha, title }: { api: Api; sha: string; title: string }) {
  const load = useCallback((signal: AbortSignal) => api<Inspection>(`${flowPath(sha)}/inspect`, { signal }), [api, sha]);
  const resource = useResource(load);
  const [path, setPath] = useState("");
  const document = resource.value;
  const source = document?.files.find((file) => file.path === path);

  return <>
    <a className="back" href={flowHref(sha)}><span aria-hidden="true" className="back-arrow">←</span> {t("inspect.prepare")}</a>
    <PageTitle title={t("inspect.title")} description={title} />
    {resource.loading && !document && <p role="status">{t("inspect.loading")}</p>}
    {resource.error && <ReadFailure text={resource.error} retry={resource.refresh} />}
    {document && <div className="panel-stack">
      {document.diagnostics.length > 0 && <section className="panel">
        <h2>{t("inspect.notes")}</h2>
        <ul>{document.diagnostics.map(({ level, message, path }, index) => <li key={index} dir="auto">
          <strong>{level}</strong> · {message} {path && <small>({path})</small>}
        </li>)}</ul>
      </section>}
      <section className="panel">
        <h2>{t("inspect.steps")}</h2>
        {document.plans.length === 0 && <p className="muted">{t("inspect.noSteps")}</p>}
        {document.plans.map((plan) => <div className="inspection-plan" key={plan.id}>
          <h3 dir="auto">{plan.id}</h3>
          <ul className="requirements">
            {Object.entries(plan.nodes).map(([id, node]) => <li key={id}>
              <details>
                <summary><bdi>{id}</bdi>{id === plan.entryStep && <span className="subtle"> · {t("inspect.entry")}</span>}</summary>
                <div className="inspection-detail"><StepDetails node={node} inspection={document} /></div>
              </details>
            </li>)}
          </ul>
        </div>)}
      </section>
      {document.files.length > 0 && <section className="panel form-stack">
        <h2>{t("inspect.source")}</h2>
        <label>{t("inspect.file")}
          <select value={path} onChange={(event) => setPath(event.target.value)}>
            <option value="">{t("inspect.choose")}</option>
            {document.files.map((file) => <option key={file.path} value={file.path}>{file.path}</option>)}
          </select>
        </label>
        {source && (source.content === null
          ? <p className="muted">{t("inspect.noSource")}</p>
          : <pre className="source" tabIndex={0} aria-label={source.path}>{source.content}</pre>)}
      </section>}
    </div>}
  </>;
}
