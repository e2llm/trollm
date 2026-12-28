import { useNotice, notice, t, parts, current, productControls } from "./i18n";
import { useEffect, useRef, useState } from "react";
import { call, encode, download, type Saved, type Opened } from "./editor";
import {
  hash,
  Publisher,
  PersonalError,
  personalStatus,
  listProjects,
  type Descriptor,
  type Grant,
  type Invite,
  type Service,
} from "./personal";
import { embedded } from "./android-editor";

// A personal server runs at its own HTTPS root. Static Camp and Android
// installations keep their file transfer controls and never probe this API.
export const canPublish =
  !embedded && location.protocol === "https:" && location.pathname === "/";

interface Pending {
  saved: Saved;
  base: string | null;
}
type Session = {
  publisher: Publisher;
  grants: Grant[];
  revisions: Descriptor[];
};
function explain(error: unknown) {
  if (error instanceof PersonalError) return error.notice;
  return notice("phone.unconfirmed");
}
function Connect({
  pending,
  accept,
  close,
}: {
  pending?: Pending;
  accept?: (saved: Saved) => void;
  close: () => void;
}) {
  const modal = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const controller = useRef<AbortController | null>(null);
  const publisher = useRef<Publisher | null>(null);
  const [service, setService] = useState<Service>();
  const [session, setSession] = useState<Session>();
  const [active, setActive] = useState(false);
  const [problem, setProblem] = useNotice();
  const [info, setInfo] = useNotice();
  const [invite, setInvite] = useState<Invite>();
  const [projects, setProjects] = useState<Descriptor[]>([]);
  const [disconnect, setDisconnect] = useState<string>();
  const [ack, setAck] = useState(false);
  const local = pending?.saved.document;
  const remote = session?.revisions[0];
  const published =
    local && session?.revisions.some((d) => d.revision === local.revision);
  const conflict = !!(
    remote &&
    pending &&
    !published &&
    remote.revision !== pending.base
  );
  async function busy(task: (signal: AbortSignal) => Promise<void>) {
    if (controller.current) return;
    const owner = new AbortController();
    controller.current = owner;
    setActive(true);
    setProblem("");
    setInfo("");
    try {
      await task(owner.signal);
    } catch (error) {
      if (!owner.signal.aborted) setProblem(explain(error));
    } finally {
      if (controller.current === owner) {
        controller.current = null;
        setActive(false);
      }
    }
  }
  useEffect(() => {
    const d = modal.current!;
    d.showModal();
    const hide = () => close();
    window.addEventListener("pagehide", hide);
    window.addEventListener("hashchange", hide);
    void busy(async (signal) => {
      try {
        const status = await personalStatus(signal);
        if (!signal.aborted) setService(status);
      } catch {
        if (!signal.aborted) setProblem(notice("phone.unavailable"));
      }
    });
    return () => {
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("hashchange", hide);
      controller.current?.abort();
      controller.current = null;
      publisher.current?.clear();
      d.close();
    };
    // One session owns its key and requests until the dialog is dismissed.
  }, []);
  useEffect(() => {
    if (!invite) return;
    const timeout = window.setTimeout(
      () => {
        setInvite(undefined);
        setInfo(notice("phone.expired"));
      },
      Math.max(0, invite.expiresAt * 1000 - Date.now()),
    );
    return () => window.clearTimeout(timeout);
  }, [invite]);
  async function refresh(signal: AbortSignal, client: Publisher) {
    const [revisions, grants] = await Promise.all([
      client.read(signal),
      client.grants(signal),
    ]);
    if (signal.aborted) return;
    const known =
      pending &&
      revisions.find((d) => d.revision === pending.saved.document.revision);
    // The first publication can commit on the server even if the browser
    // loses the response. Advance the baseline only for these exact bytes.
    if (pending && known) {
      const bytes = Uint8Array.from(atob(pending.saved.archive), (c) =>
        c.charCodeAt(0),
      );
      const checksum = await hash(bytes);
      if (signal.aborted) return;
      if (
        known.projectId !== pending.saved.document.id ||
        known.byteSize !== bytes.length ||
        known.archiveSha256 !== checksum ||
        known.version !== pending.saved.document.version
      ) {
        throw new PersonalError(0, t("phone.different"));
      }
      accept?.(pending.saved);
    }
    setSession({ publisher: client, grants, revisions });
    setAck(false);
    setDisconnect(undefined);
  }
  function connect() {
    if (!input.current || !service) return;
    const key = input.current.value.trim();
    void busy(async (signal) => {
      const all = await listProjects(signal, key);
      if (signal.aborted) return;
      const id = local?.id ?? all[0]?.projectId;
      if (!id) {
        setInfo(notice("phone.noProjects"));
        return;
      }
      setProjects(all);
      const client = new Publisher(key, service, id);
      publisher.current = client;
      await refresh(signal, client);
      if (input.current) input.current.value = "";
    });
  }
  async function publish(signal: AbortSignal) {
    if (!session || !pending || !local || published || (conflict && !ack))
      return;
    const { archive } = pending.saved;
    const bytes = Uint8Array.from(atob(archive), (c) => c.charCodeAt(0));
    await session.publisher.publish(
      signal,
      bytes,
      local.revision,
      remote?.revision ?? null,
      pending.base === local.revision ? null : pending.base,
    );
    if (signal.aborted) return;
    await refresh(signal, session.publisher);
    setInfo(notice("phone.published"));
  }
  async function saveRemote(signal: AbortSignal, d: Descriptor) {
    if (!session) return;
    const bytes = await session.publisher.download(signal, d);
    const archive = await encode(new Blob([bytes]));
    const { document: doc } = await call<Opened>({ action: "open", archive });
    if (
      !doc.personal ||
      doc.id !== d.projectId ||
      doc.revision !== d.revision ||
      doc.version !== d.version
    )
      throw new Error();
    if (!signal.aborted)
      download(
        archive,
        "personal-v" + d.version + "-" + d.revision.slice(0, 12) + ".tar",
      );
  }
  function changeProject(id: string) {
    if (!session || local || !projects.some((p) => p.projectId === id)) return;
    void busy(async (signal) => {
      setInvite(undefined);
      const next = session.publisher.forProject(id);
      await refresh(signal, next);
      publisher.current = next;
      session.publisher.clear();
    });
  }
  return (
    <dialog
      ref={modal}
      aria-labelledby="phone-title"
      className="publish-phone"
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <div className="editor-actions">
        <h2 id="phone-title">
          {pending ? t("phone.send") : t("phone.paired")}
        </h2>
        <button onClick={close}>{t("ui.close")}</button>
      </div>
      <p className="phone-origin" dir="ltr">
        {location.origin}
      </p>
      {!session && service && (
        <>
          <p>{t("phone.ownerHint")}</p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              connect();
            }}
            autoComplete="off"
          >
            <label>
              {t("phone.owner")}
              <input
                dir="ltr"
                type="password"
                ref={input}
                maxLength={64}
                required
                autoComplete="off"
                spellCheck={false}
              />
            </label>
            <button className="primary-action" disabled={active}>
              {pending ? t("phone.review") : t("phone.projects")}
            </button>
          </form>
        </>
      )}
      {session && (
        <fieldset disabled={active}>
          {!local && (
            <label>
              {t("phone.project")}
              <select
                value={session.publisher.id}
                onChange={(e) => changeProject(e.target.value)}
              >
                {projects.map((p) => (
                  <option key={p.projectId} value={p.projectId}>
                    {p.title} · {p.projectId.slice(-8)}
                  </option>
                ))}
              </select>
            </label>
          )}
          {local && (
            <>
              <h3 dir="auto">{local.settings.title}</h3>
              <p>
                {t("phone.local", { version: local.version })} ·{" "}
                <code>{local.revision.slice(0, 12)}</code>
              </p>
            </>
          )}
          {remote && (
            <p>
              {t("phone.latest", { version: remote.version })} ·{" "}
              <code>{remote.revision.slice(0, 12)}</code>
            </p>
          )}
          {local && pending && !published && (
            <>
              <p>{t("phone.publishHint")}</p>
              <details>
                <summary>{t("phone.instructions")}</summary>
                <pre dir="auto">
                  {local.settings.before}
                  <strong> [{t("editor.input")}] </strong>
                  {local.settings.after}
                </pre>
              </details>
              {conflict && remote && (
                <>
                  <p role="alert">{t("phone.conflict")}</p>
                  <button
                    onClick={() => void busy((s) => saveRemote(s, remote))}
                  >
                    {t("phone.downloadLatest")}
                  </button>
                  <label className="phone-ack">
                    <input
                      type="checkbox"
                      checked={ack}
                      onChange={(e) => setAck(e.target.checked)}
                    />
                    {t("phone.acknowledge", {
                      revision: remote.revision.slice(0, 12),
                    })}
                  </label>
                </>
              )}
              <button
                className="primary-action"
                disabled={conflict && !ack}
                onClick={() => void busy(publish)}
              >
                {t("phone.publish")}
              </button>
            </>
          )}
          {published && <p>{t("phone.alreadyPublished")}</p>}
          {remote && (
            <>
              <h3>{t("phone.pair")}</h3>
              <p>{t("phone.pairHint")}</p>
              {!invite ? (
                <button
                  onClick={() =>
                    void busy(async (signal) => {
                      const data = await session.publisher.invite(signal);
                      if (!signal.aborted) setInvite(data);
                    })
                  }
                >
                  {t("phone.create")}
                </button>
              ) : (
                <div>
                  <p>
                    {t("phone.expiry", {
                      time: new Date(
                        invite.expiresAt * 1000,
                      ).toLocaleTimeString(current().code),
                    })}
                  </p>
                  <p>
                    {parts("phone.invite", {
                      sendToPhone: (
                        <strong key="send">{productControls().sendToPhone}</strong>
                      ),
                    })}
                  </p>
                  <textarea
                    dir="ltr"
                    aria-label={t("phone.invitation")}
                    rows={4}
                    value={JSON.stringify(invite)}
                    readOnly
                    spellCheck={false}
                    onFocus={(e) => e.target.select()}
                  />
                  <button
                    onClick={async () => {
                      try {
                        await navigator.clipboard.writeText(
                          JSON.stringify(invite),
                        );
                        setInfo(notice("phone.copied"));
                      } catch {
                        setInfo(notice("phone.copyHint"));
                      }
                    }}
                  >
                    {t("phone.copy")}
                  </button>
                  <button onClick={() => setInvite(undefined)}>
                    {t("phone.hide")}
                  </button>
                </div>
              )}
              <h3>{t("phone.paired")}</h3>
              {!session.grants.length && <p>{t("phone.noDevices")}</p>}
              {session.grants.map((g) => (
                <div className="editor-actions" key={g.grantId}>
                  <code>
                    {t("phone.device", { number: g.deviceId.slice(0, 12) })}
                  </code>
                  {disconnect === g.grantId ? (
                    <>
                      <button
                        onClick={() =>
                          void busy(async (signal) => {
                            await session.publisher.revoke(signal, g);
                            await refresh(signal, session.publisher);
                            setInfo(notice("phone.revoked"));
                          })
                        }
                      >
                        {t("phone.confirm")}
                      </button>
                      <button onClick={() => setDisconnect(undefined)}>
                        {t("ui.cancel")}
                      </button>
                    </>
                  ) : (
                    <button onClick={() => setDisconnect(g.grantId)}>
                      {t("phone.revoke")}
                    </button>
                  )}
                </div>
              ))}
              <details>
                <summary>
                  {t("phone.revisions", { count: session.revisions.length })}
                </summary>
                {session.revisions.map((d) => (
                  <div className="editor-actions" key={d.revision}>
                    <span>
                      {t("ui.version", { version: d.version })} ·{" "}
                      <code>{d.revision.slice(0, 12)}</code>
                    </span>
                    <button onClick={() => void busy((s) => saveRemote(s, d))}>
                      {t("phone.download")}
                    </button>
                  </div>
                ))}
              </details>
            </>
          )}
          <button
            onClick={() => void busy((s) => refresh(s, session.publisher))}
          >
            {t("ui.refresh")}
          </button>
        </fieldset>
      )}
      {active && <p role="status">{t("phone.checking")}</p>}
      {problem && (
        <p className="editor-error" role="alert">
          {problem}
        </p>
      )}
      {info && <p role="status">{info}</p>}
    </dialog>
  );
}
export function PhoneDialog(props: Parameters<typeof Connect>[0]) {
  return canPublish ? <Connect {...props} /> : null;
}
