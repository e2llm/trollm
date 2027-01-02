import { useNotice, notice, t, useLanguage, menu, LanguagePicker } from "./i18n";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, json, message, request, runPath, type Api, type Bootstrap, type Flow, type Revision, type Run } from "./api";
import type { ReplayRequest } from "./Replay";
import { flowHref, PageTitle, Problem, ReadFailure, runHref, useResource } from "./common";
import { Inspect } from "./Inspect";
import { History, ImportFlow, Library } from "./Library";
import { emptyDraft, Prepare, type Draft } from "./Preparation";
import { RunView } from "./RunView";
import { readPendingStart, readToken, savePendingStart, saveToken, type PendingStart } from "./session";
import fuzz from "./trollm_fuzz.webp";

const knownStartRejections = new Set([
  "FLOW_NOT_FOUND", "FLOW_NOT_READY", "INVALID_INPUT", "INVALID_REQUEST",
  "REQUEST_ID_CONFLICT", "RUN_ACTIVE", "SESSION_REQUIRED", "UNSUPPORTED_PROFILE", "TRACE_DISABLED",
  "RUN_NOT_FOUND", "REPLAY_EVIDENCE", "REPLAY_INPUT", "REPLAY_REVISION", "REPLAY_MODELS",
  "REPLAY_HOSTED", "REPLAY_BUSY",
]);
const signInAutocomplete = "current-password";
const loadBootstrap = (signal: AbortSignal) => request<Bootstrap>("/bootstrap", { signal });

const themeKey = "trollm.desktop.theme";

function ThemePicker() {
  const [theme, setTheme] = useState(() => {
    try {
      const saved = localStorage.getItem(themeKey);
      if (saved === "light" || saved === "dark") return saved;
    } catch {
      // The system setting is available even with browser storage disabled.
    }
    return "system";
  });
  useEffect(() => {
    const system = window.matchMedia("(prefers-color-scheme: dark)");
    function apply() {
      const dark = theme === "system" ? system.matches : theme === "dark";
      document.documentElement.dataset.theme = dark ? "dark" : "light";
    }
    apply();
    system.addEventListener("change", apply);
    return () => system.removeEventListener("change", apply);
  }, [theme]);

  return <label className="theme-picker">
    <select aria-label={t("ui.theme")} value={theme} onChange={(event) => {
      const choice = event.target.value;
      setTheme(choice);
      try {
        localStorage.setItem(themeKey, choice);
      } catch {
        // The choice still applies to this page.
      }
    }}>
      <option value="system">{t("ui.system")}</option>
      <option value="light">{t("ui.light")}</option>
      <option value="dark">{t("ui.dark")}</option>
    </select>
  </label>;
}

function Frame({
  bootstrap, route, signOut, children,
}: {
  bootstrap?: Bootstrap;
  route?: string;
  signOut?: () => void;
  children: ReactNode;
}) {
  const language = useLanguage();
  const content = useRef<HTMLElement>(null);
  const previous = useRef(route);
  const brand = <><img src={fuzz} width="44" height="44" alt="" />trollm<span>{t("ui.desktop")}</span></>;
  const viewingHistory = route === "#history" || route?.startsWith("#run/");

  useEffect(() => {
    if (previous.current !== route) {
      content.current?.focus();
      window.scrollTo(0, 0);
      previous.current = route;
    }
  }, [route]);

  return <>
    <a className="skip-link" href="#main" onClick={(event) => {
      event.preventDefault();
      content.current?.focus();
    }}>{t("ui.skip")}</a>
    <header className="top-bar">
      <div className="shell bar-content">
        {signOut ? <a className="brand" href="#">{brand}</a> : <div className="brand">{brand}</div>}
        {signOut && <nav aria-label={t("ui.navigation")}>
          <a href="#" aria-current={viewingHistory ? undefined : route === "" ? "page" : "location"}>{t("ui.flows")}</a>
          <a href="#history" aria-current={route === "#history" ? "page" : viewingHistory ? "location" : undefined}>{t("ui.history")}</a>
        </nav>}
        <div className="bar-actions">
          {bootstrap && <div className={`backend ${bootstrap.backend}`}>
            <span className="status-dot" aria-hidden="true" />
            {bootstrap.hostedModelsConfigured ? t("ui.hostedConfigured") :
              bootstrap.backend === "bitnet" ? t("ui.bitnet") :
              bootstrap.backend === "llama" ? t("ui.localModels") :
              bootstrap.backend === "stub" ? t("ui.simulatedModels") : t("ui.unavailableModels")}
          </div>}
          <LanguagePicker language={language} label={t("ui.language")} {...menu} />
          <ThemePicker />
          {signOut && <button className="sign-out quiet" onClick={signOut}>{t("ui.signOut")}</button>}
        </div>
      </div>
    </header>
    <main className="shell main" id="main" ref={content} tabIndex={-1}>
      {children}
    </main>
  </>;
}

function SignIn({
  bootstrap, authenticate,
}: {
  bootstrap: Bootstrap;
  authenticate: (token: string) => void;
}) {
  const [passphrase, setPassphrase] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [error, setError] = useNotice();
  const [busy, setBusy] = useState(false);
  const setup = bootstrap.needsSetup;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setError("");
    if (setup && passphrase !== confirmation) {
      setError(notice("session.mismatch"));
      return;
    }
    setBusy(true);
    try {
      const result = await request<{ token: string }>("/session", json("POST", { passphrase }));
      authenticate(result.token);
    } catch (error) {
      setError(message(error));
    } finally {
      setPassphrase("");
      setConfirmation("");
      setBusy(false);
    }
  }

  return <div className="welcome">
    <PageTitle title={setup ? t("session.setup") : t("session.unlockTitle")} description={setup
      ? t("session.createHint")
      : t("session.unlockHint")} />
    <form className="panel form-stack" onSubmit={submit}>
      <label>{setup ? t("session.newPassphrase") : t("session.passphrase")}
        <input type="password" autoComplete={setup ? "new-password" : signInAutocomplete} required
          value={passphrase} onChange={(event) => setPassphrase(event.target.value)} disabled={busy}
          aria-describedby={setup ? "passphrase-hint" : undefined} />
      </label>
      {setup && <p className="subtle" id="passphrase-hint">{t("session.passphraseHint")}</p>}
      {setup && <label>{t("session.confirm")}
        <input type="password" autoComplete="new-password" required value={confirmation}
          onChange={(event) => setConfirmation(event.target.value)} disabled={busy} />
      </label>}
      {error && <Problem>{error}</Problem>}
      <div className="actions">
        <button disabled={busy}>{busy ? t("session.opening") : setup ? t("session.create") : t("session.unlock")}</button>
      </div>
    </form>
  </div>;
}

function useHash() {
  const [hash, setHash] = useState(window.location.hash);
  useEffect(() => {
    const update = () => setHash(window.location.hash);
    window.addEventListener("hashchange", update);
    return () => window.removeEventListener("hashchange", update);
  }, []);
  return hash;
}

function readRoute(hash: string) {
  const page = hash.slice(1);
  const [kind, raw] = page.split("/");
  try {
    return { kind, id: raw ? decodeURIComponent(raw) : "" };
  } catch {
    return { kind: "", id: "" };
  }
}

function Desktop({
  bootstrap, api, signOut,
}: {
  bootstrap: Bootstrap;
  api: Api;
  signOut: () => void;
}) {
  const hash = useHash();
  const route = readRoute(hash);
  const loadFlows = useCallback((signal: AbortSignal) => api<{ flows: Flow[]; revisions?: Revision[] }>("/flows", { signal }), [api]);
  const library = useResource(loadFlows);
  const [drafts, setDrafts] = useState(new Map<string, Draft>());
  const [pending, setPending] = useState(readPendingStart);
  const pendingRef = useRef(pending);
  const [starting, setStarting] = useState(false);

  useEffect(() => {
    if (pendingRef.current && window.location.hash !== "#history") {
      window.location.replace("#history");
    }
  }, []);

  function recordPending(next: PendingStart | null) {
    savePendingStart(next);
    pendingRef.current = next;
    setPending(next);
  }

  async function start(options: ReplayRequest | {
    flowSha256: string; input: string; recordToolCalls: boolean; recordPerfetto: boolean;
  }) {
    const { flowSha256 } = options;
    const replay = "sourceRunId" in options;
    if (pendingRef.current) return notice("start.review");
    let newRequest: PendingStart;
    try {
      newRequest = { requestId: crypto.randomUUID(), flowSha256 };
      recordPending(newRequest);
    } catch {
      return notice("start.storage");
    }
    setStarting(true);
    try {
      const path = replay ? `${runPath(options.sourceRunId)}/replay` : "/runs";
      const run = await api<Pick<Run, "id" | "phase">>(path, {
        ...json("POST", replay ? {
          ...newRequest,
          sourceJournalSha256: options.sourceJournalSha256,
          installationSha256: options.installationSha256,
        } : {
          ...newRequest, input: options.input,
          ...(options.recordToolCalls && { recordToolCalls: true }),
          ...(options.recordPerfetto && { recordPerfetto: true }),
        }),
        signal: AbortSignal.timeout(30_000),
      });
      if (!run?.id) throw new Error("No run ID");
      recordPending(null);
      if (!replay) setDrafts((old) => {
        const updated = new Map(old);
        updated.delete(flowSha256);
        return updated;
      });
      window.location.hash = runHref(run.id);
      return "";
    } catch (error) {
      if (error instanceof ApiError && knownStartRejections.has(error.code)) {
        recordPending(null);
        return error.notice;
      }
      window.location.hash = "history";
      return notice("start.unconfirmed");
    } finally {
      setStarting(false);
    }
  }

  const flows = library.value?.flows ?? [];
  const title = (sha: string) => flows.find((flow) => flow.sha256 === sha)?.title ?? t("history.saved");
  let body: ReactNode;
  if (route.kind === "history") {
    body = <History api={api} flows={flows} pending={starting ? null : pending} clearPending={() => recordPending(null)} />;
  } else if (route.kind === "flow" && route.id) {
    body = <Prepare key={route.id} api={api} sha={route.id} draft={drafts.get(route.id) ?? emptyDraft}
      updateDraft={(draft) => setDrafts((old) => new Map(old).set(route.id, draft))}
      pending={!!pending} starting={starting}
      start={(input, recordToolCalls, recordPerfetto) => start({ flowSha256: route.id, input, recordToolCalls, recordPerfetto })} />;
  } else if (route.kind === "inspect" && route.id) {
    body = <Inspect key={route.id} api={api} sha={route.id} title={title(route.id)} />;
  } else if (route.kind === "run" && route.id) {
    body = <RunView key={route.id} api={api} id={route.id} title={title} startReplay={start} />;
  } else if (route.kind === "import") {
    body = <ImportFlow api={api} installed={(flow) => {
      library.refresh();
      window.location.hash = flowHref(flow.sha256);
    }} />;
  } else {
    body = <>
      {library.loading && !library.value && <p role="status">{t("library.loading")}</p>}
      {library.error && <ReadFailure text={library.error} retry={library.refresh} />}
      {library.value && <Library flows={flows} revisions={library.value.revisions ?? []} api={api} refresh={library.refresh} />}
    </>;
  }

  return <Frame bootstrap={bootstrap} route={hash} signOut={signOut}>
    {starting && route.kind !== "flow" && <p role="status" className="notice">{t("start.sending")}</p>}
    {body}
  </Frame>;
}

function Session() {
  const bootstrap = useResource(loadBootstrap);
  const [token, setToken] = useState(readToken);
  const [sessionError, setSessionError] = useNotice();

  const authenticate = useCallback((token: string) => {
    saveToken(token);
    setToken(token);
    setSessionError("");
  }, []);
  const api: Api = useCallback(async function authenticated<T>(path: string, options?: RequestInit) {
    try {
      return await request<T>(path, options, token);
    } catch (error) {
      if (error instanceof ApiError && error.status === 401 && readToken() === token) {
        authenticate("");
        setSessionError(notice("session.ended"));
      }
      throw error;
    }
  }, [authenticate, token]);

  async function signOut() {
    authenticate("");
    try {
      await request("/session", { method: "DELETE" }, token);
    } catch {
      setSessionError(notice("session.signOutUnconfirmed"));
    }
  }

  if (!bootstrap.value) {
    return <Frame>{bootstrap.error ? <ReadFailure text={bootstrap.error} retry={bootstrap.refresh} /> :
      <p role="status">{t("session.connecting")}</p>}</Frame>;
  }
  if (token) return <Desktop bootstrap={bootstrap.value} api={api} signOut={() => void signOut()} />;
  return <Frame bootstrap={bootstrap.value}>
    {sessionError && <Problem>{sessionError}</Problem>}
    <SignIn bootstrap={bootstrap.value} authenticate={(token) => {
      authenticate(token);
      bootstrap.refresh();
    }} />
  </Frame>;
}

export function App() {
  useLanguage();
  const oauth = new URLSearchParams(window.location.search).get("oauth");
  if (oauth === "connected" || oauth === "failed") {
    return <Frame><div className="welcome"><PageTitle
      title={oauth === "connected" ? t("session.saved") : t("session.failed")}
      description={oauth === "connected" ? t("session.return") :
        t("session.retry")}
    /></div></Frame>;
  }
  return <Session />;
}
