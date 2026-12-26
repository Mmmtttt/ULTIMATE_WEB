const { test, expect, buildPaginatedData } = require("../../../shared/e2e_helpers");

for (const path of ["/library", "/preview"]) {
  test(`${path} keeps navigation and multi-column cards across tablet rotation`, async ({ page }) => {
    await page.setViewportSize({ width: 820, height: 1180 });
    const local = path === "/library";
    const items = Array.from({ length: 8 }, (_, i) => ({
      id: "tablet-" + i, title: "Tablet " + i, source: local ? "local" : "preview",
      cover_path: "/static/default/default_cover.jpg", total_page: 10, current_page: 1,
    }));
    await page.route("**/api/v1/" + (local ? "comic" : "recommendation") + "/list**",
      route => route.fulfill({ json: { code: 200, data: buildPaginatedData(items) } }));
    await page.goto(path);
    const grid = page.locator(".media-grid:visible").first();
    await expect(grid.locator(".media-card").first()).toBeVisible();
    for (const width of [820, 1180, 1024, 1023, 768, 390]) {
      await page.setViewportSize({ width, height: width >= 1024 ? 820 : 1180 });
      const desktop = width >= 1024;
      await expect(page.locator(".sidebar")).toHaveCount(desktop ? 1 : 0);
      await expect(page.locator(".van-tabbar")).toHaveCount(desktop ? 0 : 1);
      await expect(page.locator(desktop ? ".sidebar" : ".van-tabbar")).toBeVisible();
      await expect.poll(() => grid.evaluate(el =>
        getComputedStyle(el).gridTemplateColumns.split(" ").length
      )).toBeGreaterThanOrEqual(width >= 768 ? 3 : 2);
    }
  });
}
