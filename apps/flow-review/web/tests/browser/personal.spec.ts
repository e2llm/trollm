import { test, expect } from "@playwright/test";
import { createHash } from "node:crypto";
import type { Descriptor } from "../../src/personal";

const site = "https://owner.example";
const prefix = "/api/personal/v1/";
const token = "b".repeat(64);
const pin = (b: Buffer) => createHash("sha256").update(b).digest("hex");
const sample = "Private example 73d2169";
function manifest(b: Buffer) {
  for (let offset = 0; offset + 512 <= b.byteLength; ) {
    const name = b
      .subarray(offset, offset + 100)
      .toString()
      .split("\0")[0];
    const count = parseInt(
      b.subarray(offset + 124, offset + 136).toString(),
      8,
    );
    if (!name || !Number.isFinite(count)) break;
    if (name === "manifest.json")
      return pin(b.subarray(offset + 512, offset + 512 + count));
    offset += 512 + Math.ceil(count / 512) * 512;
  }
  throw Error("Expected a manifest");
}
test("publish is explicit, retries keep the descriptor, invite is scoped, and revoke requires review", async ({
  page,
  context,
  baseURL,
}) => {
  const requests: string[] = [];
  const code = "ABCDEFGHIJKLMNOP";
  let published: Descriptor | undefined;
  let grant = true;
  let postCount = 0;
  await page.setViewportSize({ width: 360, height: 800 });
  await context.route(site + "/**", async (route) => {
    const request = route.request(),
      uri = new URL(request.url());
    expect(request.url()).not.toContain(token);
    expect(request.url()).not.toContain(code);
    if (!uri.pathname.startsWith(prefix)) {
      expect(request.headers().authorization).toBeUndefined();
      return route.fulfill({
        response: await route.fetch({
          url: new URL(uri.pathname + uri.search, baseURL).href,
        }),
      });
    }
    const name = uri.pathname.slice(prefix.length);
    requests.push(request.method() + " " + name);
    expect(request.headers().cookie).toBeUndefined();
    expect(request.headers().referer).toBeUndefined();
    if (name === "status") {
      expect(request.headers().authorization).toBeUndefined();
      return route.fulfill({
        json: {
          version: 1,
          origin: site,
          publicKeySha256: "c".repeat(64),
          instanceId: "d".repeat(64),
          certificateSha256: null,
        },
      });
    }
    expect(request.headers().authorization).toBe("Bearer " + token);
    if (name === "projects")
      return route.fulfill({
        json: {
          projects: published
            ? [{ projectId: published.projectId, head: published }]
            : [],
        },
      });
    if (name === "grants")
      return route.fulfill({
        json: {
          grants:
            published && grant
              ? [
                  {
                    deviceId: "a".repeat(32),
                    grantId: "1".repeat(32),
                    projectId: published.projectId,
                  },
                ]
              : [],
        },
      });
    if (name === "grants/" + "1".repeat(32) && request.method() === "DELETE") {
      grant = false;
      return route.fulfill({ status: 204 });
    }
    if (name === "pairings") {
      expect(request.postDataJSON()).toEqual({
        projectId: published?.projectId,
      });
      return route.fulfill({
        json: {
          projectId: published?.projectId,
          code,
          origin: site,
          publicKeySha256: "c".repeat(64),
          instanceId: "d".repeat(64),
          certificateSha256: null,
          expiresAt: Math.floor(Date.now() / 1000) + 300,
        },
      });
    }
    expect(name).toMatch(/^projects\/personal-[a-f0-9]{32}$/u);
    if (request.method() === "GET")
      return published
        ? route.fulfill({ json: { head: published, revisions: [published] } })
        : route.fulfill({ status: 404 });
    expect(request.method()).toBe("POST");
    const b = request.postDataBuffer()!;
    const archiveSha256 = pin(b);
    expect(request.headers()["idempotency-key"]).toBe(
      archiveSha256.slice(0, 32),
    );
    expect(request.headers()["if-none-match"]).toBe("*");
    expect(request.headers()["content-type"]).toBe("application/octet-stream");
    expect(b.toString()).not.toContain(sample);
    expect(b.toString()).not.toContain(token);
    postCount++;

    published = {
      projectId: name.split("/")[1],
      title: "Project",
      version: 1,
      revision: manifest(b),
      archiveSha256,
      flowSha256: "a".repeat(64),
      byteSize: b.length,
      parent: null,
      authoredBase: null,
      reader: "trollm.editor.text.v1",
    };
    if (postCount === 1) return route.abort("failed");
    return route.fulfill({ json: published });
  });
  await page.goto(site);
  const press = (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await press("Make a copy");
  await page.getByLabel("Sample input").fill(sample);
  await page.locator(".steps button").last().click();
  await expect(page.getByText("Saved on this device")).toBeVisible();
  expect(requests).toEqual([]);
  await press("Send to phone");
  await page.getByLabel("Owner key").fill(token);
  await press("Review project");
  await expect(
    page.getByRole("button", { name: "Publish revision" }),
  ).toBeVisible();
  expect(postCount).toBe(0);
  await press("Publish revision");
  await expect(page.getByRole("dialog").getByRole("alert")).toBeVisible();
  await press("Refresh");
  await expect(
    page.getByText("This revision is already on the server."),
  ).toBeVisible();
  expect(postCount).toBe(1);
  await press("Create invitation");
  const invitation = await page.getByLabel("One-use invitation").inputValue();
  expect(JSON.parse(invitation).code).toEqual(code);
  expect(invitation).not.toContain(token);
  expect(invitation).not.toContain(sample);
  expect(
    await page
      .locator("dialog")
      .evaluate((el) => el.scrollWidth <= el.clientWidth),
  ).toBeTruthy();
  await press("Close");
  await expect(page.locator("dialog")).toHaveCount(0);
  await expect(page.getByText("Saved on this device")).toBeVisible();
  await page.locator(".steps button").nth(1).click();
  await page
    .getByLabel("Instructions before the input")
    .fill("List the owners.");
  const changed = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download bundle" }).first().click();
  expect((await changed).suggestedFilename()).toContain("-v2-");
  await page.reload();
  await press("Paired phones");
  await expect(page.getByLabel("Owner key")).toHaveValue("");
  await page.getByLabel("Owner key").fill(token);
  await press("View projects");
  await press("Revoke access");
  expect(grant).toBe(true);
  await press("Confirm revoke");
  await expect(
    page.getByText("No paired phones yet.", { exact: false }),
  ).toBeVisible();
  expect(grant).toBe(false);
  expect(
    await page.evaluate(() => JSON.stringify([localStorage, sessionStorage])),
  ).not.toContain(token);
  expect(requests.filter((r) => r === "POST pairings")).toHaveLength(1);
});
