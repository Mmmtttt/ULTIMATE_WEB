const { test, expect } = require("../../../shared/e2e_helpers");

for (const width of [360, 1280]) {
  test(`bookmark wall keeps order and progress across library views at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 760 });
    const queries = [];
    await page.route("**/history/bookmark-wall", async route => {
      const query = route.request().postDataJSON();
      queries.push(query);
      const items = Array.from({ length: query.page === 1 ? 24 : 4 }, (_, index) => ({
        content_id: "CA100001", title: "Book " + (index + 1),
        position: (query.page - 1) * 24 + index + 1,
        source: index % 2 ? "preview" : "local", note: index === 0 ? "A favourite page" : ""
      }));
      await route.fulfill({ json: { code: 200, data: {
        total: 28, items, has_more: query.page === 1, available_authors: ["Wall author"]
      } } });
    });
    await page.route("**/performance/bookmark-thumbnail?**", async route => {
      const pageNum = Number(new URL(route.request().url()).searchParams.get("position"));
      if (pageNum === 2) return route.fulfill({ status: 404, body: "" });
      const height = 220 + (pageNum % 4) * 55;
      await route.fulfill({ contentType: "image/svg+xml",
        body: `<svg xmlns="http://www.w3.org/2000/svg" width="220" height="${height}"><rect width="100%" height="100%" fill="#39537b"/></svg>` });
    });
    await page.route("**/api/v1/**/image?**", async route => {
      await route.fulfill({ contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" width="220" height="300"><rect width="100%" height="100%" fill="#49678e"/></svg>' });
    });
    await page.goto("/random-feed");
    await page.locator(".feed-image-shell").first().click();
    const actions = page.locator(".quick-actions");
    await expect(actions).toHaveCSS("flex-direction", width === 360 ? "column" : "row");
    await expect(page.locator(".feed-toolbar")).toBeVisible();
    const toolbar = page.locator(".feed-toolbar");
    expect(await toolbar.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    if (width === 360) {
      await page.setViewportSize({ width: 320, height: 600 });
      await expect(actions).toHaveCSS("flex-direction", "row");
      await page.locator(".bookmark-toggle").click({ trial: true });
      await page.setViewportSize({ width, height: 760 });
      await expect(actions).toHaveCSS("flex-direction", "column");
    }
    await page.getByText("更多", { exact: true }).click();
    await expect(page.getByText("不感兴趣", { exact: true })).toBeVisible();
    await page.getByText("取消", { exact: true }).click();
    await page.getByRole("button", { name: "书签墙" }).click();
    const wall = page.locator(".wall-scroll");
    await expect(wall.locator(".wall-cell")).toHaveCount(24);
    await expect(wall.getByText("暂无页面缓存")).toHaveCount(0);
    await expect(wall.getByText(/A favourite page/)).toBeVisible();
    const previewImage = wall.locator(".wall-picture:not(:disabled)").first();
    await previewImage.click();
    const imagePreview = page.locator(".van-image-preview");
    await expect(imagePreview).toBeVisible();
    await imagePreview.locator(".van-image-preview__close-icon").click();
    await expect(imagePreview).toBeHidden();
    await previewImage.click();
    await expect(imagePreview).toBeVisible();
    await imagePreview.locator(".van-image-preview__close-icon").click();
    await expect(imagePreview).toBeHidden();
    const columns = await wall.locator(".wall-grid").evaluate(el => getComputedStyle(el).gridTemplateColumns.split(" ").length);
    if (width === 360) expect(columns).toBe(2);
    else expect(columns).toBeGreaterThan(2);
    await page.getByRole("button", { name: "筛选书签" }).click();
    const panel = page.locator(".filter-panel");
    await expect(panel.locator(".tab-btn")).toHaveCount(5);
    await panel.getByText("作者", { exact: true }).click();
    await panel.locator(".author-item").first().click();
    await panel.getByText("确定", { exact: true }).click();
    await expect.poll(() => queries.at(-1).filters.authors).toEqual(["Wall author"]);
    await page.getByRole("button", { name: "书签排序" }).click();
    await page.getByText("随机排列", { exact: true }).click();
    await expect.poll(() => queries.at(-1).order).toBe("random");
    await expect(wall.locator(".wall-cell")).toHaveCount(24);
    const seed = queries.at(-1).seed;
    await wall.evaluate(el => { el.scrollTop = el.scrollHeight; });
    await expect(wall.locator(".wall-cell")).toHaveCount(28);
    expect(queries.at(-1)).toMatchObject({ page: 2, seed, filters: { authors: ["Wall author"] } });
    await wall.evaluate(el => { el.scrollTop = 630; });
    await page.getByRole("button", { name: "随机浏览" }).click();
    await page.getByRole("button", { name: "书签墙" }).click();
    await expect.poll(() => wall.evaluate(el => el.scrollTop)).toBeGreaterThan(450);
    await expect(wall.locator(".wall-cell")).toHaveCount(28);
    await wall.locator(".wall-caption").nth(1).click();
    await expect(page).toHaveURL(/\/recommendation-reader\/CA100001\?page=2$/);
  });
}
