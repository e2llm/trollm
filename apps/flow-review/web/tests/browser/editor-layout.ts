import { expect, type Page } from "@playwright/test";

export async function checkEditorIntroduction(page: Page) {
  const before = page.viewportSize()!;
  const intro = page.locator(".editor-home .intro");
  await expect(intro.locator("img")).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  for (const width of [320, 360, 393, 412, 600, 720, 844]) {
    await page.setViewportSize({ width, height: 800 });
    const overlaps = await intro.evaluate((root) => {
      const image = root.querySelector("img")!.getBoundingClientRect();
      return Array.from(root.querySelectorAll("h1, p"))
        .filter((element) => {
          const range = document.createRange();
          range.selectNodeContents(element);
          return Array.from(range.getClientRects()).some(
            (text) =>
              text.right > image.left &&
              text.left < image.right &&
              text.bottom > image.top &&
              text.top < image.bottom,
          );
        })
        .map((element) => element.textContent);
    });
    expect(overlaps, "Editor artwork at " + width + "px").toEqual([]);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(width);
  }
  await page.setViewportSize(before);
}
