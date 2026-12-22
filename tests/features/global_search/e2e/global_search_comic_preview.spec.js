const { test, expect } = require("../../../shared/e2e_helpers");

const comic = {
  id: "123",
  title: "Remote preview test",
  platform: "comic_alpha",
  cover_path: "/static/default/default_cover.jpg",
  pages: 105,
};
const pages = [1, 2, 3, 4, 5, 25, 45, 65, 85, 105];
const preview = {
  preview_pages: pages,
  preview_urls: pages.map((p) => `https://images.example.test/${p}.svg`),
};
const ok = (route, data) => route.fulfill({ json: { code: 200, data } });

test("search detail shows metadata before remote previews and loads just one row", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const requested = [];
  const localCalls = [];
  const previewCalls = [];
  let release;
  const pending = new Promise((resolve) => { release = resolve; });
  page.on("request", (request) => {
    const path = new URL(request.url()).pathname;
    if (["/api/v1/comic/image", "/api/v1/history/visit"].includes(path)) localCalls.push(path);
  });
  await page.route("**/api/v1/comic/search-third-party**", (route) =>
    ok(route, { results: [comic], page: 1, has_more: false }));
  await page.route("**/api/v1/comic/third-party/detail**", (route) =>
    ok(route, { ...comic, can_resolve_preview: true, preview_pages: [1, 2] }));
  await page.route("**/api/v1/comic/third-party/preview**", async (route) => {
    previewCalls.push(Object.fromEntries(new URL(route.request().url()).searchParams));
    await pending;
    await ok(route, preview);
  });
  await page.route("https://images.example.test/**", (route) => {
    requested.push(new URL(route.request().url()).pathname);
    return route.fulfill({
      contentType: "image/svg+xml",
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="60" height="80"/>',
    });
  });
  await page.goto("/search");
  const input = page.locator("input[type='search']").first();
  await input.fill("preview");
  await input.press("Enter");
  const card = page.locator(".remote-result-card");
  await card.hover();
  expect(previewCalls).toHaveLength(0);
  await card.locator('[title="查看详情"]').click();
  const importButton = page.getByRole("button", { name: "导入到本地" });
  let before;
  try {
    await expect(page.getByText("正在获取预览图")).toBeVisible();
    await expect(page.getByText(comic.title)).toBeVisible();
    await expect(importButton).toBeEnabled();
    before = await importButton.boundingBox();
    await expect.poll(() => previewCalls.length).toBe(1);
    expect(previewCalls[0]).toMatchObject({ comic_id: "123", total_page: "105", platform: "comic_alpha" });
  } finally {
    release();
  }
  const images = page.locator(".preview-image");
  await expect(images).toHaveCount(2);
  await expect.poll(() => requested.slice().sort()).toEqual(["/1.svg", "/2.svg"]);
  // Chromium may recalculate fractional grid pixels after the images decode.
  // The reserved preview row should still keep the action area within a few pixels.
  expect(Math.abs((await importButton.boundingBox()).y - before.y)).toBeLessThan(8);
  await expect(page.locator(".preview-jump-btn")).toHaveCount(0);
  await page.getByRole("button", { name: /显示全部/ }).click();
  await expect(images).toHaveCount(10);
  await expect(page.locator(".preview-page").last()).toHaveText("第105页");
  await images.nth(1).click();
  await expect(page.locator(".van-image-preview__index")).toHaveText(/2\s*\/\s*10/);
  expect(localCalls).toEqual([]);
  expect(previewCalls).toHaveLength(1);
});

test("desktop search detail uses existing preview links without resolving again", async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  let extraCalls = 0;
  await page.route("**/api/v1/comic/third-party/detail**", (route) =>
    ok(route, { ...comic, ...preview, can_resolve_preview: true }));
  await page.route("**/api/v1/comic/third-party/preview**", (route) => {
    extraCalls++;
    return ok(route, preview);
  });
  await page.route("https://images.example.test/**", (route) => route.fulfill({ status: 404 }));
  await page.goto("/comic/123?platform=comic_alpha");
  await expect(page.locator(".preview-item")).toHaveCount(5);
  await expect(page.locator(".preview-image-retry").first()).toBeVisible();
  await expect(page.getByRole("button", { name: "导入到本地" })).toBeEnabled();
  expect(extraCalls).toBe(0);
});

test("failed remote preview can be retried without requesting detail again", async ({ page }) => {
  let details = 0;
  let attempts = 0;
  await page.route("**/api/v1/comic/third-party/detail**", (route) => {
    details++;
    return ok(route, { ...comic, can_resolve_preview: true });
  });
  await page.route("**/api/v1/comic/third-party/preview**", (route) =>
    ok(route, ++attempts === 1 ? { preview_urls: [] } : preview));
  await page.route("https://images.example.test/**", (route) => route.fulfill({ status: 404 }));
  await page.goto("/comic/123?platform=comic_alpha");
  await page.locator(".preview-retry button").click();
  await expect(page.locator(".preview-page").first()).toHaveText("第1页");
  expect(details).toBe(1);
  expect(attempts).toBe(2);
});
