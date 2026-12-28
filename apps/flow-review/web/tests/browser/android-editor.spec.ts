import { checkEditorIntroduction } from "./editor-layout";
import { readFile } from "node:fs/promises";
import { expect, test } from "@playwright/test";
import { createHash } from "node:crypto";

const origin = "https://editor.trollm.invalid";

function manifestDigest(archive: string) {
  const bytes = Buffer.from(archive, "base64");
  for (let offset = 0; offset + 512 <= bytes.length; ) {
    const name = bytes
      .subarray(offset, offset + 100)
      .toString()
      .split("\0")[0];
    const size = Number.parseInt(
      bytes
        .subarray(offset + 124, offset + 136)
        .toString()
        .trim()
        .replace(/\0/g, ""),
      8,
    );
    if (!name || !Number.isFinite(size)) break;
    if (name === "manifest.json")
      return createHash("sha256")
        .update(bytes.subarray(offset + 512, offset + 512 + size))
        .digest("hex");
    offset += 512 + Math.ceil(size / 512) * 512;
  }
  throw new Error("No bundle manifest");
}

test("embedded editor requests review, retains its draft on cancellation and opens a pinned revision", async ({
  page,
  context,
  baseURL,
}) => {
  const requests: {
    id: number;
    session: string;
    operation: string;
    archive?: string;
    baseInstallation?: string;
  }[] = [];
  let base: { archive: string; installation: string } | undefined;
  let approve = false;
  let finishReview!: () => void;
  const reviewing = new Promise<void>((resolve) => {
    finishReview = resolve;
  });
  await context.route(`${origin}/**`, async (route) => {
    const uri = new URL(route.request().url());
    const response = await route.fetch({
      url: new URL(uri.pathname + uri.search, baseURL).href,
    });
    await route.fulfill({ response });
  });
  await page.exposeFunction(
    "mockPhone",
    async (request: (typeof requests)[number]) => {
      requests.push(request);
      const response = { session: request.session, id: request.id, ok: true };
      if (request.operation !== "review") return response;
      if (!approve) {
        await reviewing;
        return {
          ...response,
          ok: false,
          error: "Review cancelled. Your draft is available.",
        };
      }
      const archive = request.archive!;
      base = { archive, installation: manifestDigest(archive) };
      return { ...response, result: { installation: base.installation } };
    },
  );
  async function attach() {
    await page.goto(`${origin}/index.html`);
    await page.evaluate(async (base) => {
      const channel = new MessageChannel();
      Object.assign(window, { phonePort: channel.port1 });
      channel.port1.onmessage = async ({ data }) => {
        const reply = await (
          window as unknown as {
            mockPhone: (request: unknown) => Promise<unknown>;
          }
        ).mockPhone(JSON.parse(data));
        channel.port1.postMessage(JSON.stringify(reply));
      };
      window.postMessage(
        JSON.stringify({
          channel: "trollm-editor",
          session: "abcdefab-cdef-abcd-efab-cdefabcdefab",
          theme: "dark",
          base,
        }),
        location.origin,
        [channel.port2],
      );
    }, base);
  }
  await attach();
  await checkEditorIntroduction(page);
  await page.getByRole("button", { name: "Make a copy" }).click();
  await page.getByRole("button", { name: "Instructions", exact: true }).click();
  await page
    .getByLabel("Instructions before the input")
    .fill("List action items and Friday deadlines.\n");
  await page.getByLabel("Sample input").fill("Private sample marker");
  await expect(page.getByLabel("Rendered instructions")).toContainText(
    "Private sample marker",
  );
  await expect(page.getByText("Saved on this device")).toBeVisible();
  await page.getByRole("button", { name: "Try on this phone" }).click();
  // Android owns the locale configuration change. Exercise the same
  // document and port while the review operation is still pending.
  await expect
    .poll(() => requests.some((request) => request.operation === "review"))
    .toBe(true);
  const request = requests.find((item) => item.operation === "review")!;
  async function post(update: object) {
    await page.evaluate((update) => {
      (window as unknown as { phonePort: MessagePort }).phonePort.postMessage(
        JSON.stringify(update),
      );
    }, update);
  }
  const change = { event: "language", session: request.session };
  await post({ ...change, language: "he-IL" });
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  const he = JSON.parse(await readFile("src/locales/he.json", "utf8"));
  await expect(page.getByLabel(he["editor.before"])).toHaveValue(
    "List action items and Friday deadlines.\n",
  );
  await expect(page.getByLabel(he["editor.sample"])).toHaveValue(
    "Private sample marker",
  );
  await post({ ...change, language: "ja", session: "other" });
  await post({ ...change, id: request.id, language: "ja", ok: true });
  finishReview();
  await expect(page.getByRole("alert")).toContainText("Review cancelled");
  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await post({ ...change, language: "en-US" });
  await expect(page.locator("html")).toHaveAttribute("dir", "ltr");
  await expect(page.getByLabel("Sample input")).toHaveValue(
    "Private sample marker",
  );
  const candidate = requests.filter(
    (request) => request.operation === "review",
  )[0].archive!;
  expect(Buffer.from(candidate, "base64").toString()).not.toContain(
    "Private sample marker",
  );
  approve = true;
  await page.getByRole("button", { name: "Try on this phone" }).click();
  await expect
    .poll(() =>
      requests.some((request) => request.operation === "openInstalled"),
    )
    .toBe(true);
  expect(
    requests.filter((request) => request.operation === "review")[1].archive,
  ).toBe(candidate);
  const pinned = base!.installation;
  await attach();
  await expect(page.getByLabel("Instructions before the input")).toHaveValue(
    "List action items and Friday deadlines.\n",
  );
  await expect(page.getByLabel("Sample input")).toHaveValue("");
  await page
    .getByLabel("Instructions before the input")
    .fill("List action items by owner.\n");
  await expect(page.getByText("Saved on this device")).toBeVisible();
  await page.getByRole("button", { name: "Try on this phone" }).click();
  await expect
    .poll(
      () => requests.filter((request) => request.operation === "review").length,
    )
    .toBe(3);
  expect(
    requests.filter((request) => request.operation === "review")[2]
      .baseInstallation,
  ).toBe(pinned);
  expect(
    await page.evaluate(() =>
      navigator.serviceWorker
        .getRegistrations()
        .then((registrations) => registrations.length),
    ),
  ).toBe(0);
});

test("the APK editor follows the native locale and ignores browser storage", async ({
  page,
  context,
  baseURL,
}) => {
  const other: string[] = [];
  await context.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) {
      other.push(url.origin);
      return route.abort();
    }
    const target = new URL(baseURL!);
    target.pathname = url.pathname;
    target.search = url.search;
    await route.fulfill({ response: await route.fetch({ url: target.href }) });
  });
  await page.addInitScript(() =>
    localStorage.setItem("trollm.ui.language", "ja"),
  );
  await page.setViewportSize({ width: 360, height: 800 });
  for (const language of ["he-IL", "zh-Hant", "unknown", undefined]) {
    await page.goto(origin + "/index.html");
    await page.evaluate((language) => {
      const channel = new MessageChannel();
      window.postMessage(
        JSON.stringify({
          channel: "trollm-editor",
          session: "abcdefab-cdef-abcd-efab-cdefabcdefab",
          theme: "light",
          language,
        }),
        location.origin,
        [channel.port2],
      );
    }, language);
    await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    const code = language === "he-IL" ? "he" : "en";
    const strings = JSON.parse(
      await readFile("src/locales/" + code + ".json", "utf8"),
    );
    await expect(page.locator("html")).toHaveAttribute("lang", code);
    await expect(page.locator("html")).toHaveAttribute(
      "dir",
      code === "he" ? "rtl" : "ltr",
    );
    await expect(page.locator(".intro h1")).toHaveText(
      strings["editor.heading"],
    );
    await expect(page.locator(".language-picker")).toHaveCount(0);
    expect(
      await page.evaluate(() => localStorage.getItem("trollm.ui.language")),
    ).toBe("ja");
    if (code === "he") await checkEditorIntroduction(page);
  }
  expect(other).toEqual([]);
});
