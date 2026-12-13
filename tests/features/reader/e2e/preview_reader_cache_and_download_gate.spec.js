const path = require("node:path");
const fs = require("node:fs/promises");

const {
  test,
  expect,
  startApiRequestRecorder,
  hasApiCall,
} = require("../../../shared/e2e_helpers");

const BACKEND_BASE_URL = process.env.E2E_BACKEND_BASE_URL || "http://127.0.0.1:5010";
const CACHED_RECOMMENDATION_ID = "CA910001";
const UNCACHED_RECOMMENDATION_ID = "CA910002";
const PARTIAL_CACHE_RECOMMENDATION_ID = "CA910006";
const PNG_1X1 = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/w8AAgMBgN6QHdwAAAAASUVORK5CYII=",
  "base64",
);

async function setReaderDefaultConfig(page, overrides = {}) {
  await page.addInitScript((overrideConfig) => {
    let existing = {};
    try {
      existing = JSON.parse(window.localStorage.getItem("comic_config") || "{}");
    } catch (error) {
      existing = {};
    }
    window.localStorage.setItem(
      "comic_config",
      JSON.stringify({
        defaultPageMode: "left_right",
        defaultBackground: "white",
        autoHideToolbar: true,
        showPageNumber: true,
        autoDownloadPreviewImportAssets: true,
        ...existing,
        ...overrideConfig,
      }),
    );
  }, overrides);
}

async function apiJson(response) {
  const payload = await response.json();
  return payload;
}

async function getRuntimeDataDir(request) {
  const response = await request.get(`${BACKEND_BASE_URL}/api/v1/config/system`);
  expect(response.ok()).toBeTruthy();
  const payload = await apiJson(response);
  expect(payload.code).toBe(200);
  expect(payload.data.current_runtime_data_dir).toBeTruthy();
  return payload.data.current_runtime_data_dir;
}

async function deleteRecommendationIfExists(request, recommendationId) {
  await request.delete(`${BACKEND_BASE_URL}/api/v1/recommendation/delete`, {
    params: { recommendation_id: recommendationId },
  });
}

async function addRecommendation(
  request,
  recommendationId,
  title,
  totalPage = 3,
  options = {},
) {
  const { currentPage = 1 } = options;
  await deleteRecommendationIfExists(request, recommendationId);
  const response = await request.post(`${BACKEND_BASE_URL}/api/v1/recommendation/add`, {
    data: {
      id: recommendationId,
      title,
      author: "Reader Gate Bot",
      total_page: totalPage,
      current_page: currentPage,
      score: 8.5,
      cover_path: "/static/cover/CA/100001.png",
      storage_path_relative: `recommendation_cache/comic/CA/${recommendationId.replace(/^CA/, "")}`,
      storage_path_kind: "preview_cache_dir",
      tag_ids: ["tag_action"],
    },
  });
  expect(response.ok()).toBeTruthy();
  const payload = await apiJson(response);
  expect(payload.code).toBe(200);
}

async function seedRecommendationCache(runtimeDataDir, recommendationId, pageCount) {
  const originalId = recommendationId.replace(/^CA/, "");
  const cacheDir = path.join(
    runtimeDataDir,
    "recommendation_cache",
    "comic",
    "CA",
    originalId,
  );
  await fs.mkdir(cacheDir, { recursive: true });
  for (let page = 1; page <= pageCount; page += 1) {
    const file = path.join(cacheDir, `${String(page).padStart(3, "0")}.png`);
    await fs.writeFile(file, PNG_1X1);
  }
}

async function seedRecommendationCachePage(runtimeDataDir, recommendationId, pageNum) {
  const originalId = recommendationId.replace(/^CA/, "");
  const cacheDir = path.join(
    runtimeDataDir,
    "recommendation_cache",
    "comic",
    "CA",
    originalId,
  );
  await fs.mkdir(cacheDir, { recursive: true });
  const file = path.join(cacheDir, `${String(pageNum).padStart(3, "0")}.png`);
  await fs.writeFile(file, PNG_1X1);
}

async function clearRecommendationCache(runtimeDataDir, recommendationId) {
  const originalId = recommendationId.replace(/^CA/, "");
  const cacheDir = path.join(
    runtimeDataDir,
    "recommendation_cache",
    "comic",
    "CA",
    originalId,
  );
  await fs.rm(cacheDir, { recursive: true, force: true });
}

async function openReaderAndShowMenu(page, url) {
  await page.goto(url);
  await expect(page.locator(".reader-content")).toBeVisible();
  const image = page.locator(".comic-image").first();
  await expect(image).toBeVisible();
  await page.keyboard.press("m");
  await expect(page.locator(".control-bar")).toBeVisible();
}

async function waitPageIndicator(page, expectedText) {
  const indicator = page.locator(".page-indicator");
  await expect(indicator).toBeVisible();
  await expect
    .poll(async () => {
      const raw = (await indicator.textContent()) || "";
      return raw.replace(/\s+/g, "");
    })
    .toContain(expectedText.replace(/\s+/g, ""));
}

async function showReaderMenuByKeyboard(page) {
  await expect(page.locator(".reader-content")).toBeVisible();
  await expect(page.locator(".comic-image").first()).toBeVisible();
  await page.keyboard.press("m");
  const controlBar = page.locator(".control-bar");
  const visible = await controlBar.isVisible().catch(() => false);
  if (!visible) {
    await page.locator(".reader-content").click({ position: { x: 12, y: 12 } });
  }
  await expect(controlBar).toBeVisible();
}

/**
 * 用例描述:
 * - 用例目的: 看护“预览阅读页命中本地缓存”分支，确保不会误触发整本下载，并保持进度上报链路。
 * - 测试步骤:
 *   1. 通过后端接口新增一个预览漫画，并在 runtime recommendation_cache 写入 3 页真实图片。
 *   2. 打开 /recommendation-reader/{id}?page=2。
 *   3. 校验页码恢复、缓存图片 URL、模式切换后的锚点页与进度上报。
 *   4. 校验请求链路包含 cache/status，不包含 cache/download。
 * - 预期结果:
 *   1. 阅读页直接可读，页码为 2/3。
 *   2. 图片来源是 /api/v1/recommendation/cache/image。
 *   3. 不触发 /api/v1/recommendation/cache/download。
 *   4. 下一页后触发 /api/v1/recommendation/progress 且 current_page=3。
 * - 历史变更:
 *   - 2026-03-24: 初始创建，建立预览缓存命中路径的端到端看护。
 */
test("preview reader uses cached pages and skips full download call", async ({
  page,
  request,
}) => {
  await setReaderDefaultConfig(page, { defaultPageMode: "left_right" });
  const runtimeDataDir = await getRuntimeDataDir(request);
  await addRecommendation(request, CACHED_RECOMMENDATION_ID, "Reader Gate Cached", 3);
  await seedRecommendationCache(runtimeDataDir, CACHED_RECOMMENDATION_ID, 3);

  const apiRequests = startApiRequestRecorder(page);
  await openReaderAndShowMenu(
    page,
    `/recommendation-reader/${CACHED_RECOMMENDATION_ID}?page=2`,
  );
  await waitPageIndicator(page, "2/3");

  await expect
    .poll(async () => {
      const src = await page.locator(".comic-image").nth(1).getAttribute("src");
      return src || "";
    })
    .toContain(`/api/v1/recommendation/cache/image?recommendation_id=${CACHED_RECOMMENDATION_ID}&page_num=2`);

  const progressRequestPromise = page.waitForRequest(
    (req) =>
      req.method() === "PUT" &&
      req.url().includes("/api/v1/recommendation/progress") &&
      (req.postData() || "").includes(`"recommendation_id":"${CACHED_RECOMMENDATION_ID}"`) &&
      (req.postData() || "").includes('"current_page":3'),
    { timeout: 8000 },
  );

  await page.keyboard.press("ArrowRight");
  await waitPageIndicator(page, "3/3");
  await progressRequestPromise;

  await page.locator(".mode-btn").click();
  await expect(page.locator(".up-down-mode")).toBeVisible();
  await waitPageIndicator(page, "3/3");

  expect(
    hasApiCall(
      apiRequests,
      (item) =>
        item.method === "GET" &&
        item.url.includes("/api/v1/recommendation/cache/status") &&
        item.url.includes(`recommendation_id=${CACHED_RECOMMENDATION_ID}`),
    ),
  ).toBeTruthy();
  expect(
    hasApiCall(
      apiRequests,
      (item) =>
        item.method === "POST" &&
        item.url.includes("/api/v1/recommendation/cache/download"),
    ),
  ).toBeFalsy();
});

/**
 * 用例描述:
 * - 用例目的: 看护“预览阅读页命中部分缓存”分支，确保缺页续下必须由详情页检查更新手动触发。
 * - 测试步骤:
 *   1. 新增 total_page=5 的预览漫画，并只写入 3 页缓存图片。
 *   2. 打开 /recommendation-reader/{id}?page=2。
 *   3. 校验阅读页可直接显示已缓存页，并提示缓存不完整。
 *   4. 校验请求链路不触发 /api/v1/recommendation/cache/download。
 * - 预期结果:
 *   1. 阅读页直接可读，当前可读页码为 2/3。
 *   2. 页面提示缓存不完整。
 *   3. 不自动续下、不触发整本下载。
 * - 历史变更:
 *   - 2026-09-09: 将部分缓存续下调整为详情页检查更新手动触发。
 */
test("preview reader shows partial cache without auto resume download", async ({
  page,
  request,
}) => {
  await setReaderDefaultConfig(page, { defaultPageMode: "left_right" });
  const runtimeDataDir = await getRuntimeDataDir(request);
  await addRecommendation(request, PARTIAL_CACHE_RECOMMENDATION_ID, "Reader Gate Partial Cache", 5);
  await seedRecommendationCache(runtimeDataDir, PARTIAL_CACHE_RECOMMENDATION_ID, 3);

  const apiRequests = startApiRequestRecorder(page);
  await openReaderAndShowMenu(
    page,
    `/recommendation-reader/${PARTIAL_CACHE_RECOMMENDATION_ID}?page=2`,
  );
  await waitPageIndicator(page, "2/3");

  await expect(page.locator(".download-progress-inline")).toContainText("缓存不完整");

  expect(
    hasApiCall(
      apiRequests,
      (item) =>
        item.method === "POST" &&
        item.url.includes("/api/v1/recommendation/cache/download"),
    ),
  ).toBeFalsy();
});

test("preview bookmarks use the page number returned by cache status, not the image filename", async ({ page, request }) => {
  const dir = await getRuntimeDataDir(request);
  const id = "CA910025";
  await addRecommendation(request, id, "Sparse preview", 9);
  await clearRecommendationCache(dir, id);
  for (const n of [2, 5, 7]) await seedRecommendationCachePage(dir, id, n);
  await setReaderDefaultConfig(page, { defaultPageMode: "left_right" });
  const requests = startApiRequestRecorder(page);
  await openReaderAndShowMenu(page, `/recommendation-reader/${id}?page=2`);
  await waitPageIndicator(page, "2/3");
  await expect(page.locator(".comic-image").nth(1)).toHaveAttribute("src", /page_num=2/);
  // Local directories use consecutive ordinals. Also exercise providers returning explicit page gaps.
  await page.route("**/recommendation/cache/status?**", route => route.fulfill({
    json: { code: 200, data: { is_cached: true, cached_pages: [2, 5, 7] } },
  }));
  await page.route("**/recommendation/cache/image?**", route => route.fulfill({
    contentType: "image/png", body: PNG_1X1,
  }));
  await openReaderAndShowMenu(page, `/recommendation-reader/${id}?page=5`);
  await waitPageIndicator(page, "2/3");
  await expect(page.locator(".comic-image").nth(1)).toHaveAttribute("src", /page_num=5/);
  const saved = page.waitForResponse(r => r.url().includes("/history/positions")
    && r.request().method() === "POST" && r.request().postDataJSON().kind === "bookmark");
  await page.getByText("收藏本页").click();
  expect((await (await saved).json()).data).toMatchObject({
    content_id: id, source: "preview", position: 5, total: 9,
  });
  expect(requests.some(r => r.url.includes("/recommendation/cache/download"))).toBe(false);
});

/**
 * 用例描述:
 * - 用例目的: 看护当前“未缓存 + 第三方关闭”下的失败回退行为，防止阅读页卡死或无提示。
 * - 测试步骤:
 *   1. 新增一个未缓存的预览漫画。
 *   2. 打开 /recommendation-reader/{id}。
 *   3. 校验请求链路触发 cache/status 与 cache/download，并进入错误态。
 * - 预期结果:
 *   1. 发起 /api/v1/recommendation/cache/download 请求。
 *   2. 页面显示 error 容器，不渲染 reader-content。
 * - 历史变更:
 *   - 2026-03-24: 初始创建，锁定现阶段未缓存失败分支表现。
 */
/**
 * 用例描述:
 * - 用例目的: 看护预览阅读页在单页浏览模式下的核心行为，确保仅渲染当前页且翻页链路可用。
 * - 测试步骤:
 *   1. 注入 singlePageBrowsing=true 配置并准备 3 页缓存推荐漫画。
 *   2. 打开 /recommendation-reader/{id}?page=2 并展示控制栏。
 *   3. 校验 single-page-mode 生效、仅渲染一张图片、初始页为 2/3。
 *   4. 翻到下一页，校验仍仅渲染一张图片且 URL 切换到 page_num=3。
 * - 预期结果:
 *   1. 预览阅读容器带有 single-page-mode 类。
 *   2. `.comic-image` 数量始终为 1。
 *   3. 页码与图片 URL 随翻页正确更新。
 * - 历史变更:
 *   - 2026-03-24: 新增，覆盖预览阅读单页模式门禁。
 */
test("preview reader single-page mode keeps centered snap paging", async ({
  page,
  request,
}) => {
  const runtimeDataDir = await getRuntimeDataDir(request);
  const recommendationId = "CA910004";

  await setReaderDefaultConfig(page, {
    defaultPageMode: "left_right",
    singlePageBrowsing: true,
  });

  await addRecommendation(request, recommendationId, "Reader Gate Preview Single Page", 3, {
    currentPage: 2,
  });
  await seedRecommendationCache(runtimeDataDir, recommendationId, 3);

  await openReaderAndShowMenu(page, `/recommendation-reader/${recommendationId}?page=2`);
  await expect(page.locator(".left-right-mode.single-page-mode")).toBeVisible();
  await waitPageIndicator(page, "2/3");

  await expect
    .poll(() => page.locator(".left-right-mode .page").count())
    .toBe(3);

  await expect
    .poll(() =>
      page.evaluate(() => {
        const container = document.querySelector(".left-right-mode.single-page-mode");
        if (!container) return Number.POSITIVE_INFINITY;
        const pages = container.querySelectorAll(".page");
        const target = pages[1];
        const image = target?.querySelector("img");
        if (!target || !image) return Number.POSITIVE_INFINITY;
        const c = container.getBoundingClientRect();
        const i = image.getBoundingClientRect();
        const dx = Math.abs((i.left + i.right) / 2 - (c.left + c.right) / 2);
        const dy = Math.abs((i.top + i.bottom) / 2 - (c.top + c.bottom) / 2);
        return Math.max(dx, dy);
      }),
    )
    .toBeLessThan(28);

  await page.evaluate(() => {
    const container = document.querySelector(".left-right-mode.single-page-mode");
    if (!container) return;
    container.scrollLeft = container.clientWidth * 1.45;
  });
  await waitPageIndicator(page, "3/3");

  await expect
    .poll(() =>
      page.evaluate(() => {
        const container = document.querySelector(".left-right-mode.single-page-mode");
        if (!container) return Number.POSITIVE_INFINITY;
        const pages = container.querySelectorAll(".page");
        const target = pages[2];
        const image = target?.querySelector("img");
        if (!target || !image) return Number.POSITIVE_INFINITY;
        const c = container.getBoundingClientRect();
        const i = image.getBoundingClientRect();
        const dx = Math.abs((i.left + i.right) / 2 - (c.left + c.right) / 2);
        const dy = Math.abs((i.top + i.bottom) / 2 - (c.top + c.bottom) / 2);
        return Math.max(dx, dy);
      }),
    )
    .toBeLessThan(28);

  await expect
    .poll(async () => {
      const src = await page.locator(".left-right-mode .page").nth(2).locator(".comic-image").getAttribute("src");
      return src || "";
    })
    .toContain(`/api/v1/recommendation/cache/image?recommendation_id=${recommendationId}&page_num=3`);
});

/**
 * 用例描述:
 * - 用例目的: 看护「预览库后端下载中，前端先展示已下载页」能力，确保不再阻塞到全量下载结束。
 * - 测试步骤:
 *   1. 创建未缓存推荐漫画，清理其缓存目录。
 *   2. 拦截 cache/download 请求并延迟返回成功，模拟后端长耗时下载。
 *   3. 在请求悬而未决期间分批写入第 1/2/3 页真实缓存图片。
 *   4. 校验阅读页已先可见、页数会随缓存增长且仍处于“下载中”状态。
 * - 预期结果:
 *   1. 在 cache/download 返回前，阅读内容已渲染（非 error）。
 *   2. 页码总数从 1 增长到 >=2，且下载进度提示仍可见。
 *   3. cache/download 最终返回后页面保持可读。
 * - 历史变更:
 *   - 2026-03-24: 新增，覆盖预览阅读异步下载渐进显示门禁。
 */
test("preview reader progressively renders cached pages before download call finishes", async ({
  page,
  request,
}) => {
  const runtimeDataDir = await getRuntimeDataDir(request);
  const recommendationId = "CA910005";

  await addRecommendation(request, recommendationId, "Reader Gate Progressive Cache", 5, {
    currentPage: 2,
  });
  await clearRecommendationCache(runtimeDataDir, recommendationId);

  let downloadResponded = false;
  await page.route("**/api/v1/recommendation/cache/download", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 7000));
    downloadResponded = true;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        code: 200,
        msg: "ok",
        data: {
          status: "downloaded",
          total_pages: 5,
          cached_pages: [1, 2, 3, 4, 5],
        },
      }),
    });
  });

  const seedTask = (async () => {
    await page.waitForTimeout(700);
    await seedRecommendationCachePage(runtimeDataDir, recommendationId, 1);
    await page.waitForTimeout(1700);
    await seedRecommendationCachePage(runtimeDataDir, recommendationId, 2);
    await page.waitForTimeout(1700);
    await seedRecommendationCachePage(runtimeDataDir, recommendationId, 3);
  })();

  await page.goto(`/recommendation-reader/${recommendationId}?page=2`);
  await expect(page.locator(".loading")).toBeVisible();
  await expect(page.locator(".reader-content")).toBeVisible({ timeout: 9000 });
  await expect(page.locator(".error")).toHaveCount(0);

  await page.keyboard.press("m");
  await expect(page.locator(".control-bar")).toBeVisible();

  await expect
    .poll(() =>
      page.evaluate(() => {
        const indicator = document.querySelector(".page-indicator");
        const text = (indicator?.textContent || "").replace(/\s+/g, "");
        const parts = text.split("/");
        return Number(parts[1] || 0);
      }),
    )
    .toBeGreaterThanOrEqual(2);

  expect(downloadResponded).toBeFalsy();
  await expect(page.locator(".download-progress-inline")).toBeVisible();

  await seedTask;
  await expect
    .poll(() => downloadResponded, { timeout: 10000 })
    .toBeTruthy();
  await expect(page.locator(".reader-content")).toBeVisible();
});

test("preview reader falls back to error state when uncached download is unavailable", async ({
  page,
  request,
}) => {
  await addRecommendation(request, UNCACHED_RECOMMENDATION_ID, "Reader Gate Uncached", 3);
  await deleteRecommendationIfExists(request, CACHED_RECOMMENDATION_ID);

  const apiRequests = startApiRequestRecorder(page);
  await page.goto(`/recommendation-reader/${UNCACHED_RECOMMENDATION_ID}`);

  await expect(page.locator(".error")).toBeVisible();
  await expect(page.locator(".reader-content")).toHaveCount(0);

  expect(
    hasApiCall(
      apiRequests,
      (item) =>
        item.method === "GET" &&
        item.url.includes("/api/v1/recommendation/cache/status") &&
        item.url.includes(`recommendation_id=${UNCACHED_RECOMMENDATION_ID}`),
    ),
  ).toBeTruthy();
  expect(
    hasApiCall(
      apiRequests,
      (item) =>
        item.method === "POST" &&
        item.url.includes("/api/v1/recommendation/cache/download") &&
        item.body.includes(`"recommendation_id":"${UNCACHED_RECOMMENDATION_ID}"`),
    ),
  ).toBeTruthy();
});

/**
 * 用例描述:
 * - 用例目的: 看护“预览漫画详情 -> 继续阅读”入口，确保会按保存进度进入阅读页并正确显示页码。
 * - 测试步骤:
 *   1. 新增带 current_page=2 的推荐漫画并写入缓存页。
 *   2. 打开推荐详情页并点击“继续阅读”按钮。
 *   3. 校验进入 recommendation-reader 后页码为 2/3。
 * - 预期结果:
 *   1. 路由跳转到 /recommendation-reader/{id}。
 *   2. 阅读页定位到 current_page（2/3）。
 * - 历史变更:
 *   - 2026-03-24: 初始创建，补齐预览详情入口继续阅读看护。
 */
test("recommendation detail continue reading opens reader at saved progress", async ({
  page,
  request,
}) => {
  const runtimeDataDir = await getRuntimeDataDir(request);
  const recommendationId = "CA910003";

  await addRecommendation(request, recommendationId, "Reader Gate Detail Continue", 3, {
    currentPage: 2,
  });
  await seedRecommendationCache(runtimeDataDir, recommendationId, 3);

  await page.goto(`/recommendation/${recommendationId}`);
  const readButton = page.locator(".read-button");
  await expect(readButton).toBeVisible();
  await readButton.click();

  await expect(page).toHaveURL(new RegExp(`/recommendation-reader/${recommendationId}$`));
  await showReaderMenuByKeyboard(page);
  await waitPageIndicator(page, "2/3");
});
