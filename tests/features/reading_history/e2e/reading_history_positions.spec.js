const { test, expect } = require("../../../shared/e2e_helpers");

const comicResume = {
  kind: "resume", content_type: "comic", source: "local", content_id: "C101",
  position: 24, total: 80, part: 0, chapter: "第一章·归来", title: "雾中来信", cover_path: "/covers/C101.jpg",
  updated_at: "2026-12-12T09:30:00",
};
const comicBookmark = {
  kind: "bookmark", content_type: "comic", source: "preview", content_id: "C202",
  position: 9, total: 30, part: 0, chapter: "第二章·转折", note: "情节转折", title: "远岸", cover_path: "/covers/C202.jpg",
  updated_at: "2026-12-11T18:20:00",
};
const videoResume = {
  kind: "resume", content_type: "video", source: "preview", content_id: "V303",
  position: 3661, total: 7200, part: 2, title: "夏日轨迹", cover_path: "/covers/V303.jpg",
  updated_at: "2026-12-10T12:00:00",
};

test("reading history resumes, filters sources, and edits or deletes bookmarks", async ({ page }) => {
  const positions = [comicResume, comicBookmark, videoResume];
  const mutations = [];
  const positionQueries = [];
  await page.route("**/api/v1/history/list**", route => route.fulfill({
    json: { code: 200, data: { items: [
      { id: "C101", source: "local", title: "雾中来信", author: "作者", visited_at: "2026-12-12T09:30:00" },
      { id: "C202", source: "preview", title: "远岸", author: "作者乙", visited_at: "2026-12-11T18:20:00" },
    ] } },
  }));
  await page.route("**/api/v1/history/positions**", async route => {
    const request = route.request();
    if (request.method() === "GET") {
      const url = new URL(request.url());
      positionQueries.push({ content_type: url.searchParams.get("content_type"), kind: url.searchParams.get("kind") });
      const items = positions.filter(item => item.content_type === url.searchParams.get("content_type")
        && (!url.searchParams.get("kind") || item.kind === url.searchParams.get("kind"))
        && (!url.searchParams.get("source") || item.source === url.searchParams.get("source")));
      return route.fulfill({ json: { code: 200, data: { items } } });
    }
    const payload = request.postDataJSON();
    mutations.push({ method: request.method(), payload });
    if (request.method() === "DELETE") {
      const index = positions.findIndex(item => item.kind === payload.kind && item.content_id === payload.content_id
        && item.position === payload.position && item.part === payload.part);
      if (index >= 0) positions.splice(index, 1);
      return route.fulfill({ json: { code: 200, data: { ok: true } } });
    }
    const existing = positions.find(item => item.kind === payload.kind && item.content_id === payload.content_id
      && item.position === payload.position && item.part === payload.part);
    Object.assign(existing || {}, payload);
    return route.fulfill({ json: { code: 200, data: existing } });
  });

  await page.goto("/history");
  await expect(page.getByRole("heading", { name: "阅读记录" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "雾中来信" })).toBeVisible();
  await page.locator(".card-main").filter({ hasText: "雾中来信" }).click();
  await expect(page).toHaveURL(/\/comic\/C101$/);
  await page.goto("/history");
  await page.locator(".card-main").filter({ hasText: "远岸" }).click();
  await expect(page).toHaveURL(/\/recommendation\/C202$/);
  await page.goto("/history");

  await page.getByRole("tab", { name: "继续阅读" }).click();
  await expect(page.getByText("第一章·归来 · 第 24 页 / 80 页")).toBeVisible();
  await page.getByRole("button", { name: "继续阅读" }).click();
  await expect(page).toHaveURL(/\/reader\/C101\?page=24/);
  await page.goBack();
  await page.goto("/history");

  await page.getByRole("tab", { name: "书签" }).click();
  await expect(page.getByRole("tab", { name: "书签" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByText("情节转折")).toBeVisible();
  await page.getByRole("button", { name: "本地", exact: true }).click();
  await expect(page.getByText("还没有漫画书签")).toBeVisible();
  await page.getByRole("button", { name: "预览", exact: true }).click();
  await expect(page.getByText("第二章·转折 · 第 9 页 / 30 页")).toBeVisible();
  await page.getByRole("button", { name: "编辑备注" }).click();
  const noteField = page.getByPlaceholder("写下这处书签的备注");
  await expect(page.locator(".van-field__word-limit")).toContainText("/500");
  await noteField.fill("伏笔回收处");
  await page.locator(".van-dialog__confirm").click();
  await expect(page.getByText("伏笔回收处")).toBeVisible();
  expect(mutations.some(item => item.method === "POST" && item.payload.note === "伏笔回收处"
    && item.payload.chapter === "第二章·转折")).toBeTruthy();

  await page.getByRole("heading", { name: "远岸" }).click();
  await expect(page).toHaveURL(/\/recommendation-reader\/C202\?page=9/);
  await page.goBack();
  await page.goto("/history");
  await page.getByRole("tab", { name: "书签" }).click();
  await expect(page.getByText("伏笔回收处")).toBeVisible();

  await page.getByRole("button", { name: "删除书签" }).click();
  await expect(page.getByText("还没有漫画书签")).toBeVisible();
  expect(mutations.some(item => item.method === "DELETE" && item.payload.kind === "bookmark")).toBeTruthy();

  await page.locator(".history-mode-switch").click();
  await page.getByRole("tab", { name: "继续播放" }).click();
  await expect(page.getByText("第 3 段 · 1:01:01 / 2:00:00")).toBeVisible();
  await page.getByRole("button", { name: "继续播放" }).click();
  await expect(page).toHaveURL(/\/video-recommendation\/V303\?t=3661&part=2&play=1/);
  expect(positionQueries).toContainEqual({ content_type: "comic", kind: "resume" });
  expect(positionQueries).toContainEqual({ content_type: "comic", kind: "bookmark" });
  expect(positionQueries).toContainEqual({ content_type: "video", kind: "resume" });
  expect(positionQueries.every(query => query.kind === "resume" || query.kind === "bookmark")).toBeTruthy();
});
