import {
  useNotice,
  notice,
  NoticeError,
  t,
  useLanguage,
  menu,
  LanguagePicker,
} from "./i18n";
import { Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import fuzz from "./trollm_fuzz.webp";
import {
  type Comment,
  type Inspection,
  type RecordValue,
  compare,
  defaultFailureNodes,
  isPresentation,
  bindingReferences,
  feedback,
  inspectFiles,
  nodesOf,
  pretty,
  promptPath,
  promptUses,
  qualified,
  request,
  taskUses,
  taskExecutionLabel,
} from "./model";
import { inspectBundle, inspectLocal } from "./editor";
import "./style.css";
const Graph = lazy(() => import("./Graph"));

const themeKey = "trollm.flow-review.theme";

export function ColorTheme() {
  const [theme, setTheme] = useState(() => {
    try {
      const saved = localStorage.getItem(themeKey);
      if (saved === "light" || saved === "dark") return saved;
    } catch {
      // Private browsing may restrict persistent preferences.
    }
    return "system";
  });
  useEffect(() => {
    document.documentElement.dataset.theme = theme;
  }, [theme]);
  return (
    <label className="theme-control" title={t("ui.theme")}>
      <select
        aria-label={t("ui.theme")}
        value={theme}
        onChange={(event) => {
          const value = event.target.value;
          setTheme(value);
          try {
            if (value === "system") localStorage.removeItem(themeKey);
            else localStorage.setItem(themeKey, value);
          } catch {
            // Keep the choice for this tab.
          }
        }}
      >
        <option value="system">{t("ui.system")}</option>
        <option value="light">{t("ui.light")}</option>
        <option value="dark">{t("ui.dark")}</option>
      </select>
    </label>
  );
}

function Detail({ title, value }: { title: string; value: unknown }) {
  return (
    <details>
      <summary>{title}</summary>
      <pre>{typeof value === "string" ? value : pretty(value)}</pre>
    </details>
  );
}
function Download({
  text,
  name,
  label,
}: {
  text: string;
  name: string;
  label: string;
}) {
  return (
    <button
      onClick={() => {
        const url = URL.createObjectURL(
          new Blob([text], { type: "text/markdown;charset=utf-8" }),
        );
        const a = document.createElement("a");
        a.href = url;
        a.download = name;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }}
    >
      {label}
    </button>
  );
}
export function App({ local = false }: { local?: boolean }) {
  const language = useLanguage();
  const inspectSources = local ? inspectLocal : inspectFiles;
  const [connected, setConnected] = useState(false);
  const [inspectorTab, setInspectorTab] = useState<
    "node" | "package" | "source" | "feedback" | "changes"
  >("node");
  const inspectorScroll = useRef<HTMLDivElement>(null);
  const [doc, setDoc] = useState<Inspection | null>(null),
    [baseline, setBaseline] = useState<Inspection | null>(null),
    [catalog, setCatalog] = useState<
      { id: string; name: string; kind: string }[]
    >([]),
    [busy, setBusy] = useState(false),
    [error, setError] = useNotice(),
    [selected, setSelected] = useState(""),
    [flow, setFlow] = useState(""),
    [phase, setPhase] = useState(""),
    [search, setSearch] = useState(""),
    [count, setCount] = useState(100),
    [comments, setComments] = useState<Comment[]>([]),
    [draft, setDraft] = useState({
      revision: "",
      target: "package",
      excerpt: "",
      text: "",
    }),
    [source, setSource] = useState(""),
    [roots, setRoots] = useState({ entryFlow: "", taskRegistry: "" });
  const { target, excerpt, text: comment } = draft;
  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(
        e instanceof NoticeError
          ? e.notice
          : e instanceof Error
            ? e.message
            : String(e),
      );
    } finally {
      setBusy(false);
    }
  };
  const accept = (next: Inspection) => {
    if (next.format !== "trollm.flow-review.v1")
      throw new NoticeError(notice("review.format"));
    if (next.presentation && !isPresentation(next.presentation))
      next = {
        ...next,
        presentation: null,
        unassignedNodes: nodesOf(next).map(({ flow, node }) => ({
          flow,
          node,
        })),
        diagnostics: [
          ...next.diagnostics,
          {
            level: "warning",
            code: "presentation-browser-shape",
            message: t("review.metadata"),
          },
        ],
      };
    setDoc(next);
    const initialPlan =
      next.plans.find((p) => p.path === next.entryFlow) ?? next.plans[0];
    const initialPhase = next.presentation?.phases.find((p) =>
      p.nodes.some(
        (n) => n.flow === initialPlan?.id && n.node === initialPlan?.entryStep,
      ),
    );
    setFlow(initialPlan?.id ?? "");
    setPhase(initialPhase ? `@authored:${initialPhase.id}` : "");
    setSelected(initialPlan?.entryStep ?? "");
    setCount(100);
    setSearch("");
    setInspectorTab(!next.valid ? "package" : baseline ? "changes" : "node");
    setSource("");
    setDraft((current) =>
      current.text.trim()
        ? current
        : {
            revision: next.packageId,
            target: "package",
            excerpt: next.name,
            text: "",
          },
    );
    setRoots({
      entryFlow: next.entryFlow ?? "",
      taskRegistry: next.taskRegistry ?? "",
    });
  };
  const loadCatalog = async () => {
    setConnected(false);
    const result = await request<{ packages: typeof catalog }>("/api/packages");
    if (!Array.isArray(result.packages))
      throw new NoticeError(notice("review.noCatalog"));
    setCatalog(result.packages);
    setConnected(true);
  };
  useEffect(() => {
    if (!local) loadCatalog().catch(() => setError(notice("review.server")));
  }, [local]);
  const plan = doc?.plans.find((p) => p.id === flow),
    node = plan?.nodes[selected],
    task =
      typeof node?.taskRef === "string"
        ? doc?.registry?.tasks[node.taskRef]
        : undefined;
  const path = promptPath(doc?.registry ?? null, task),
    prompt = doc?.files.find((f) => f.path === path);
  const allNodes = useMemo(() => (doc ? nodesOf(doc) : []), [doc]);
  const filtered = useMemo(
    () =>
      allNodes.filter(
        (n) =>
          n.flow === flow &&
          (!phase ||
            (phase === "@unassigned"
              ? doc?.unassignedNodes
              : doc?.presentation?.phases.find((p) => p.id === phase.slice(10))
                  ?.nodes
            )?.some((r) => qualified(r) === qualified(n))) &&
          `${n.node} ${n.value.taskRef ?? ""}`
            .toLowerCase()
            .includes(search.toLowerCase()),
      ),
    [allNodes, doc, flow, phase, search],
  );
  const visible = useMemo(
    () => filtered.slice(0, count).map((n) => n.node),
    [filtered, count],
  );
  const defaultFailures = useMemo(
    () => (plan ? defaultFailureNodes(plan, visible) : []),
    [plan, visible],
  );
  const changes = useMemo(
    () => (doc && baseline ? compare(baseline, doc) : []),
    [doc, baseline, language],
  );
  const anchor = (name: string, value: unknown) => {
    setDraft((current) =>
      current.text.trim()
        ? current
        : {
            revision: doc?.packageId ?? "",
            target: name,
            excerpt: typeof value === "string" ? value : pretty(value),
            text: "",
          },
    );
  };
  const selectNode = (id: string) => {
    if (!plan || !Object.hasOwn(plan.nodes, id)) return;
    if (!visible.includes(id)) {
      // A boundary card or binding can lead to a node outside this phase/filter.
      const destination = doc?.presentation?.phases.find((p) =>
        p.nodes.some((n) => n.flow === plan.id && n.node === id),
      );
      setPhase(destination ? `@authored:${destination.id}` : "");
      setSearch("");
      const destinationNodes = destination
        ? new Set(
            destination.nodes
              .filter((n) => n.flow === plan.id)
              .map((n) => n.node),
          )
        : null;
      const ids = Object.keys(plan.nodes).filter(
        (nodeId) => !destinationNodes || destinationNodes.has(nodeId),
      );
      setCount(Math.max(100, Math.ceil((ids.indexOf(id) + 1) / 100) * 100));
    }
    setSelected(id);
    setInspectorTab("node");
    if (plan) anchor(`node:${plan.id}/${id}`, plan.nodes[id]);
  };
  const importFiles = (files: FileList | null) => {
    if (!files?.length) return;
    void run(async () => {
      const entries = Array.from(files);
      if (entries.length === 1 && entries[0].name.endsWith(".tar")) {
        accept(
          local
            ? await inspectBundle(entries[0])
            : await request<Inspection>("/api/upload", {
                method: "POST",
                headers: { "Content-Type": "application/octet-stream" },
                body: entries[0],
              }),
        );
        return;
      }
      if (
        entries.length > 1024 ||
        entries.reduce((n, f) => n + f.size, 0) > (local ? 2 : 32) * 1024 * 1024
      )
        throw new NoticeError(
          notice(local ? "review.localLimit" : "review.serverLimit"),
        );
      const relative = entries.map((f) => f.webkitRelativePath || f.name);
      const root = relative.every(
        (p) => p.includes("/") && p.split("/")[0] === relative[0].split("/")[0],
      );
      const texts = await Promise.all(
        entries.map(async (f, i) => ({
          path: root ? relative[i].split("/").slice(1).join("/") : relative[i],
          content: await f.text(),
        })),
      );
      accept(await inspectSources(texts));
    });
  };
  const phaseSelect = (id: string) => {
    setPhase(id);
    setSearch("");
    setCount(100);
    const selectedPhase = id.startsWith("@authored:")
      ? doc?.presentation?.phases.find((p) => p.id === id.slice(10))
      : undefined;
    const ref = selectedPhase?.nodes[0];
    if (ref) setFlow(ref.flow);
    setSelected(ref?.node ?? "");
    setInspectorTab("node");
    anchor(
      selectedPhase
        ? `phase:${selectedPhase.id}`
        : id === "@unassigned"
          ? "unassigned-nodes"
          : "package",
      selectedPhase ??
        (id === "@unassigned" ? doc?.unassignedNodes : doc?.name),
    );
  };
  const commentOn = (name: string, value: unknown) => {
    anchor(name, value);
    setInspectorTab("feedback");
  };
  const openSource = (path: string) => {
    setSource(path);
    setInspectorTab("source");
  };
  const activePhase = doc?.presentation?.phases.find(
    (p) => phase === `@authored:${p.id}`,
  );
  useEffect(() => {
    if (inspectorScroll.current) inspectorScroll.current.scrollTop = 0;
  }, [selected, flow, source, inspectorTab]);
  return (
    <>
      <header className="review-tools">
        <div className="brand">
          <img src={fuzz} alt="" width={44} height={44} />
          trollm <span>{t("review.title")}</span>
        </div>
        <div className="header-actions">
          <label className="file-button">
            {t("review.open")}
            <input
              aria-label={t("review.openLabel")}
              disabled={busy || (!local && !connected)}
              type="file"
              multiple
              onChange={(e) => {
                importFiles(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
          <label className="file-button">
            {t("review.folder")}
            <input
              aria-label={t("review.folder")}
              disabled={busy || (!local && !connected)}
              type="file"
              multiple
              {...{ webkitdirectory: "" }}
              onChange={(e) => {
                importFiles(e.target.files);
                e.target.value = "";
              }}
            />
          </label>
          <button
            disabled={!doc}
            onClick={() => {
              setBaseline(doc);
              setInspectorTab("changes");
            }}
          >
            {t("review.baseline")}
          </button>
          <Download
            text={doc ? feedback(doc, comments) : ""}
            name="flow-review-feedback.md"
            label={t("review.export")}
          />
          <a href="#edit" className="review-nav">
            {t("ui.edit")}
          </a>
          <a href="#traces" className="review-nav">
            {t("ui.traces")}
          </a>
        </div>
        <div className="header-actions display-controls">
          <LanguagePicker
            language={language}
            label={t("ui.language")}
            {...menu}
          />
          <ColorTheme />
        </div>
      </header>
      <main aria-busy={busy} className={doc ? "has-package" : ""}>
        <section className="catalog">
          {local ? (
            <>
              <strong>{t("review.local")}</strong>
              <span>{t("review.privacy")}</span>
              <a href="#catalog">{t("review.selfHosted")}</a>
            </>
          ) : (
            <>
              <label>
                {t("review.mounted")}{" "}
                <select
                  aria-label={t("review.mounted")}
                  value=""
                  disabled={busy}
                  onChange={(e) => {
                    const id = e.target.value;
                    if (id)
                      void run(async () =>
                        accept(
                          await request<Inspection>(
                            `/api/packages/${encodeURIComponent(id)}`,
                          ),
                        ),
                      );
                  }}
                >
                  <option value="">{t("review.choose")}</option>
                  {catalog.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} ({p.kind})
                    </option>
                  ))}
                </select>
              </label>
              <button disabled={busy} onClick={() => void run(loadCatalog)}>
                {t("review.refresh")}
              </button>
              <a href="#review">{t("review.localAction")}</a>
            </>
          )}
          {busy && <span role="status">{t("review.inspecting")}</span>}
        </section>
        {error && (
          <p role="alert" className="error">
            {error}
          </p>
        )}
        {!doc ? (
          <section className="welcome">
            <div>
              <h1>{t("review.heading")}</h1>
              <p>{t("review.intro")}</p>
              <p className="hint">
                {local ? t("review.localHint") : t("review.serverHint")}{" "}
                {t("review.commentsHint")}
              </p>
            </div>
            <img src={fuzz} alt="" width={176} height={176} />
          </section>
        ) : (
          <>
            <div className="package-heading">
              <div>
                <h1 dir="auto">{doc.presentation?.title ?? doc.name}</h1>
                <p className="package-purpose">
                  {doc.presentation?.purpose ?? t("review.purpose")}
                </p>
              </div>
              <button
                className="validation-status"
                data-valid={doc.valid}
                onClick={() => setInspectorTab("package")}
              >
                {doc.valid
                  ? local
                    ? t("review.checked")
                    : t("review.passed")
                  : t("review.failed")}
                <small>
                  {t("review.summary", {
                    nodes: allNodes.length,
                    flows: doc.plans.length,
                    diagnostics: doc.diagnostics.length,
                  })}
                </small>
              </button>
            </div>
            <div className="workspace">
              <div
                className="review-navigation"
                role="region"
                aria-label={t("review.navigation")}
              >
                <div className="row">
                  <label>
                    {t("review.flow")}{" "}
                    <select
                      aria-label={t("review.flow")}
                      value={flow}
                      onChange={(e) => {
                        setFlow(e.target.value);
                        setSelected("");
                        setPhase("");
                        setSearch("");
                        setCount(100);
                      }}
                    >
                      {doc.plans.map((p) => (
                        <option key={p.id}>{p.id}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    {t("review.search")}{" "}
                    <input
                      value={search}
                      onChange={(e) => {
                        setSearch(e.target.value);
                        setCount(100);
                      }}
                    />
                  </label>
                </div>
                <section>
                  <h2>
                    {t("review.phases")} <small>{t("review.authored")}</small>
                  </h2>
                  <div className="phases">
                    {doc.presentation?.phases.map((p, i) => (
                      <button
                        className={
                          phase === `@authored:${p.id}`
                            ? "phase active"
                            : "phase"
                        }
                        key={p.id}
                        onClick={() => phaseSelect(`@authored:${p.id}`)}
                      >
                        <span className="eyebrow">
                          {t("review.phase", {
                            number: i + 1,
                            count: p.nodes.length,
                          })}
                        </span>
                        <strong dir="auto">{p.title}</strong>
                        <span>{p.description}</span>
                      </button>
                    ))}
                    <button
                      className={
                        phase === "@unassigned" ? "phase active" : "phase"
                      }
                      onClick={() => phaseSelect("@unassigned")}
                    >
                      <strong>{t("review.unassigned")}</strong>
                      <span>
                        {t("review.unassignedCount", {
                          count: doc.unassignedNodes.length,
                        })}
                      </span>
                    </button>
                    <button className="phase" onClick={() => phaseSelect("")}>
                      <strong>{t("review.all")}</strong>
                      <span>{t("review.allHint")}</span>
                    </button>
                  </div>
                </section>
                <details className="node-browser" open={Boolean(search)}>
                  <summary>
                    {t("review.nodes", {
                      visible: visible.length,
                      total: filtered.length,
                    })}
                  </summary>
                  <nav aria-label={t("review.nodeList")} className="node-list">
                    {filtered.slice(0, count).map((n) => (
                      <button
                        key={n.node}
                        aria-label={`${n.node} ${n.value.kind} ${n.value.taskRef ?? n.value.outcome ?? ""}`}
                        aria-pressed={selected === n.node}
                        onClick={() => selectNode(n.node)}
                      >
                        <strong>{n.node}</strong>
                        <span>
                          {String(n.value.kind)} ·{" "}
                          {String(n.value.taskRef ?? n.value.outcome ?? "")}{" "}
                          {n.node === plan?.entryStep
                            ? "· " + t("review.entry")
                            : ""}
                        </span>
                      </button>
                    ))}
                  </nav>
                  {filtered.length > count && (
                    <button onClick={() => setCount((n) => n + 100)}>
                      {t("review.more", { remaining: filtered.length - count })}
                    </button>
                  )}
                </details>
              </div>
              <section
                className="graph-pane"
                aria-label={t("review.graphWorkspace")}
              >
                <div className="graph-heading">
                  <div>
                    <h2>{t("review.graph")}</h2>
                    <p>
                      {activePhase?.title ??
                        (phase === "@unassigned"
                          ? t("review.unassigned")
                          : t("review.all"))}
                    </p>
                  </div>
                  <span>
                    {t("review.matching", {
                      visible: visible.length,
                      total: filtered.length,
                    })}
                  </span>
                </div>
                {activePhase && (
                  <p className="phase-description">{activePhase.description}</p>
                )}
                {plan ? (
                  <>
                    {defaultFailures.length > 0 && (
                      <div
                        className="default-notice"
                        role="note"
                        aria-label={t("review.failureDefaults")}
                      >
                        <strong>{t("review.runtimeDefault")}</strong>
                        <p>
                          {defaultFailures.length === 1
                            ? t("review.failureHintOne")
                            : t("review.failureHint", {
                                count: defaultFailures.length,
                              })}
                        </p>
                        <Detail
                          title={t("review.defaultTasks")}
                          value={defaultFailures.join("\n")}
                        />
                      </div>
                    )}
                    <Suspense
                      fallback={<p role="status">{t("review.loadingGraph")}</p>}
                    >
                      <Graph
                        registry={doc.registry}
                        plan={plan}
                        visible={visible}
                        selected={selected}
                        select={selectNode}
                      />
                    </Suspense>
                  </>
                ) : (
                  <p>{t("review.rootsHint")}</p>
                )}
              </section>
              <aside
                aria-label={t("review.inspector")}
                className="inspector-pane"
              >
                <div
                  role="tablist"
                  aria-label={t("review.panels")}
                  className="inspector-tabs"
                >
                  {(
                    [
                      ["node", t("review.node")],
                      ["package", t("review.package")],
                      ["source", t("review.source")],
                      [
                        "feedback",
                        t("review.feedback", { count: comments.length }),
                      ],
                      ["changes", t("review.changes")],
                    ] as const
                  ).map(([id, label]) => (
                    <button
                      key={id}
                      role="tab"
                      id={`detail-tab-${id}`}
                      aria-selected={inspectorTab === id}
                      aria-controls={`detail-${id}`}
                      tabIndex={inspectorTab === id ? 0 : -1}
                      onClick={() => setInspectorTab(id)}
                      onKeyDown={(event) => {
                        const ids = [
                          "node",
                          "package",
                          "source",
                          "feedback",
                          "changes",
                        ] as const;
                        const index = ids.indexOf(id);
                        const forward =
                          language.dir === "rtl" ? "ArrowLeft" : "ArrowRight";
                        const backward =
                          language.dir === "rtl" ? "ArrowRight" : "ArrowLeft";
                        const next =
                          event.key === forward
                            ? (index + 1) % ids.length
                            : event.key === backward
                              ? (index + ids.length - 1) % ids.length
                              : event.key === "Home"
                                ? 0
                                : event.key === "End"
                                  ? ids.length - 1
                                  : null;
                        if (next !== null) {
                          event.preventDefault();
                          setInspectorTab(ids[next]);
                          event.currentTarget.parentElement
                            ?.querySelector<HTMLButtonElement>(
                              `#detail-tab-${ids[next]}`,
                            )
                            ?.focus();
                        }
                      }}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <div
                  ref={inspectorScroll}
                  className="inspector-scroll"
                  role="tabpanel"
                  aria-labelledby={`detail-tab-${inspectorTab}`}
                  id={`detail-${inspectorTab}`}
                  tabIndex={0}
                >
                  {inspectorTab === "node" && (
                    <>
                      <h2>
                        {selected ? `${flow} / ${selected}` : t("node.title")}
                      </h2>
                      {!node ? (
                        <p>{t("node.select")}</p>
                      ) : (
                        <>
                          <p className="badge">
                            {String(node.kind)} · {taskExecutionLabel(task)}
                          </p>
                          <button
                            className="comment-node"
                            onClick={() =>
                              commentOn(`node:${flow}/${selected}`, node)
                            }
                          >
                            {t("node.comment")}
                          </button>
                          <p>
                            {t("node.task")}:{" "}
                            {String(node.taskRef ?? t("ui.none"))} ·{" "}
                            {t("node.completion")}:{" "}
                            {String(task?.completion ?? t("node.noTask"))}
                          </p>
                          {typeof node.taskRef === "string" && (
                            <>
                              <p>
                                {t("node.usedBy")}:{" "}
                                {taskUses(doc, node.taskRef).join(", ")}
                              </p>
                              <button
                                onClick={() =>
                                  commentOn(`task:${node.taskRef}`, task)
                                }
                              >
                                {t("node.sharedComment")}
                              </button>
                            </>
                          )}
                          {task?.execution === "tool" ? (
                            <>
                              <h3>{t("node.direct")}</h3>
                              <p className="hint">{t("node.directHint")}</p>
                            </>
                          ) : (
                            <>
                              <h3>{t("node.instructions")}</h3>
                              <p className="hint">{t("node.previewHint")}</p>
                            </>
                          )}
                          {path && (
                            <>
                              <p>
                                {t("node.base")}:{" "}
                                <button
                                  onClick={() => {
                                    openSource(path);
                                    anchor(
                                      `prompt:${path}`,
                                      prompt?.content ?? t("node.missing"),
                                    );
                                  }}
                                >
                                  {path}
                                </button>
                              </p>
                              <p className="hint">
                                {t("node.affected")}:{" "}
                                {promptUses(doc, path).join(", ")}
                              </p>
                              <pre>
                                {prompt?.content ?? t("node.unavailable")}
                              </pre>
                            </>
                          )}
                          {node.promptSupplement != null && (
                            <>
                              <h4>{t("node.supplement")}</h4>
                              <pre>{String(node.promptSupplement)}</pre>
                              <button
                                onClick={() =>
                                  commentOn(
                                    `field:${flow}/${selected}.promptSupplement`,
                                    node.promptSupplement,
                                  )
                                }
                              >
                                {t("node.commentSupplement")}
                              </button>
                            </>
                          )}
                          <h3>{t("node.bindings")}</h3>
                          <ul>
                            {bindingReferences(
                              `${prompt?.content ?? ""}\n${node.promptSupplement ?? ""}`,
                              node,
                              task,
                            ).map((ref) => {
                              const sourceNode = ref.split(".")[0];
                              return (
                                <li key={ref}>
                                  <code>{ref}</code>
                                  {plan?.nodes[sourceNode] ? (
                                    <>
                                      {" "}
                                      ·{" "}
                                      <button
                                        onClick={() => selectNode(sourceNode)}
                                      >
                                        {t("node.source")} {sourceNode}
                                      </button>
                                    </>
                                  ) : (
                                    <> · {t("node.unresolved")}</>
                                  )}
                                </li>
                              );
                            })}
                          </ul>
                          <h3>{t("node.tools")}</h3>
                          {task?.model === "reasoner" && (
                            <p>{t("node.reasoner")}</p>
                          )}
                          <pre>{pretty(task?.tools ?? [])}</pre>
                          <Detail
                            title={t("node.arguments")}
                            value={task?.toolArguments}
                          />
                          <Detail
                            title={t("node.outputs")}
                            value={{
                              outputs: node.outputs,
                              verify: node.verify,
                              outputContract: task?.outputContract,
                            }}
                          />
                          <h3>
                            {task?.execution === "tool"
                              ? t("node.limits")
                              : t("node.generation")}
                          </h3>
                          {task?.execution === "tool" ? (
                            <p>{t("node.limitsHint")}</p>
                          ) : task ? (
                            <p>
                              {t(
                                task.maxOutputTokens == null
                                  ? "node.defaultCeiling"
                                  : "node.ceiling",
                                {
                                  tokens: String(task.maxOutputTokens ?? 2048),
                                },
                              )}{" "}
                              {task.generationTimeoutS == null
                                ? t("node.remaining")
                                : t("node.deadline", {
                                    seconds: String(task.generationTimeoutS),
                                  })}
                            </p>
                          ) : (
                            <p>{t("node.noModel")}</p>
                          )}
                          {task?.execution !== "tool" && (
                            <Detail title={t("node.loop")} value={task?.loop} />
                          )}
                          <Detail
                            title={t("node.mutations")}
                            value={task?.mutations}
                          />
                          {node.kind === "task" && node.onError == null && (
                            <p role="note">{t("node.default")}</p>
                          )}
                          <Detail
                            title={t("node.routes")}
                            value={{
                              onVerified: node.onVerified,
                              routes: node.routes,
                              onError: node.onError,
                              onEmpty: node.onEmpty,
                              onComplete: node.onComplete,
                              onItemOutcome: node.onItemOutcome,
                              onLimit: node.onLimit,
                            }}
                          />
                          {["body", "between"].map((key) => {
                            const ref = node[key] as RecordValue | undefined;
                            return (
                              ref && (
                                <div key={key}>
                                  <p>
                                    {key}: {String(ref.flowRef)} ·{" "}
                                    {t("node.child")}
                                  </p>
                                  <button
                                    disabled={
                                      !doc.plans.some(
                                        (p) => p.id === ref.flowRef,
                                      )
                                    }
                                    onClick={() => {
                                      setFlow(String(ref.flowRef));
                                      setPhase("");
                                      setSelected("");
                                      setSearch("");
                                      setCount(100);
                                    }}
                                  >
                                    {t("node.openSubflow", { key })}
                                  </button>
                                </div>
                              )
                            );
                          })}
                          <Detail title={t("node.complete")} value={node} />
                          <Detail title={t("node.shared")} value={task} />
                          <button
                            onClick={() => {
                              openSource(plan!.path);
                              anchor(`node:${flow}/${selected}`, node);
                            }}
                          >
                            {t("node.planSource")}
                          </button>
                        </>
                      )}
                    </>
                  )}
                  {inspectorTab === "package" && (
                    <>
                      <section className="overview">
                        <p className="eyebrow">{t("package.overview")}</p>
                        <h2>{t("package.details")}</h2>
                        <p className="revision">
                          {t("package.revision", { revision: doc.packageId })}
                        </p>
                        <p className="badge">
                          {doc.valid
                            ? local
                              ? t("review.checked")
                              : t("review.passed")
                            : t("review.failed")}
                        </p>
                        <p>
                          {doc.presentation?.purpose ??
                            t("package.noDescription")}
                        </p>
                        {doc.presentation && (
                          <p className="hint">{t("package.explanation")}</p>
                        )}
                        <div className="overview-grid">
                          <div>
                            <h3>{t("package.inputs")}</h3>
                            <p>
                              {doc.presentation?.inputsDescription ??
                                t("package.undescribed")}
                            </p>
                          </div>
                          <div>
                            <h3>{t("package.result")}</h3>
                            <p>
                              {doc.presentation?.resultDescription ??
                                t("package.undescribed")}
                            </p>
                          </div>
                          <div>
                            <h3>{t("package.facts")}</h3>
                            <p>
                              {t("package.counts", {
                                nodes: allNodes.length,
                                flows: doc.plans.length,
                                tasks: Object.keys(doc.registry?.tasks ?? {})
                                  .length,
                              })}
                            </p>
                            <p>
                              {t("package.slots")}:{" "}
                              {[
                                ...new Set(
                                  Object.values(
                                    doc.registry?.tasks ?? {},
                                  ).flatMap((t) =>
                                    t.execution !== "tool" &&
                                    typeof t.model === "string"
                                      ? [t.model]
                                      : [],
                                  ),
                                ),
                              ].join(", ") || t("ui.none")}
                            </p>
                            <p>
                              {t("package.tools")}:{" "}
                              {[
                                ...new Set(
                                  Object.values(
                                    doc.registry?.tasks ?? {},
                                  ).flatMap((t) =>
                                    Array.isArray(t.tools)
                                      ? t.tools.map(String)
                                      : [],
                                  ),
                                ),
                              ].join(", ") || t("ui.none")}
                            </p>
                          </div>
                        </div>
                        <Detail
                          title={t("package.budgets")}
                          value={{
                            flows: doc.plans.map((p) => ({
                              flow: p.id,
                              frameLimits: p.limits,
                              onLimit: p.onLimit,
                            })),
                            tasks: Object.fromEntries(
                              Object.entries(doc.registry?.tasks ?? {})
                                .filter(([, t]) => t.mutations != null)
                                .map(([id, t]) => [
                                  id,
                                  {
                                    grantedTools: t.tools,
                                    mutations: t.mutations,
                                  },
                                ]),
                            ),
                          }}
                        />
                        <button onClick={() => commentOn("package", doc.name)}>
                          {t("package.comment")}
                        </button>
                        <Detail title={t("package.setup")} value={doc.setup} />
                        <p className="hint">{t("package.setupHint")}</p>
                      </section>
                      <details
                        className="diagnostics"
                        open={!doc.valid || doc.diagnostics.length > 0}
                      >
                        <summary>
                          {t("package.validation", {
                            count: doc.diagnostics.length,
                          })}
                        </summary>
                        <p>
                          {local
                            ? t(
                                doc.valid
                                  ? "package.localPassed"
                                  : "package.localFailed",
                              )
                            : t(
                                doc.valid
                                  ? "package.serverPassed"
                                  : "package.serverFailed",
                              )}{" "}
                          {t("package.diagnostics")}
                        </p>
                        <ul>
                          {doc.diagnostics.map((d, i) => (
                            <li key={i}>
                              <strong>
                                {d.level} · {d.code}
                              </strong>{" "}
                              {d.message}{" "}
                              {d.path && (
                                <button onClick={() => openSource(d.path!)}>
                                  {d.path}
                                </button>
                              )}{" "}
                              {d.node}
                            </li>
                          ))}
                        </ul>
                        <div className="row">
                          <label>
                            {t("package.root")}
                            <select
                              aria-label={t("package.root")}
                              value={roots.entryFlow}
                              onChange={(e) =>
                                setRoots({
                                  ...roots,
                                  entryFlow: e.target.value,
                                })
                              }
                            >
                              <option value="">
                                {t("package.selectRoot")}
                              </option>
                              {doc.candidates.entryFlows.map((p) => (
                                <option key={p}>{p}</option>
                              ))}
                            </select>
                          </label>
                          <label>
                            {t("package.registry")}
                            <select
                              aria-label={t("package.registry")}
                              value={roots.taskRegistry}
                              onChange={(e) =>
                                setRoots({
                                  ...roots,
                                  taskRegistry: e.target.value,
                                })
                              }
                            >
                              <option value="">
                                {t("package.selectRegistry")}
                              </option>
                              {doc.candidates.taskRegistries.map((p) => (
                                <option key={p}>{p}</option>
                              ))}
                            </select>
                          </label>
                          <button
                            disabled={busy}
                            onClick={() =>
                              void run(async () =>
                                accept(
                                  await inspectSources(
                                    doc.files.map(({ path, content }) => ({
                                      path,
                                      content,
                                    })),
                                    roots.entryFlow || undefined,
                                    roots.taskRegistry || undefined,
                                  ),
                                ),
                              )
                            }
                          >
                            {t("package.inspect")}
                          </button>
                        </div>
                      </details>
                      {plan && (
                        <>
                          <details>
                            <summary>{t("package.frame")}</summary>
                            <p>{t("package.limitsHint")}</p>
                            <Detail
                              title={t("package.limits")}
                              value={plan.limits}
                            />
                            <Detail
                              title={t("package.budget")}
                              value={plan.onLimit}
                            />
                            <Detail
                              title={t("package.models")}
                              value={plan.models}
                            />
                            <Detail
                              title={t("package.policies")}
                              value={plan.mcp}
                            />
                            <Detail
                              title={t("package.inactive")}
                              value={plan.input}
                            />
                            <button
                              onClick={() =>
                                commentOn(
                                  `field:${plan.id}.limits`,
                                  plan.limits,
                                )
                              }
                            >
                              {t("package.commentLimits")}
                            </button>
                          </details>
                        </>
                      )}
                    </>
                  )}
                  {inspectorTab === "feedback" && (
                    <>
                      <section className="feedback">
                        <h2>{t("feedback.title")}</h2>
                        <p className="hint">{t("feedback.hint")}</p>
                        {comment.trim() && (
                          <p role="status">
                            {t("feedback.draft", { revision: draft.revision })}
                          </p>
                        )}
                        <label>
                          {t("feedback.target")}{" "}
                          <input
                            dir="auto"
                            aria-label={t("feedback.commentTarget")}
                            value={target}
                            onChange={(e) =>
                              setDraft({ ...draft, target: e.target.value })
                            }
                          />
                        </label>
                        <Detail title={t("feedback.excerpt")} value={excerpt} />
                        <label>
                          {t("feedback.comment")}
                          <textarea
                            dir="auto"
                            aria-label={t("feedback.comment")}
                            value={comment}
                            onChange={(e) =>
                              setDraft({ ...draft, text: e.target.value })
                            }
                            placeholder={t("feedback.placeholder")}
                          />
                        </label>
                        <button
                          disabled={!comment.trim()}
                          onClick={() => {
                            setComments([
                              ...comments,
                              {
                                id: Array.from(
                                  crypto.getRandomValues(new Uint32Array(4)),
                                ).join("-"),
                                revision: draft.revision,
                                target,
                                excerpt,
                                text: comment.trim(),
                              },
                            ]);
                            setDraft({
                              revision: doc.packageId,
                              target: "package",
                              excerpt: doc.name,
                              text: "",
                            });
                          }}
                        >
                          {t("feedback.add")}
                        </button>
                        {comment.trim() && (
                          <button
                            onClick={() =>
                              setDraft({
                                revision: doc.packageId,
                                target: "package",
                                excerpt: doc.name,
                                text: "",
                              })
                            }
                          >
                            {t("feedback.discard")}
                          </button>
                        )}
                        {comments.map((c) => (
                          <article key={c.id}>
                            <strong dir="auto">{c.target}</strong>
                            <p dir="auto">{c.text}</p>
                            <small>
                              {t("feedback.original")}: <bdi>{c.revision}</bdi>
                              {c.revision !== doc.packageId
                                ? " · " + t("feedback.earlier")
                                : ""}
                            </small>
                            <button
                              onClick={() =>
                                setComments(
                                  comments.filter((x) => x.id !== c.id),
                                )
                              }
                            >
                              {t("feedback.remove")}
                            </button>
                          </article>
                        ))}
                        <Download
                          text={feedback(doc, comments)}
                          name="flow-review-feedback.md"
                          label={t("feedback.export", {
                            count: comments.length,
                          })}
                        />
                      </section>
                    </>
                  )}
                  {inspectorTab === "changes" && (
                    <>
                      {baseline && (
                        <section>
                          <h2>{t("compare.title")}</h2>
                          <p>
                            {t("compare.baseline")} {baseline.packageId} →{" "}
                            {t("compare.current")} {doc.packageId}
                          </p>
                          <p>
                            {t("compare.details", { count: changes.length })}
                          </p>
                          <button onClick={() => setBaseline(null)}>
                            {t("compare.clear")}
                          </button>
                          {changes.map((c, i) => (
                            <details key={i}>
                              <summary>
                                {c.category}: {c.target}
                              </summary>
                              <div className="comparison">
                                <div>
                                  <h4>{t("compare.before")}</h4>
                                  <pre>{c.before}</pre>
                                </div>
                                <div>
                                  <h4>{t("compare.after")}</h4>
                                  <pre>{c.after}</pre>
                                </div>
                              </div>
                            </details>
                          ))}
                        </section>
                      )}
                      {!baseline && (
                        <section>
                          <h2>{t("compare.title")}</h2>
                          <p>{t("compare.hint")}</p>
                        </section>
                      )}
                    </>
                  )}
                  {inspectorTab === "source" && (
                    <>
                      <section>
                        <h2>{t("source.title")}</h2>
                        <label>
                          {t("review.source")}{" "}
                          <select
                            aria-label={t("source.file")}
                            value={source}
                            onChange={(e) => {
                              setSource(e.target.value);
                              anchor(
                                `file:${e.target.value}`,
                                doc.files.find((f) => f.path === e.target.value)
                                  ?.content,
                              );
                            }}
                          >
                            <option value="">{t("source.select")}</option>
                            {doc.files.map((f) => (
                              <option key={f.path}>{f.path}</option>
                            ))}
                          </select>
                        </label>
                        {source && (
                          <>
                            <p>
                              {t("source.bytes", {
                                count:
                                  doc.files.find((f) => f.path === source)
                                    ?.sizeBytes ?? 0,
                              })}{" "}
                              · SHA-256{" "}
                              {doc.files.find((f) => f.path === source)?.sha256}
                            </p>
                            <pre>
                              {doc.files.find((f) => f.path === source)
                                ?.content ?? t("source.unavailable")}
                            </pre>
                            <button
                              onClick={() =>
                                commentOn(
                                  `file:${source}`,
                                  doc.files.find((f) => f.path === source)
                                    ?.content,
                                )
                              }
                            >
                              {t("source.comment")}
                            </button>
                          </>
                        )}
                      </section>
                    </>
                  )}
                </div>
              </aside>
            </div>
          </>
        )}
      </main>
      <footer>
        <a href="third-party-notices.txt">{t("review.notices")}</a> ·{" "}
        {t("review.footer")}
      </footer>
    </>
  );
}
