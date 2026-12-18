// The embedded editor uses a port delivered only to its exact app-local origin.
// Camp continues to use its existing file and IndexedDB paths.
export const embedded = location.origin === "https://editor.trollm.invalid";

interface NativeInit {
  channel: "trollm-editor";
  session: string;
  theme: "light" | "dark";
  base?: { archive: string; installation: string };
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
    document.documentElement.dataset.theme = init.theme;
    port = event.ports[0];
    port.onmessage = (message: MessageEvent<string>) => {
      let reply: NativeReply;
      try {
        reply = JSON.parse(message.data);
      } catch {
        return;
      }
      if (reply.session !== session) return;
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
      else
        reject(
          new Error(reply.error || "The phone could not complete this action."),
        );
    });
    try {
      port!.postMessage(JSON.stringify({ ...args, operation, session, id }));
    } catch (error) {
      pending.delete(id);
      reject(error);
    }
  });
}
