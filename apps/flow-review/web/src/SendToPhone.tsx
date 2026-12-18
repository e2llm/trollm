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
  if (error instanceof PersonalError) return error.message;
  return "The server could not confirm this request. Your local draft is safe. Refresh before trying again.";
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
  const [problem, setProblem] = useState("");
  const [info, setInfo] = useState("");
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
        if (!signal.aborted)
          setProblem(
            "This installation has no available personal server. Download the bundle and open it on your phone.",
          );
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
        setInfo("Invitation expired. Create another if needed.");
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
        throw new PersonalError(
          0,
          "The published archive differs from this copy. Keep your local bundle and check the project.",
        );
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
        setInfo(
          "No published projects yet. Open a draft and choose Send to phone under Try it.",
        );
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
    setInfo("Revision published. Paired phones can retrieve it now.");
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
        <h2 id="phone-title">{pending ? "Send to phone" : "Paired phones"}</h2>
        <button onClick={close}>Close</button>
      </div>
      <p className="phone-origin">{location.origin}</p>
      {!session && service && (
        <>
          <p>
            Use the owner key for this personal installation. It stays in memory
            while this dialog is open.
          </p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              connect();
            }}
            autoComplete="off"
          >
            <label>
              Owner key
              <input
                type="password"
                ref={input}
                maxLength={64}
                required
                autoComplete="off"
                spellCheck={false}
              />
            </label>
            <button className="primary-action" disabled={active}>
              {pending ? "Review project" : "View projects"}
            </button>
          </form>
        </>
      )}
      {session && (
        <fieldset disabled={active}>
          {!local && (
            <label>
              Project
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
              <h3>{local.settings.title}</h3>
              <p>
                Local version {local.version} ·{" "}
                <code>{local.revision.slice(0, 12)}</code>
              </p>
            </>
          )}
          {remote && (
            <p>
              Latest on server · Version {remote.version} ·{" "}
              <code>{remote.revision.slice(0, 12)}</code>
            </p>
          )}
          {local && pending && !published && (
            <>
              <p>
                Publish the instructions, model settings and flow bundle to this
                server. Sample text, saved runs and credentials stay on your
                device.
              </p>
              <details>
                <summary>Review instructions</summary>
                <pre>
                  {local.settings.before}
                  <strong> [User input] </strong>
                  {local.settings.after}
                </pre>
              </details>
              {conflict && remote && (
                <>
                  <p role="alert">
                    Another revision is current. Check it before publishing this
                    copy. Both versions will remain available.
                  </p>
                  <button
                    onClick={() => void busy((s) => saveRemote(s, remote))}
                  >
                    Download latest for review
                  </button>
                  <label className="phone-ack">
                    <input
                      type="checkbox"
                      checked={ack}
                      onChange={(e) => setAck(e.target.checked)}
                    />
                    Make this copy current after {remote.revision.slice(0, 12)}
                  </label>
                </>
              )}
              <button
                className="primary-action"
                disabled={conflict && !ack}
                onClick={() => void busy(publish)}
              >
                Publish revision
              </button>
            </>
          )}
          {published && <p>This revision is already on the server.</p>}
          {remote && (
            <>
              <h3>Pair a phone</h3>
              <p>
                A paired phone can retrieve every revision of this project.
                Installation and Start stay under your control.
              </p>
              {!invite ? (
                <button
                  onClick={() =>
                    void busy(async (signal) => {
                      const data = await session.publisher.invite(signal);
                      if (!signal.aborted) setInvite(data);
                    })
                  }
                >
                  Create invitation
                </button>
              ) : (
                <div>
                  <p>
                    One use · Expires at{" "}
                    {new Date(invite.expiresAt * 1000).toLocaleTimeString()}.
                    Keep this code private.
                  </p>
                  <p>
                    Open trollm on Android, choose{" "}
                    <strong>Manage flows → Send to phone</strong> and paste this
                    invitation. Verify the server before approving.
                  </p>
                  <textarea
                    aria-label="One-use invitation"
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
                        setInfo("Invitation copied.");
                      } catch {
                        setInfo("Select and copy the invitation above.");
                      }
                    }}
                  >
                    Copy invitation
                  </button>
                  <button onClick={() => setInvite(undefined)}>
                    Hide code
                  </button>
                </div>
              )}
              <h3>Paired phones</h3>
              {!session.grants.length && (
                <p>No paired phones yet. Refresh after pairing.</p>
              )}
              {session.grants.map((g) => (
                <div className="editor-actions" key={g.grantId}>
                  <code>Device {g.deviceId.slice(0, 12)}</code>
                  {disconnect === g.grantId ? (
                    <>
                      <button
                        onClick={() =>
                          void busy(async (signal) => {
                            await session.publisher.revoke(signal, g);
                            await refresh(signal, session.publisher);
                            setInfo(
                              "Access revoked. Installed copies remain on that phone.",
                            );
                          })
                        }
                      >
                        Confirm revoke
                      </button>
                      <button onClick={() => setDisconnect(undefined)}>
                        Cancel
                      </button>
                    </>
                  ) : (
                    <button onClick={() => setDisconnect(g.grantId)}>
                      Revoke access
                    </button>
                  )}
                </div>
              ))}
              <details>
                <summary>
                  Published revisions ({session.revisions.length})
                </summary>
                {session.revisions.map((d) => (
                  <div className="editor-actions" key={d.revision}>
                    <span>
                      Version {d.version} ·{" "}
                      <code>{d.revision.slice(0, 12)}</code>
                    </span>
                    <button onClick={() => void busy((s) => saveRemote(s, d))}>
                      Download
                    </button>
                  </div>
                ))}
              </details>
            </>
          )}
          <button
            onClick={() => void busy((s) => refresh(s, session.publisher))}
          >
            Refresh
          </button>
        </fieldset>
      )}
      {active && <p role="status">Checking the personal server…</p>}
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
