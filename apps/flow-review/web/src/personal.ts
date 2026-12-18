// The publisher is deliberately same-origin. No pull credentials live in the browser.
export interface Descriptor {
  projectId: string;
  version: number;
  title: string;
  revision: string;
  archiveSha256: string;
  flowSha256: string;
  byteSize: number;
  parent: string | null;
  authoredBase: string | null;
  reader: string;
}
export interface Grant {
  projectId: string;
  grantId: string;
  deviceId: string;
}
export interface Service {
  origin: string;
  certificateSha256: string | null;
  publicKeySha256: string | null;
  instanceId: string;
}
export interface Invite extends Service {
  code: string;
  expiresAt: number;
  projectId: string;
}
const digest = /^[0-9a-f]{64}$/;
const project = /^personal-[a-f0-9]{32}$/;
const short = /^[a-f0-9]{32}$/;
const root = "/api/personal/v1/";
const maxBytes = 2 * 1024 * 1024;

export class PersonalError extends Error {
  constructor(
    readonly status: number,
    detail: string,
  ) {
    super(detail);
  }
}

function ensure(v: unknown): asserts v {
  if (!v)
    throw new PersonalError(
      0,
      "Unexpected service response. Keep your draft and check the installation.",
    );
}

async function request(
  action: string,
  signal: AbortSignal,
  token?: string,
  options: RequestInit = {},
) {
  const headers = new Headers(options.headers);
  if (token !== undefined) {
    if (!digest.test(token))
      throw new PersonalError(
        401,
        "Enter the 64-character owner key for this installation.",
      );
    headers.set("Authorization", "Bearer " + token);
  }
  const response = await fetch(root + action, {
    ...options,
    signal: AbortSignal.any([signal, AbortSignal.timeout(20000)]),
    headers,
    credentials: "omit",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "no-referrer",
    mode: "same-origin",
  });
  if (!response.ok) {
    const message =
      response.status === 401 || response.status === 403
        ? "This key does not have access. Check the key and server address."
        : response.status === 409 || response.status === 412
          ? "The saved project changed or the server is full. Refresh before publishing again."
          : response.status === 429
            ? "Too many requests. Try again later."
            : "Could not complete the request. Check the personal server and try again.";
    throw new PersonalError(response.status, message);
  }
  return response;
}

async function bytes(response: Response, limit: number) {
  const reader = response.body?.getReader();
  ensure(reader);
  let count = 0;
  const chunks: Uint8Array[] = [];
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      count += value.length;
      if (count > limit) {
        await reader.cancel();
        ensure(false);
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const body = new Uint8Array(count);
  let pos = 0;
  for (const c of chunks) {
    body.set(c, pos);
    pos += c.length;
  }
  return body;
}
async function json(r: Response) {
  ensure(
    r.headers.get("content-type")?.split(";")[0].trim() === "application/json",
  );
  return JSON.parse(new TextDecoder().decode(await bytes(r, 256 * 1024)));
}
function desc(value: Descriptor, id: string) {
  ensure(
    value &&
      value.projectId === id &&
      project.test(id) &&
      digest.test(value.revision) &&
      digest.test(value.archiveSha256) &&
      digest.test(value.flowSha256) &&
      Number.isSafeInteger(value.version) &&
      value.version > 0 &&
      Number.isSafeInteger(value.byteSize) &&
      value.byteSize > 0 &&
      value.byteSize <= maxBytes &&
      typeof value.title === "string" &&
      value.reader === "trollm.editor.text.v1" &&
      (value.authoredBase === null ||
        (digest.test(value.authoredBase) &&
          value.authoredBase !== value.revision)) &&
      (value.parent === null || digest.test(value.parent)),
  );
  return value;
}
export async function hash(body: Uint8Array<ArrayBuffer>) {
  return Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", body)),
    (b) => b.toString(16).padStart(2, "0"),
  ).join("");
}

export async function personalStatus(signal: AbortSignal): Promise<Service> {
  const s = await json(await request("status", signal));
  ensure(
    s.version === 1 &&
      s.origin === location.origin &&
      digest.test(s.instanceId) &&
      ((s.certificateSha256 === null && digest.test(s.publicKeySha256)) ||
        (s.publicKeySha256 === null && digest.test(s.certificateSha256))),
  );
  return {
    origin: s.origin,
    certificateSha256: s.certificateSha256,
    publicKeySha256: s.publicKeySha256,
    instanceId: s.instanceId,
  };
}

export class Publisher {
  private readonly path: string;
  constructor(
    private token: string,
    private service: Service,
    readonly id: string,
  ) {
    ensure(service.origin === location.origin && project.test(id));
    this.path = "projects/" + id;
  }
  clear() {
    this.token = "";
  }
  forProject(id: string) {
    return new Publisher(this.token, this.service, id);
  }
  async read(signal: AbortSignal): Promise<Descriptor[]> {
    let result;
    try {
      result = await json(await request(this.path, signal, this.token));
    } catch (e) {
      if (e instanceof PersonalError && e.status === 404) return [];
      throw e;
    }
    ensure(
      Array.isArray(result.revisions) &&
        result.revisions.length > 0 &&
        result.revisions.length <= 64,
    );
    const data = result.revisions.map((d: Descriptor) =>
      desc(d, this.id),
    ) as Descriptor[];
    ensure(data[0].revision === desc(result.head, this.id).revision);
    return data;
  }
  async publish(
    signal: AbortSignal,
    archive: Uint8Array<ArrayBuffer>,
    revision: string,
    parent: string | null,
    authoredBase: string | null,
  ) {
    ensure(
      archive.byteLength > 0 &&
        archive.byteLength <= maxBytes &&
        digest.test(revision) &&
        (authoredBase === null ||
          (digest.test(authoredBase) && authoredBase !== revision)) &&
        (parent === null || digest.test(parent)),
    );
    const checksum = await hash(archive);
    const headers = new Headers({
      "Content-Type": "application/octet-stream",
      "Idempotency-Key": checksum.slice(0, 32),
    });
    if (authoredBase) headers.set("X-Trollm-Authored-Base", authoredBase);
    if (parent) headers.set("If-Match", '"' + parent + '"');
    else headers.set("If-None-Match", "*");
    const d = desc(
      await json(
        await request(this.path, signal, this.token, {
          method: "POST",
          headers,
          body: archive,
        }),
      ),
      this.id,
    );
    ensure(
      d.archiveSha256 === checksum &&
        d.revision === revision &&
        d.parent === parent &&
        d.authoredBase === authoredBase &&
        d.byteSize === archive.length,
    );
    return d;
  }
  async download(signal: AbortSignal, d: Descriptor) {
    desc(d, this.id);
    const r = await request(
      this.path + "/revisions/" + d.revision + "/bundle",
      signal,
      this.token,
    );
    const input = await bytes(r, d.byteSize);
    ensure(
      input.length === d.byteSize && (await hash(input)) === d.archiveSha256,
    );
    return input;
  }
  async grants(signal: AbortSignal): Promise<Grant[]> {
    const result = await json(await request("grants", signal, this.token));
    ensure(Array.isArray(result.grants) && result.grants.length <= 64);
    return result.grants.filter((d: Grant) => {
      ensure(
        d &&
          project.test(d.projectId) &&
          short.test(d.grantId) &&
          short.test(d.deviceId),
      );
      return d.projectId === this.id;
    });
  }
  async revoke(signal: AbortSignal, grant: Grant) {
    ensure(grant.projectId === this.id && short.test(grant.grantId));
    await request("grants/" + grant.grantId, signal, this.token, {
      method: "DELETE",
    });
  }
  async invite(signal: AbortSignal): Promise<Invite> {
    const result = await json(
      await request("pairings", signal, this.token, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ projectId: this.id }),
      }),
    );
    ensure(
      result.projectId === this.id &&
        result.origin === this.service.origin &&
        result.certificateSha256 === this.service.certificateSha256 &&
        result.publicKeySha256 === this.service.publicKeySha256 &&
        result.instanceId === this.service.instanceId &&
        /^[A-Z2-7]{16}$/.test(result.code) &&
        Number.isSafeInteger(result.expiresAt) &&
        result.expiresAt > Date.now() / 1000,
    );
    return {
      origin: this.service.origin,
      certificateSha256: this.service.certificateSha256,
      publicKeySha256: this.service.publicKeySha256,
      instanceId: this.service.instanceId,
      projectId: this.id,
      code: result.code,
      expiresAt: result.expiresAt,
    };
  }
}

export async function listProjects(
  signal: AbortSignal,
  token: string,
): Promise<Descriptor[]> {
  const data = await json(await request("projects", signal, token));
  ensure(Array.isArray(data.projects) && data.projects.length <= 16);
  return data.projects.map((p: { projectId: string; head: Descriptor }) =>
    desc(p.head, p.projectId),
  );
}
