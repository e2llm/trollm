import { t, embedded, fromPhone } from "./i18n";
// The embedded editor uses a port delivered only to its exact app-local origin.
// Camp continues to use its existing file and IndexedDB paths.
export { embedded };

interface NativeInit {
  channel: "trollm-editor";
  session: string;
  theme: "light" | "dark";
  language?: string;
  base?: { archive: string; installation: string };
}
interface LanguageChange {
  session: string;
  event: "language";
  language: string;
}
interface NativeReply {
  session: string;
  id: number;
  ok: boolean;
  error?: string;
  result?: unknown;
}
let port: MessagePort | undefined;
let session = "";
let serial = 0;
const pending = new Map<number, (reply: NativeReply) => void>();
export const nativeReady = new Promise<NativeInit>((resolve) => {
  if (!embedded) return;
  const receive = (event: MessageEvent) => {
    if (
      port ||
      window !== window.top ||
      event.ports.length !== 1 ||
      typeof event.data !== "string"
    )
      return;
    let init: NativeInit;
    try {
      init = JSON.parse(event.data);
    } catch {
      return;
    }
    if (
      init.channel !== "trollm-editor" ||
      !/^[a-f0-9-]{36}$/.test(init.session)
    )
      return;
    window.removeEventListener("message", receive);
    session = init.session;
    fromPhone(init.language);
    document.documentElement.dataset.theme = init.theme;
    port = event.ports[0];
    port.onmessage = (message: MessageEvent<string>) => {
      if (message.ports.length || typeof message.data !== "string") return;
      let reply: NativeReply | LanguageChange;
      try {
        reply = JSON.parse(message.data);
      } catch {
        return;
      }
      if (!reply || typeof reply !== "object" || reply.session !== session)
        return;
      if ("event" in reply) {
        if (
          reply.event === "language" &&
          typeof reply.language === "string" &&
          Object.keys(reply).length === 3
        )
          fromPhone(reply.language);
        return;
      }
      if (typeof reply.ok !== "boolean") return;
      const complete = pending.get(reply.id);
      if (complete) {
        pending.delete(reply.id);
        complete(reply);
      }
    };
    resolve(init);
  };
  window.addEventListener("message", receive);
});

export async function nativeRequest<T>(
  operation: string,
  args: object = {},
): Promise<T> {
  await nativeReady;
  return new Promise<T>((resolve, reject) => {
    const id = ++serial;
    pending.set(id, (reply) => {
      if (reply.ok) resolve(reply.result as T);
      else reject(new Error(reply.error || t("editorError.phone")));
    });
    try {
      port!.postMessage(JSON.stringify({ ...args, operation, session, id }));
    } catch (error) {
      pending.delete(id);
      reject(error);
    }
  });
}
