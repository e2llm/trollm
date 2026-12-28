import { expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";
import manifest from "../../../../web-ui/manifest.json" with { type: "json" };
import { fixture } from "../fixture";
import controls from "../../src/product-controls.json" with { type: "json" };

async function messages(code: string) {
  return JSON.parse(
    await readFile("src/locales/" + code + ".json", "utf8"),
  ) as Record<string, string>;
}

async function choose(page: Page, code: string) {
  const picker = page.locator(".language-picker:visible");
  await picker.locator("summary").click();
  await picker.locator('[data-language-choice="' + code + '"]').click();
  await expect(page.locator("html")).toHaveAttribute("lang", code);
  await expect(picker.locator("summary")).toBeFocused();
}

test("all editor languages are local, selectable by native name and fit a narrow screen", async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 760 });
  await page.goto("/");
  const picker = page.locator(".language-picker");
  await expect(picker.locator("button")).toHaveCount(29);
  const requests: string[] = [];
  page.on("request", (request) =>
    requests.push(new URL(request.url()).pathname),
  );
  for (const { code, name, dir } of manifest.locales) {
    const text = await messages(code);
    await choose(page, code);
    await expect(page.locator("html")).toHaveAttribute("dir", dir);
    await expect(picker.locator('[aria-current="true"]')).toHaveText(name);
    await expect(picker.locator("summary")).toHaveAccessibleName(
      text["ui.language"],
    );
    await expect(page.locator(".intro h1")).toHaveText(text["editor.heading"]);
    await expect(page.locator(".steps")).toHaveCount(0);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
      code,
    ).toBe(320);
  }
  expect(requests).toEqual([]);
  await choose(page, "he");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.locator(".intro h1")).toHaveText(
    (await messages("he"))["editor.heading"],
  );
});

test("trace directions name the real controls on both receiving devices", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.goto("/#traces");
  const help = page.locator(".trace-home").getByRole("heading", { level: 2 }).last().locator("..");
  for (const [code, labels] of Object.entries(controls)) {
    await choose(page, code);
    for (const value of [labels.measurements, labels.runHistory, labels.saveTrace, labels.trace, labels.history])
      await expect(help).toContainText(value);
    expect(await page.evaluate(() => document.documentElement.scrollWidth), code).toBe(320);
  }
});

test("draft, sample and authored instructions survive switching languages and workspaces", async ({
  page,
}) => {
  const he = await messages("he");
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto("/");
  await page.getByRole("button", { name: "Make a copy" }).click();
  await page.getByLabel("Flow name").fill("My flow · {name}");
  await page.getByRole("button", { name: "Instructions", exact: true }).click();
  const prompt = "Open {custom} <strong>raw</strong>\n";
  await page.getByLabel("Instructions before the input").fill(prompt);
  await page.getByLabel("Sample input").fill("שלום {name}");
  const preview = page.locator(".preview pre");
  await expect(preview).toContainText("שלום {name}");
  const raw = await preview.textContent();
  await choose(page, "he");
  await expect(page.getByLabel(he["editor.before"])).toHaveValue(prompt);
  await expect(
    page.getByRole("textbox", { name: he["editor.sample"], exact: true }),
  ).toHaveValue("שלום {name}");
  await expect(preview).toHaveText(raw!);
  await expect(preview.locator("strong")).toHaveCount(0);
  await page.locator('a[href="#traces"]:visible').click();
  await expect(page.locator(".trace-home h1")).toHaveText(he["traces.title"]);
  await page.locator('nav a[href="#edit"]:visible').click();
  await expect(page.locator(".edit-flow h1")).toHaveText("My flow · {name}");
  await expect(preview).toHaveText(raw!);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(
    360,
  );
});

test("review keeps the authored graph, diagnostic and source when localized", async ({
  page,
}) => {
  const he = await messages("he");
  const doc = fixture();
  doc.diagnostics.push({
    level: "warning",
    code: "raw-code",
    message: "Check {name} <p>",
  });
  await page.route("**/api/packages", (route) =>
    route.fulfill({ json: { packages: [] } }),
  );
  await page.route("**/api/inspect", (route) => route.fulfill({ json: doc }));
  await page.goto("/#catalog");
  await page.getByLabel("Open files or tar").setInputFiles({
    name: "main.flow.yaml",
    mimeType: "text/plain",
    buffer: Buffer.from("source"),
  });
  await expect(page.locator(".graph-canvas")).toBeVisible();
  await expect(page.locator(".react-flow__node").first()).toBeVisible();
  const paths = page.locator(".react-flow__edge");
  const count = await paths.count();
  expect(count).toBeGreaterThan(0);
  await choose(page, "he");
  await expect(page.locator(".package-heading h1")).toHaveText(
    "Review example",
  );
  await expect(page.locator(".graph-view-actions button").first()).toHaveText(
    he["graph.fit"],
  );
  await expect(paths).toHaveCount(count);
  await expect(page.locator(".graph-canvas")).toHaveAttribute("dir", "ltr");
  await page.locator(".validation-status").click();
  await expect(
    page.locator(".diagnostics li").filter({ hasText: "Check {name} <p>" }),
  ).toBeVisible();
  await page.locator("#detail-tab-package").focus();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#detail-tab-node")).toBeFocused();
  await expect(
    page.getByText(doc.files[0].content, { exact: true }),
  ).toBeVisible();
  await page.keyboard.press("ArrowLeft");
  await expect(page.locator("#detail-tab-package")).toBeFocused();
  for (const width of [320, 720, 1180, 1440]) {
    await page.setViewportSize({ width, height: 850 });
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
      "review at " + width,
    ).toBe(width);
    await expect(page.locator(".graph-canvas")).toBeVisible();
  }
});

test("browser hints never override an explicit choice and denied storage still permits a change", async ({
  page,
}) => {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "languages", {
      value: ["zh-TW", "ja-JP"],
    });
    Object.defineProperty(window, "localStorage", {
      get() {
        throw new Error("disabled");
      },
    });
  });
  await page.goto("/?language=he#edit");
  const picker = page.locator(".language-picker");
  await expect(page.locator(".intro h1")).toHaveText("Make a flow your own");
  await picker.locator("summary").click();
  await expect(picker.locator("button").first()).toHaveText("日本語");
  await page.keyboard.press("Escape");
  await expect(picker.locator("summary")).toBeFocused();
  await choose(page, "ja");
  await expect(page.locator(".intro h1")).toHaveText(
    (await messages("ja"))["editor.heading"],
  );
  await choose(page, "en");
  await expect(picker.locator("button").first()).toHaveText("English");
  await page.locator('a[href="#traces"]:visible').click();
  await page.locator(".trace-select input").setInputFiles({
    name: "empty.pftrace",
    mimeType: "application/octet-stream",
    buffer: Buffer.alloc(0),
  });
  await expect(page.getByRole("alert")).toHaveText(
    "Choose a nonempty Perfetto trace file.",
  );
  await choose(page, "ja");
  await expect(page.getByRole("alert")).toHaveText(
    (await messages("ja"))["traces.empty"],
  );
});

test.describe("Camp editor", () => {
  test.use({ serviceWorkers: "block" });
  test("shares a fixed language cookie while preserving the current URL", async ({
    page,
    context,
    baseURL,
  }) => {
    const camp = "https://camp.trollm.im";
    const name = "__Secure-trollm-language";
    await context.addCookies([
      {
        name,
        value: "ja",
        domain: ".trollm.im",
        path: "/",
        secure: true,
        sameSite: "Lax",
      },
    ]);
    await context.route("**/*", async (route) => {
      const uri = new URL(route.request().url());
      if (uri.origin !== camp) return route.abort();
      const target = new URL(baseURL!);
      target.pathname = uri.pathname;
      target.search = uri.search;
      await route.fulfill({
        response: await route.fetch({
          url: target.href,
          headers: { cookie: "" },
        }),
      });
    });
    const address = camp + "/?language=es#edit";
    await page.goto(address);
    await expect(page.locator(".intro h1")).toHaveText(
      (await messages("ja"))["editor.heading"],
    );
    await choose(page, "he");
    expect(page.url()).toBe(address);
    expect(
      await page.evaluate(() => localStorage.getItem("trollm.ui.language")),
    ).toBe("he");
    expect(await context.cookies("https://trollm.im/docs/")).toEqual([
      expect.objectContaining({
        name,
        value: "he",
        secure: true,
        sameSite: "Lax",
        path: "/",
      }),
    ]);
  });
});
