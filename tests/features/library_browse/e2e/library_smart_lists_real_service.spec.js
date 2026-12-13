const {
  test,
  expect,
  startApiRequestRecorder,
} = require("../../../shared/e2e_helpers");

function hasListRequest(requests, path, keyword) {
  return requests.some((item) => {
    if (item.method !== "GET" || !item.url.includes(path)) return false;
    const url = new URL(item.url);
    return url.searchParams.get("keyword") === keyword;
  });
}

function hasSmartRuleListRequest(requests, path, keyword, minScore) {
  return requests.some((item) => {
    if (item.method !== "GET" || !item.url.includes(path)) return false;
    const url = new URL(item.url);
    return url.searchParams.get("keyword") === keyword
      && url.searchParams.get("min_score") === String(minScore);
  });
}

async function confirmSmartListSave(page, name) {
  const dialog = page.locator(".van-dialog");
  await dialog.locator("input").fill(name);
  await dialog.locator(".van-dialog__confirm").click();
  await expect(dialog).toBeHidden();
}

async function saveCurrentSmartList(page, name) {
  await page.locator(".toolbar .actions .toolbar-action-btn").last().click();
  await page.getByText("保存为智能清单", { exact: true }).last().click();
  await confirmSmartListSave(page, name);
}

async function saveUnappliedAdvancedFilter(page, name, requests) {
  const appliedScoreRequestCount = requests.filter((item) => (
    item.method === "GET" && item.url.includes("/api/v1/comic/list")
    && new URL(item.url).searchParams.has("min_score")
  )).length;
  const filterButton = page.locator(".toolbar .toolbar-action-btn")
    .filter({ has: page.locator(".van-icon-filter-o") }).first();
  await filterButton.click();
  await page.locator(".filter-panel .tab-btn", { hasText: "最低评分" }).click();
  await page.locator(".filter-panel .van-stepper__plus").click();
  await expect(page.locator(".filter-panel .van-stepper input").first()).toHaveValue("0.5");
  await page.getByRole("button", { name: "保存为智能清单" }).click();
  await confirmSmartListSave(page, name);
  await expect(page.locator(".filter-panel")).toBeVisible();
  await page.locator(".filter-panel .van-nav-bar__left").click();
  await expect(page.locator(".filter-panel")).toBeHidden();
  expect(requests.filter((item) => (
    item.method === "GET" && item.url.includes("/api/v1/comic/list")
    && new URL(item.url).searchParams.has("min_score")
  ))).toHaveLength(appliedScoreRequestCount);
}

async function openSmartListFromManage(page, name) {
  await page.goto("/lists");
  const smartRow = page.locator(".smart-list-section .van-cell", { hasText: name });
  await expect(smartRow).toHaveCount(1);
  await smartRow.click();
}

async function deleteSmartListFromManage(page, name) {
  await page.goto("/lists");
  const smartRow = page.locator(".smart-list-section .van-cell", { hasText: name });
  await expect(smartRow).toHaveCount(1);
  await smartRow.getByRole("button", { name: "删除" }).click();
  await page.locator(".van-dialog__confirm").click();
  await expect(smartRow).toHaveCount(0);
}

test("real service smart lists restore, reopen, isolate comic/video modes, and delete", async ({ page }) => {
  const apiRequests = startApiRequestRecorder(page);
  const runId = Date.now().toString(36);
  const comicName = `E2E 智能漫画 ${runId}`;
  const videoName = `E2E 智能视频 ${runId}`;
  const comicKeyword = `smart-comic-${runId}`;
  const videoKeyword = `smart-video-${runId}`;

  await page.goto("/library");
  const searchInput = page.locator(".toolbar-search input").first();
  await expect(searchInput).toBeVisible();
  await searchInput.fill(comicKeyword);
  await expect
    .poll(() => hasListRequest(apiRequests, "/api/v1/comic/list", comicKeyword), { timeout: 15000 })
    .toBeTruthy();
  await saveUnappliedAdvancedFilter(page, comicName, apiRequests);

  const comicSaveRequest = apiRequests.find((item) => {
    if (item.method !== "PUT" || !item.url.includes("/api/v1/ui-state")) return false;
    try {
      const body = JSON.parse(item.body || "{}");
      return body.scope?.startsWith("smart_lists_")
        && body.state?.items?.some((entry) => entry.name === comicName);
    } catch {
      return false;
    }
  });
  expect(comicSaveRequest, "save should use the real ui-state endpoint").toBeTruthy();
  const savedComic = JSON.parse(comicSaveRequest.body).state.items.find((entry) => entry.name === comicName);
  expect(savedComic.source).toBe("library");
  expect(savedComic.contentType).toBe("comic");
  expect(savedComic.state.searchKeyword).toBe(comicKeyword);
  expect(savedComic.state.minScore).toBe(0.5);

  await openSmartListFromManage(page, comicName);
  await expect(page).toHaveURL(/\/library/);
  await expect(page.locator(".toolbar-search input").first()).toHaveValue(comicKeyword);
  await expect
    .poll(() => hasSmartRuleListRequest(apiRequests, "/api/v1/comic/list", comicKeyword, 0.5), { timeout: 15000 })
    .toBeTruthy();

  const comicRequestCount = apiRequests.filter((item) => {
    return item.method === "GET" && item.url.includes("/api/v1/comic/list")
      && new URL(item.url).searchParams.get("keyword") === comicKeyword
      && new URL(item.url).searchParams.get("min_score") === "0.5";
  }).length;
  await openSmartListFromManage(page, comicName);
  await expect(page.locator(".toolbar-search input").first()).toHaveValue(comicKeyword);
  await expect
    .poll(() => apiRequests.filter((item) => (
      item.method === "GET" && item.url.includes("/api/v1/comic/list")
      && new URL(item.url).searchParams.get("keyword") === comicKeyword
      && new URL(item.url).searchParams.get("min_score") === "0.5"
    )).length, { timeout: 15000 })
    .toBeGreaterThan(comicRequestCount);
  await expect(page.locator(".smart-list-section")).toHaveCount(0);

  const modeSwitch = page.locator(".sidebar .mode-switch");
  await modeSwitch.click();
  await expect(modeSwitch).toHaveClass(/is-video/);
  await expect(page.locator(".toolbar-search input").first()).toHaveAttribute("placeholder", "实时搜索视频...");
  const videoSearchInput = page.locator(".toolbar-search input").first();
  await videoSearchInput.fill(videoKeyword);
  await expect
    .poll(() => hasListRequest(apiRequests, "/api/v1/video/list", videoKeyword), { timeout: 15000 })
    .toBeTruthy();
  await saveCurrentSmartList(page, videoName);

  const videoSaveRequest = apiRequests.find((item) => {
    if (item.method !== "PUT" || !item.url.includes("/api/v1/ui-state")) return false;
    try {
      const body = JSON.parse(item.body || "{}");
      return body.scope === JSON.parse(comicSaveRequest.body).scope
        && body.state?.items?.some((entry) => entry.name === videoName);
    } catch {
      return false;
    }
  });
  expect(videoSaveRequest, "video rule should be saved in the same space scope").toBeTruthy();
  const smartItems = JSON.parse(videoSaveRequest.body).state.items;
  expect(smartItems.find((entry) => entry.name === comicName).contentType).toBe("comic");
  expect(smartItems.find((entry) => entry.name === videoName).contentType).toBe("video");
  expect(smartItems.find((entry) => entry.name === videoName).state.searchKeyword).toBe(videoKeyword);

  await openSmartListFromManage(page, comicName);
  await expect(page.locator(".sidebar .mode-switch")).not.toHaveClass(/is-video/);
  await expect(page.locator(".toolbar-search input").first()).toHaveValue(comicKeyword);
  await expect
    .poll(() => hasSmartRuleListRequest(apiRequests, "/api/v1/comic/list", comicKeyword, 0.5), { timeout: 15000 })
    .toBeTruthy();

  await openSmartListFromManage(page, videoName);
  await expect(page.locator(".sidebar .mode-switch")).toHaveClass(/is-video/);
  await expect(page.locator(".toolbar-search input").first()).toHaveValue(videoKeyword);
  await expect
    .poll(() => hasListRequest(apiRequests, "/api/v1/video/list", videoKeyword), { timeout: 15000 })
    .toBeTruthy();

  await deleteSmartListFromManage(page, comicName);
  await deleteSmartListFromManage(page, videoName);
  const smartListWrites = apiRequests.filter((item) => {
    if (item.method !== "PUT" || !item.url.includes("/api/v1/ui-state")) return false;
    try {
      const body = JSON.parse(item.body || "{}");
      return body.scope?.startsWith("smart_lists_");
    } catch {
      return false;
    }
  });
  expect(smartListWrites.length).toBeGreaterThanOrEqual(4);
  const finalSmartListState = JSON.parse(smartListWrites.at(-1).body).state;
  expect(finalSmartListState.items).toEqual([]);
});
