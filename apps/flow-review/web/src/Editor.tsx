import { canPublish, PhoneDialog } from "./SendToPhone";
import { useEffect, useRef, useState } from "react";
import {
  call,
  download,
  drafts,
  encode,
  newId,
  type Draft,
  type Opened,
  type Saved,
  type Settings,
} from "./editor";
import fuzz from "./trollm_fuzz.webp";
import { embedded, nativeReady, nativeRequest } from "./android-editor";

type Project = Draft & Opened;
type SaveState = "clean" | "pending" | "saved" | "failed";
const explain = (error: unknown) =>
  error instanceof Error ? error.message : "Could not read this flow.";
const size = (bytes: number) =>
  bytes >= 1e9
    ? (bytes / 1e9).toFixed(2) + " GB"
    : Math.ceil(bytes / 1e6) + " MB";
const starter = "editor/text-summary.tar";

function Field({
  label,
  value,
  onChange,
  multiline = false,
  rows = 3,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  multiline?: boolean;
  rows?: number;
}) {
  return (
    <label>
      {label}
      {multiline ? (
        <textarea
          rows={rows}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <input value={value} onChange={(e) => onChange(e.target.value)} />
      )}
    </label>
  );
}

export function Editor() {
  const [list, setList] = useState<Draft[]>([]);
  const [storageIssue, setStorageIssue] = useState(false);
  const [project, setProject] = useState<Project>();
  const [save, setSave] = useState<SaveState>("clean");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [phone, setPhone] = useState<
    (Saved & { authoredBase: string | null }) | "manage"
  >();
  const [sample, setSample] = useState("");
  const [preview, setPreview] = useState("");
  const [previewError, setPreviewError] = useState("");
  const [exported, setExported] = useState(false);
  const [step, setStep] = useState(0);
  const picker = useRef<HTMLInputElement>(null);
  const latest = useRef(0);
  const [remove, setRemove] = useState<string>();
  const [confirmLeave, setConfirmLeave] = useState(false);
  const openingNative = useRef(false);

  useEffect(() => {
    let active = true;
    drafts
      .all()
      .then((rows) => {
        if (active) setList(rows);
      })
      .catch(() => {
        if (active) setStorageIssue(true);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!project || save !== "pending") return;
    const epoch = ++latest.current;
    const { key, id, base, baseInstallation, authoredBase, settings, savedAt } =
      project;
    const draft = {
      key,
      id,
      base,
      baseInstallation,
      authoredBase,
      settings,
      savedAt,
    };
    const timer = window.setTimeout(
      () => {
        drafts
          .put(draft)
          .then(() => {
            if (latest.current !== epoch) return;
            setList((rows) => [draft, ...rows.filter((r) => r.key !== key)]);
            setSave("saved");
            setStorageIssue(false);
          })
          .catch(() => {
            if (latest.current === epoch) {
              setSave("failed");
              setStorageIssue(true);
            }
          });
      },
      embedded ? 0 : 200,
    );
    return () => clearTimeout(timer);
  }, [project, save]);

  useEffect(() => {
    if (save !== "pending" && save !== "failed") return;
    function warn(event: BeforeUnloadEvent) {
      event.preventDefault();
      event.returnValue = true;
    }
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [save]);

  useEffect(() => {
    if (!project) return;
    let active = true;
    const timer = window.setTimeout(() => {
      call<{ prompt: string }>({
        action: "preview",
        sample: sample || "‹User input›",
        settings: project.settings,
      })
        .then(({ prompt }) => {
          if (active) {
            setPreview(prompt);
            setPreviewError("");
          }
        })
        .catch((reason) => {
          if (active) {
            setPreview("");
            setPreviewError(explain(reason));
          }
        });
    }, 150);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [project, sample]);

  useEffect(() => {
    if (embedded)
      void nativeRequest("draftState", { state: save }).catch(() => {});
  }, [save]);

  useEffect(() => {
    if (!embedded || openingNative.current) return;
    openingNative.current = true;
    void nativeReady.then(async ({ base }) => {
      if (!base) return;
      setBusy(true);
      try {
        const opened = await call<Opened>({
          action: "open",
          archive: base.archive,
        });
        if (opened.document.revision !== base.installation)
          throw new Error("The installed revision could not be verified.");
        // Reuse a local draft only when its saved parent is this exact revision.
        const rows = await drafts.all().catch(() => []);
        const existing = rows.find(
          (d) =>
            d.id === opened.document.id &&
            d.baseInstallation === base.installation,
        );
        const draft = existing ?? {
          base: base.archive,
          baseInstallation: base.installation,
          key: newId(),
          id: opened.document.id,
          settings: opened.document.settings,
          savedAt: Date.now(),
        };
        setProject({ ...opened, ...draft, base: base.archive });
        setSave(existing ? "saved" : "pending");
        setStep(1);
      } catch (reason) {
        setError(explain(reason));
      } finally {
        setBusy(false);
      }
    });
  }, []);

  async function open(input?: File | Draft) {
    setBusy(true);
    setError("");
    setRemove(undefined);
    try {
      const draft = input && "base" in input ? input : undefined;
      let base;
      if (draft) base = draft.base;
      else if (input instanceof File) base = await encode(input);
      else {
        const response = await fetch(starter, { credentials: "omit" });
        if (!response.ok)
          throw new Error(
            "The starter is unavailable. Reconnect or open a local bundle.",
          );
        base = await encode(await response.blob());
      }
      const opened = await call<Opened>({ action: "open", archive: base });
      const doc = opened.document;
      const id = draft?.id ?? (doc.personal ? doc.id : newId());
      const settings = draft?.settings ?? {
        ...doc.settings,
        title: doc.personal ? doc.settings.title : doc.settings.title + " copy",
      };
      setProject({
        ...opened,
        base,
        baseInstallation: draft?.baseInstallation,
        authoredBase: draft?.authoredBase,
        id,
        key: draft?.key ?? newId(),
        settings,
        savedAt: draft?.savedAt ?? Date.now(),
      });
      setStep(0);
      setExported(false);
      setPreview("");
      setSample("");
      setConfirmLeave(false);
      setSave(draft ? "saved" : "pending");
      window.scrollTo(0, 0);
    } catch (reason) {
      setError(explain(reason));
    } finally {
      setBusy(false);
    }
  }
  function change(fields: Partial<Settings>) {
    if (!project) return;
    setProject({
      ...project,
      settings: { ...project.settings, ...fields },
      savedAt: Date.now(),
    });
    setExported(false);
    setSave("pending");
    setError("");
    setConfirmLeave(false);
  }
  async function saveBundle(tryOnPhone = false, publish = false) {
    if (!project || busy) return;
    setBusy(true);
    setError("");
    try {
      const result = await call<Saved>({
        action: "export",
        id: project.id,
        archive: project.base,
        settings: project.settings,
      });
      const prior = project.document;
      const authoredBase =
        prior.personal && prior.id === result.document.id
          ? result.document.revision === prior.revision
            ? (project.authoredBase ?? null)
            : prior.revision
          : null;
      if (publish && canPublish) {
        setPhone({ ...result, authoredBase });
        return;
      }
      const { document, archive } = result;
      const filename =
        document.id +
        "-v" +
        document.version +
        "-" +
        document.revision.slice(0, 8) +
        ".tar";
      if (embedded && tryOnPhone) {
        // Persist the working draft before presenting the native review. A storage
        // error is recoverable by exporting, and the installed copy is independent.
        const installed = await nativeRequest<{ installation: string }>(
          "review",
          {
            archive,
            baseInstallation:
              project.id === project.document.id
                ? project.baseInstallation
                : undefined,
          },
        );
        if (installed.installation !== document.revision)
          throw new Error("The reviewed installation has changed.");
        const revised = {
          ...project,
          document,
          base: archive,
          authoredBase,
          baseInstallation: installed.installation,
          savedAt: Date.now(),
        };
        const { key, id, base, baseInstallation, settings, savedAt } = revised;
        await drafts
          .put({
            key,
            id,
            base,
            baseInstallation,
            authoredBase,
            settings,
            savedAt,
          })
          .catch(() => setStorageIssue(true));
        setProject(revised);
        await nativeRequest("openInstalled");
      } else if (embedded) {
        await nativeRequest("export", { archive });
      } else {
        download(archive, filename);
        setProject({
          ...project,
          document,
          base: archive,
          authoredBase,
          savedAt: Date.now(),
        });
        setSave("pending");
      }
      setExported(true);
    } catch (reason) {
      setError(explain(reason));
    } finally {
      setBusy(false);
    }
  }

  const warning = storageIssue && (
    <p className="storage-warning" role="alert">
      Draft storage is unavailable or full. Save your bundle before leaving this
      page.
    </p>
  );
  if (!project)
    return (
      <div className="editor-home">
        <div className="intro">
          <div>
            <p className="eyebrow">Flow editor</p>
            <h1>Make a flow your own</h1>
            <p>
              Start with a working flow, change the instructions and choose a
              model.{" "}
              {embedded
                ? "Try your copy on this phone."
                : "Run your copy in trollm on Android or Linux."}
            </p>
          </div>
          <img width="154" height="154" src={fuzz} alt="" />
        </div>
        <section className="editor-box start">
          <div>
            <p className="eyebrow">Starter · Text in, prose out</p>
            <h2>Summarize text</h2>
            <p>
              Turn a meeting note into action items, rewrite a paragraph or try
              your own instructions. No tools or account required.
            </p>
          </div>
          <button
            className="primary-action"
            disabled={busy}
            onClick={() => void open()}
          >
            Make a copy
          </button>
        </section>
        {!embedded && (
          <section className="editor-box load">
            <div>
              <h2>Open a flow file</h2>
              <p>
                Continue a personal .tar or copy a compatible single-step flow.
                Use <a href="#review">Review</a> for complex packages.
              </p>
            </div>
            <input
              ref={picker}
              type="file"
              aria-label="Choose flow bundle"
              hidden
              accept=".tar,application/x-tar"
              onChange={(e) => {
                const selected = e.target.files?.[0];
                e.target.value = "";
                if (selected) void open(selected);
              }}
            />
            <button disabled={busy} onClick={() => picker.current?.click()}>
              Open bundle…
            </button>
          </section>
        )}
        {canPublish && (
          <button className="plain" onClick={() => setPhone("manage")}>
            Paired phones
          </button>
        )}
        {phone === "manage" && (
          <PhoneDialog close={() => setPhone(undefined)} />
        )}
        {busy && <p role="status">Reading flow locally…</p>}
        {error && (
          <p className="editor-error" role="alert">
            {error}{" "}
            {!embedded && (
              <a href={starter} download>
                Download the starter
              </a>
            )}
          </p>
        )}
        {warning}
        <section className="drafts">
          <h2>Drafts on this device</h2>
          {list.length === 0 ? (
            <p>
              No drafts yet. Your changes stay on this device. Save a bundle to
              keep a permanent copy.
            </p>
          ) : (
            list.map((d) => (
              <div className="draft-row" key={d.key}>
                <button
                  className="draft-title"
                  disabled={busy}
                  onClick={() => void open(d)}
                >
                  {d.settings.title || "Untitled flow"}
                  <small>{new Date(d.savedAt).toLocaleString()}</small>
                </button>
                {remove === d.key ? (
                  <>
                    <button
                      onClick={() =>
                        void drafts
                          .remove(d.key)
                          .then(() => {
                            setList((rows) =>
                              rows.filter((r) => r.key !== d.key),
                            );
                            setRemove(undefined);
                          })
                          .catch(() => setStorageIssue(true))
                      }
                    >
                      Delete draft
                    </button>
                    <button onClick={() => setRemove(undefined)}>Cancel</button>
                  </>
                ) : (
                  <button className="plain" onClick={() => setRemove(d.key)}>
                    Remove
                  </button>
                )}
              </div>
            ))
          )}
        </section>
      </div>
    );

  const { settings: s, document: doc, catalogue } = project;
  const model = catalogue.find((m) => m.sha256 === s.model);
  const steps = ["Details", "Instructions", "Model", "Try it"];
  const go = (n: number) => {
    setStep(n);
    window.scrollTo(0, 0);
  };
  const valid = Boolean(s.title.trim() && s.label.trim() && model);
  const downloadButton = (
    <button
      className="primary-action"
      disabled={!valid || busy}
      onClick={() => void saveBundle()}
    >
      {embedded ? "Save bundle…" : "Download bundle"}
    </button>
  );
  const tryButton = embedded && (
    <button
      className="primary-action"
      disabled={!valid || busy || save === "pending"}
      onClick={() => void saveBundle(true)}
    >
      Try on this phone
    </button>
  );
  return (
    <div className="edit-flow">
      <div className="edit-context">
        <button
          className="plain"
          disabled={busy || save === "pending"}
          onClick={() => {
            if (save === "failed" && !confirmLeave) {
              setConfirmLeave(true);
              return;
            }
            setProject(undefined);
            setSample("");
            setPreview("");
            setSave("clean");
            setError("");
          }}
        >
          {confirmLeave ? "Discard unsaved changes" : "‹ All drafts"}
        </button>
        <span role="status">
          {save === "pending"
            ? "Saving…"
            : save === "failed"
              ? "Unsaved changes"
              : "Saved on this device"}
        </span>
      </div>
      {warning}
      <h1>{s.title || "Untitled flow"}</h1>
      <p className="flow-subtitle">
        {project.id === doc.id
          ? "Based on version " +
            doc.version +
            " · " +
            doc.revision.slice(0, 12)
          : "New personal copy"}{" "}
        · One step · No tools
      </p>
      <nav aria-label="Edit flow" className="steps">
        {steps.map((name, i) => (
          <button
            key={name}
            aria-current={step === i ? "step" : undefined}
            onClick={() => go(i)}
          >
            {name}
          </button>
        ))}
      </nav>
      <div className="work-grid">
        <fieldset className="editor-box edit-form" disabled={busy}>
          {step === 0 && (
            <>
              <h2>How it appears in trollm</h2>
              <Field
                label="Flow name"
                value={s.title}
                onChange={(title) => change({ title })}
              />
              <Field
                label="Description"
                value={s.description}
                onChange={(description) => change({ description })}
                multiline
                rows={2}
              />
              <Field
                label="Input label"
                value={s.label}
                onChange={(label) => change({ label })}
              />
              <Field
                label="Placeholder"
                value={s.placeholder}
                onChange={(placeholder) => change({ placeholder })}
              />
              {doc.shareLimit && (
                <p>
                  Accepts shared plain text up to{" "}
                  {doc.shareLimit.toLocaleString()} bytes on Android. You can
                  share the finished report.
                </p>
              )}
            </>
          )}
          {step === 1 && (
            <>
              <h2>What should the model do?</h2>
              <p>
                For meeting notes, ask for each action, owner and deadline. Say
                how to handle missing details.
              </p>
              <Field
                label="Instructions before the input"
                value={s.before}
                onChange={(before) => change({ before })}
                multiline
                rows={7}
              />
              <div className="binding">
                <strong>User input</strong>
                <span>Inserted when you run the flow</span>
              </div>
              <Field
                label="After the input (optional)"
                value={s.after}
                onChange={(after) => change({ after })}
                multiline
                rows={2}
              />
            </>
          )}
          {step === 2 && (
            <>
              <h2>Choose a local model</h2>
              <p>
                trollm checks the exact file before running. The editor
                downloads no weights.
              </p>
              {catalogue.map((m) => (
                <label className="model-option" key={m.sha256}>
                  <input
                    type="radio"
                    name="model"
                    value={m.sha256}
                    checked={m.sha256 === s.model}
                    onChange={() =>
                      change({ model: m.sha256, ctx: Math.min(s.ctx, m.ctx) })
                    }
                  />
                  <span>
                    <strong>{m.label}</strong>
                    <small>
                      {size(m.sizeBytes)} · llama.cpp · up to{" "}
                      {m.ctx.toLocaleString()} tokens
                    </small>
                    <small>
                      Local prose generation · {m.sha256.slice(0, 12)}
                    </small>
                  </span>
                </label>
              ))}
              <details className="generation">
                <summary>Advanced settings</summary>
                <p>
                  The output limit must fit the context and run budget. Longer
                  inputs leave less room for the answer.
                </p>
                {(
                  [
                    ["ctx", "Context tokens", 512, model?.ctx ?? 4096, 1],
                    ["temperature", "Temperature", 0, 2, 0.05],
                    ["topP", "Top P", 0.01, 1, 0.01],
                    ["maxOutputTokens", "Maximum output tokens", 1, 2048, 1],
                    ["maxTokensTotal", "Run token budget", 1, 1000000, 1],
                    ["timeoutS", "Run limit in seconds", 1, 86400, 1],
                    [
                      "generationTimeoutS",
                      "Generation seconds (optional)",
                      1,
                      600,
                      1,
                    ],
                  ] as const
                ).map(([key, label, min, max, increment]) => (
                  <label key={key}>
                    {label}
                    <input
                      type="number"
                      min={min}
                      max={max}
                      step={increment}
                      value={s[key] ?? ""}
                      onChange={(e) =>
                        change({
                          [key]:
                            key === "generationTimeoutS" && !e.target.value
                              ? null
                              : e.target.valueAsNumber,
                        })
                      }
                    />
                  </label>
                ))}
              </details>
            </>
          )}
          {step === 3 && (
            <>
              <h2>Try your copy in trollm</h2>
              {embedded ? (
                <p>
                  Review this revision, its model and permissions. Install it,
                  then decide when to Start from the native setup screen.
                </p>
              ) : (
                <ol>
                  <li>Download the bundle to this device.</li>
                  <li>
                    On Android choose{" "}
                    <strong>Manage flows → Import flow file</strong>. On Linux
                    choose <strong>Import flow</strong>.
                  </li>
                  <li>
                    Open your copy and review the model. Select{" "}
                    <strong>Measurements only</strong> on Android or{" "}
                    <strong>Record a Perfetto trace</strong> on Linux, then
                    start the run.
                  </li>
                </ol>
              )}
              <p>
                Try the same note with and without a deadline. Check the answer,
                then open the recorded run in History.{" "}
                {!embedded && (
                  <>
                    Use <a href="#traces">Traces</a> for an exported file.
                  </>
                )}
              </p>
              <p>
                Changing an exported copy creates a new revision. Existing
                installations stay available. Select the active revision in your
                library.
              </p>
            </>
          )}
          {previewError && (
            <p role="alert" className="editor-error">
              {previewError}
            </p>
          )}
          {!valid && (
            <p className="editor-error">
              Choose a model and enter a name and input label.
            </p>
          )}
          <div className="editor-actions">
            {step > 0 && <button onClick={() => go(step - 1)}>Back</button>}
            {step < 3 ? (
              <button className="primary-action" onClick={() => go(step + 1)}>
                Next · {steps[step + 1]}
              </button>
            ) : (
              <>
                {tryButton}
                {canPublish && (
                  <button
                    disabled={!valid || busy || save === "pending"}
                    onClick={() => void saveBundle(false, true)}
                  >
                    Send to phone
                  </button>
                )}
                {downloadButton}
              </>
            )}
          </div>
        </fieldset>
        <aside className="preview editor-box">
          <p className="eyebrow">Prompt preview</p>
          <Field
            label="Sample input"
            value={sample}
            onChange={setSample}
            multiline
            rows={3}
          />
          <p>
            Only for this tab. Samples stay out of saved drafts and bundles.
          </p>
          <pre aria-label="Rendered instructions">{preview}</pre>
          <p>
            The model runs in trollm. This preview shows the task instructions
            before model-specific formatting.
          </p>
          <div className="model-summary">
            <strong>{model?.label}</strong>
            <span>
              {model ? size(model.sizeBytes) : "Unknown size"} on first download
              · {s.timeoutS}s run limit
            </span>
          </div>
          {step !== 3 && (
            <>
              {tryButton}
              {downloadButton}
            </>
          )}
          <button
            disabled={busy || save === "pending" || save === "failed"}
            onClick={() => {
              setProject({
                ...project,
                key: newId(),
                id: newId(),
                baseInstallation: undefined,
                authoredBase: null,
                settings: { ...s, title: s.title + " copy" },
                savedAt: Date.now(),
              });
              setSave("pending");
              setExported(false);
              setError("");
              go(0);
            }}
          >
            Make another copy
          </button>
        </aside>
      </div>
      {error && (
        <p className="editor-error sticky-status" role="alert">
          {error}
        </p>
      )}
      {phone && phone !== "manage" && (
        <PhoneDialog
          pending={{ saved: phone, base: phone.authoredBase }}
          close={() => setPhone(undefined)}
          accept={(result) => {
            setProject({
              ...project,
              document: result.document,
              base: result.archive,
              authoredBase: phone.authoredBase,
              savedAt: Date.now(),
            });
            setSave("pending");
          }}
        />
      )}
      {exported && (
        <p className="downloaded sticky-status" role="status">
          {embedded ? (
            "Bundle saved."
          ) : (
            <>
              Version {doc.version} · {doc.revision.slice(0, 12)} ready.{" "}
              <button className="plain" onClick={() => go(3)}>
                How to install
              </button>
            </>
          )}
        </p>
      )}
    </div>
  );
}
