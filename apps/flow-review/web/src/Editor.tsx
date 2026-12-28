import {
  useNotice,
  notice,
  NoticeError,
  t,
  parts,
  productControls,
  current,
  useLanguage,
} from "./i18n";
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
  error instanceof NoticeError
    ? error.notice
    : error instanceof Error
      ? error.message
      : notice("editorError.read");
const size = (bytes: number) =>
  bytes >= 1e9
    ? (bytes / 1e9).toLocaleString(current().code, {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
      }) + " GB"
    : Math.ceil(bytes / 1e6).toLocaleString(current().code) + " MB";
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
          dir="auto"
          rows={rows}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <input
          dir="auto"
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </label>
  );
}

export function Editor() {
  const language = useLanguage();
  const [list, setList] = useState<Draft[]>([]);
  const [storageIssue, setStorageIssue] = useState(false);
  const [project, setProject] = useState<Project>();
  const [save, setSave] = useState<SaveState>("clean");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useNotice();
  const [phone, setPhone] = useState<
    (Saved & { authoredBase: string | null }) | "manage"
  >();
  const [sample, setSample] = useState("");
  const [preview, setPreview] = useState("");
  const [previewError, setPreviewError] = useNotice();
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
        sample: sample || "‹" + t("editor.input") + "›",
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
  }, [project, sample, language]);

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
          throw new NoticeError(notice("editorError.verification"));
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
          throw new NoticeError(notice("editorError.noStarter"));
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
          throw new NoticeError(notice("editorError.changed"));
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
      {t("editorError.storage")}
    </p>
  );
  if (!project)
    return (
      <div className="editor-home">
        <div className="intro">
          <div>
            <p className="eyebrow">{t("editor.title")}</p>
            <h1>{t("editor.heading")}</h1>
            <p>
              {t("editor.intro")}{" "}
              {embedded ? t("editor.tryOnPhone") : t("editor.tryOnDesktop")}
            </p>
          </div>
          <img width="154" height="154" src={fuzz} alt="" />
        </div>
        <section className="editor-box start">
          <div>
            <p className="eyebrow">{t("editor.starter")}</p>
            <h2>{t("editor.summarize")}</h2>
            <p>{t("editor.starterHint")}</p>
          </div>
          <button
            className="primary-action"
            disabled={busy}
            onClick={() => void open()}
          >
            {t("editor.copy")}
          </button>
        </section>
        {!embedded && (
          <section className="editor-box load">
            <div>
              <h2>{t("editor.open")}</h2>
              <p>
                {parts("editor.openHint", {
                  review: (
                    <a key="review" href="#review">
                      {t("ui.review")}
                    </a>
                  ),
                })}
              </p>
            </div>
            <input
              ref={picker}
              type="file"
              aria-label={t("editor.choose")}
              hidden
              accept=".tar,application/x-tar"
              onChange={(e) => {
                const selected = e.target.files?.[0];
                e.target.value = "";
                if (selected) void open(selected);
              }}
            />
            <button disabled={busy} onClick={() => picker.current?.click()}>
              {t("editor.openBundle")}
            </button>
          </section>
        )}
        {canPublish && (
          <button className="plain" onClick={() => setPhone("manage")}>
            {t("phone.paired")}
          </button>
        )}
        {phone === "manage" && (
          <PhoneDialog close={() => setPhone(undefined)} />
        )}
        {busy && <p role="status">{t("editor.reading")}</p>}
        {error && (
          <p className="editor-error" role="alert">
            {error}{" "}
            {!embedded && (
              <a href={starter} download>
                {t("editor.downloadStarter")}
              </a>
            )}
          </p>
        )}
        {warning}
        <section className="drafts">
          <h2>{t("editor.drafts")}</h2>
          {list.length === 0 ? (
            <p>{t("editor.noDrafts")}</p>
          ) : (
            list.map((d) => (
              <div className="draft-row" key={d.key}>
                <button
                  className="draft-title"
                  disabled={busy}
                  onClick={() => void open(d)}
                >
                  <bdi>{d.settings.title || t("editor.untitled")}</bdi>
                  <small>
                    {new Date(d.savedAt).toLocaleString(language.code)}
                  </small>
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
                      {t("editor.deleteDraft")}
                    </button>
                    <button onClick={() => setRemove(undefined)}>
                      {t("ui.cancel")}
                    </button>
                  </>
                ) : (
                  <button className="plain" onClick={() => setRemove(d.key)}>
                    {t("editor.remove")}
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
  const steps = [
    t("editor.details"),
    t("editor.instructions"),
    t("editor.model"),
    t("editor.try"),
  ];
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
      {embedded ? t("editor.save") : t("editor.download")}
    </button>
  );
  const tryButton = embedded && (
    <button
      className="primary-action"
      disabled={!valid || busy || save === "pending"}
      onClick={() => void saveBundle(true)}
    >
      {t("editor.tryPhone")}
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
          {confirmLeave ? t("editor.discard") : "‹ " + t("editor.allDrafts")}
        </button>
        <span role="status">
          {save === "pending"
            ? t("editor.saving")
            : save === "failed"
              ? t("editor.unsaved")
              : t("editor.saved")}
        </span>
      </div>
      {warning}
      <h1 dir="auto">{s.title || t("editor.untitled")}</h1>
      <p className="flow-subtitle">
        {project.id === doc.id
          ? t("editor.basedOn", { version: doc.version }) +
            " · " +
            doc.revision.slice(0, 12)
          : t("editor.personal")}{" "}
        · {t("editor.oneStep")}
      </p>
      <nav aria-label={t("editor.edit")} className="steps">
        {steps.map((name, i) => (
          <button
            key={i}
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
              <h2>{t("editor.appearance")}</h2>
              <Field
                label={t("editor.name")}
                value={s.title}
                onChange={(title) => change({ title })}
              />
              <Field
                label={t("editor.description")}
                value={s.description}
                onChange={(description) => change({ description })}
                multiline
                rows={2}
              />
              <Field
                label={t("editor.inputLabel")}
                value={s.label}
                onChange={(label) => change({ label })}
              />
              <Field
                label={t("editor.placeholder")}
                value={s.placeholder}
                onChange={(placeholder) => change({ placeholder })}
              />
              {doc.shareLimit && (
                <p>
                  {t("editor.share", {
                    bytes: doc.shareLimit.toLocaleString(language.code),
                  })}
                </p>
              )}
            </>
          )}
          {step === 1 && (
            <>
              <h2>{t("editor.instructionsHeading")}</h2>
              <p>{t("editor.instructionsHint")}</p>
              <Field
                label={t("editor.before")}
                value={s.before}
                onChange={(before) => change({ before })}
                multiline
                rows={7}
              />
              <div className="binding">
                <strong>{t("editor.input")}</strong>
                <span>{t("editor.inputHint")}</span>
              </div>
              <Field
                label={t("editor.after")}
                value={s.after}
                onChange={(after) => change({ after })}
                multiline
                rows={2}
              />
            </>
          )}
          {step === 2 && (
            <>
              <h2>{t("editor.chooseModel")}</h2>
              <p>{t("editor.modelHint")}</p>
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
                      {size(m.sizeBytes)} ·{" "}
                      {t("editor.modelLimit", {
                        tokens: m.ctx.toLocaleString(language.code),
                      })}
                    </small>
                    <small>
                      {t("editor.localProse")} · {m.sha256.slice(0, 12)}
                    </small>
                  </span>
                </label>
              ))}
              <details className="generation">
                <summary>{t("editor.advanced")}</summary>
                <p>{t("editor.outputHint")}</p>
                {(
                  [
                    ["ctx", t("editor.context"), 512, model?.ctx ?? 4096, 1],
                    ["temperature", t("editor.temperature"), 0, 2, 0.05],
                    ["topP", t("editor.topP"), 0.01, 1, 0.01],
                    ["maxOutputTokens", t("editor.outputTokens"), 1, 2048, 1],
                    ["maxTokensTotal", t("editor.tokenBudget"), 1, 1000000, 1],
                    ["timeoutS", t("editor.runSeconds"), 1, 86400, 1],
                    [
                      "generationTimeoutS",
                      t("editor.generationSeconds"),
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
              <h2>{t("editor.tryCopy")}</h2>
              {embedded ? (
                <p>{t("editor.nativeInstall")}</p>
              ) : (
                <ol>
                  <li>{t("editor.downloadInstruction")}</li>
                  <li>
                    {parts("editor.install", {
                      androidImport: (
                        <strong key="android">
                          {productControls().androidImport}
                        </strong>
                      ),
                      linuxImport: (
                        <strong key="linux">{productControls().linuxImport}</strong>
                      ),
                    })}
                  </li>
                  <li>
                    {parts("editor.record", {
                      measurements: (
                        <strong key="measurements">
                          {productControls().measurements}
                        </strong>
                      ),
                      trace: <strong key="trace">{productControls().trace}</strong>,
                    })}
                  </li>
                </ol>
              )}
              <p>
                {t("editor.tryHint")}{" "}
                {!embedded && (
                  <>
                    {parts("editor.exported", {
                      traces: (
                        <a key="traces" href="#traces">
                          {t("ui.traces")}
                        </a>
                      ),
                    })}
                  </>
                )}
              </p>
              <p>{t("editor.revisionHint")}</p>
            </>
          )}
          {previewError && (
            <p role="alert" className="editor-error">
              {previewError}
            </p>
          )}
          {!valid && <p className="editor-error">{t("editor.invalid")}</p>}
          <div className="editor-actions">
            {step > 0 && (
              <button onClick={() => go(step - 1)}>{t("editor.back")}</button>
            )}
            {step < 3 ? (
              <button className="primary-action" onClick={() => go(step + 1)}>
                {t("editor.next", { step: steps[step + 1] })}
              </button>
            ) : (
              <>
                {tryButton}
                {canPublish && (
                  <button
                    disabled={!valid || busy || save === "pending"}
                    onClick={() => void saveBundle(false, true)}
                  >
                    {t("phone.send")}
                  </button>
                )}
                {downloadButton}
              </>
            )}
          </div>
        </fieldset>
        <aside className="preview editor-box">
          <p className="eyebrow">{t("editor.preview")}</p>
          <Field
            label={t("editor.sample")}
            value={sample}
            onChange={setSample}
            multiline
            rows={3}
          />
          <p>{t("editor.sampleHint")}</p>
          <pre dir="auto" aria-label={t("editor.rendered")}>
            {preview}
          </pre>
          <p>{t("editor.previewHint")}</p>
          <div className="model-summary">
            <strong>{model?.label}</strong>
            <span>
              {t("editor.downloadSize", {
                size: model ? size(model.sizeBytes) : t("editor.unknownSize"),
                seconds: s.timeoutS,
              })}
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
            {t("editor.another")}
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
            t("editor.bundleSaved")
          ) : (
            <>
              {t("editor.ready", {
                version: doc.version,
                revision: doc.revision.slice(0, 12),
              })}{" "}
              <button className="plain" onClick={() => go(3)}>
                {t("editor.howToInstall")}
              </button>
            </>
          )}
        </p>
      )}
    </div>
  );
}
