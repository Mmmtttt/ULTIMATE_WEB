const {
  test,
  expect,
  startApiRequestRecorder,
  hasApiCall,
  buildPaginatedData,
} = require("../../../shared/e2e_helpers");

function buildComic(id, title, author) {
  return {
    id,
    title,
    title_jp: "",
    author,
    desc: `${title} detail`,
    cover_path: `/static/mock/${id}.jpg`,
    total_page: 12,
    current_page: 1,
    score: 8.2,
    tag_ids: [],
    tags: [],
    list_ids: [],
    create_time: "2026-05-17T08:00:00",
    last_read_time: "2026-05-17T09:00:00",
    is_deleted: false,
    source: "local",
  };
}

function buildRecommendation(id, title, author) {
  return {
    id,
    title,
    title_jp: "",
    author,
    desc: `${title} detail`,
    cover_path: `/static/mock/${id}.jpg`,
    total_page: 8,
    current_page: 1,
    score: 8.0,
    tag_ids: [],
    tags: [],
    list_ids: [],
    create_time: "2026-05-17T08:00:00",
    last_read_time: "2026-05-17T09:00:00",
    is_deleted: false,
    source: "preview",
  };
}

async function installSharedMocks(page) {
  await page.route("https://api.github.com/repos/Mmmtttt/ULTIMATE_WEB/releases/latest", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        tag_name: "0.0.0",
        html_url: "https://github.com/Mmmtttt/ULTIMATE_WEB/releases",
      }),
    });
  });

  await page.route("**/api/v1/ui-state**", async (route) => {
    const request = route.request();
    if (request.method() === "GET") {
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ code: 200, data: { state: null } }),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ code: 200, data: { ok: true } }),
    });
  });

  await page.route("**/api/v1/list/list**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ code: 200, data: [] }),
    });
  });

  await page.route("**/api/v1/author/list**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ code: 200, data: [] }),
    });
  });

  await page.route("**/api/v1/tag/list**", async (route) => {
    const url = new URL(route.request().url());
    const contentType = url.searchParams.get("content_type") || "comic";
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        code: 200,
        data: contentType === "video"
          ? []
          : [
              { id: "tag_a", name: "Alpha", comic_count: 2 },
              { id: "tag_b", name: "Beta", comic_count: 1 },
            ],
      }),
    });
  });
}

async function assertRealtimeSearch(page, options) {
  const apiRequests = startApiRequestRecorder(page);
  const { path, listPattern, items, expectedListApiPath, placeholder } = options;

  await installSharedMocks(page);
  await page.route(listPattern, async (route) => {
    const keyword = String(new URL(route.request().url()).searchParams.get("keyword") || "").trim().toLowerCase();
    const filtered = keyword
      ? items.filter((item) =>
          [item.title, item.author, item.desc]
            .filter(Boolean)
            .some((field) => String(field).toLowerCase().includes(keyword)),
        )
      : items;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ code: 200, data: buildPaginatedData(filtered) }),
    });
  });

  await page.goto(path);
  const searchInput = page.locator(".toolbar-search input").first();
  await expect(searchInput).toHaveAttribute("placeholder", placeholder);
  await expect(page.locator(".media-card")).toHaveCount(items.length);

  await searchInput.fill("Aurora");
  await expect
    .poll(
      () =>
        hasApiCall(
          apiRequests,
          (item) =>
            item.url.includes(expectedListApiPath) &&
            item.url.includes("keyword=Aurora"),
        ),
      { timeout: 5000 },
    )
    .toBeTruthy();
  await expect(page.locator(".media-card", { hasText: "Aurora" })).toHaveCount(1);
  await expect(page.locator(".media-card", { hasText: "Nebula" })).toHaveCount(0);
  await expect(page.locator(".media-card", { hasText: "Harbor" })).toHaveCount(0);

  await searchInput.fill("Harbor");
  await expect
    .poll(
      () =>
        hasApiCall(
          apiRequests,
          (item) =>
            item.url.includes(expectedListApiPath) &&
            item.url.includes("keyword=Harbor"),
        ),
      { timeout: 5000 },
    )
    .toBeTruthy();
  await expect(page.locator(".media-card", { hasText: "Harbor" })).toHaveCount(1);
  await expect(page.locator(".media-card", { hasText: "Aurora" })).toHaveCount(0);

  await page.locator(".toolbar-search .toolbar-search-clear").click();
  await expect(searchInput).toHaveValue("");
  await expect
    .poll(
      () =>
        hasApiCall(
          apiRequests,
          (item) =>
            item.url.includes(expectedListApiPath) &&
            !item.url.includes("keyword="),
        ),
      { timeout: 5000 },
    )
    .toBeTruthy();
  await expect(page.locator(".media-card")).toHaveCount(items.length);
}

for (const library of ["library", "preview"]) {
  test(`${library} keeps video keywords entered while restoring the new mode`, async ({ page }) => {
    const scope = library + "_state_video";
    const path = library === "library" ? "/api/v1/video/list" : "/api/v1/video/recommendation/list";
    const keyword = "just-typed";
    let release;
    const pending = new Promise(resolve => { release = resolve; });
    await page.route("**/api/v1/ui-state?**", async route => {
      if (new URL(route.request().url()).searchParams.get("scope") !== scope) return route.continue();
      await pending;
      await route.fulfill({ json: { code: 200, data: { state: { searchKeyword: "old", minScore: 3 } } } });
    });
    await page.goto("/" + library);
    const restoring = page.waitForRequest(r => new URL(r.url()).searchParams.get("scope") === scope);
    await page.locator(".sidebar .mode-switch").click();
    await restoring;
    const input = page.locator(".toolbar-search input").first();
    await input.fill(keyword);
    const result = page.waitForRequest(r => {
      const url = new URL(r.url());
      return url.pathname === path && url.searchParams.get("min_score") === "3";
    });
    release();
    expect(new URL((await result).url()).searchParams.get("keyword")).toBe(keyword);
    await expect(input).toHaveValue(keyword);
  });
}

test("library search filters local items immediately without manual submit", async ({ page }) => {
  await assertRealtimeSearch(page, {
    path: "/library",
    listPattern: "**/api/v1/comic/list**",
    expectedListApiPath: "/api/v1/comic/list",
    placeholder: "实时搜索漫画...",
    items: [
      buildComic("comic-a", "Aurora Comic", "Author Aurora"),
      buildComic("comic-b", "Nebula Comic", "Author Nebula"),
      buildComic("comic-c", "Harbor Story", "Author Harbor"),
    ],
  });
});

test("preview search filters preview items immediately without manual submit", async ({ page }) => {
  await assertRealtimeSearch(page, {
    path: "/preview",
    listPattern: "**/api/v1/recommendation/list**",
    expectedListApiPath: "/api/v1/recommendation/list",
    placeholder: "实时搜索推荐漫画...",
    items: [
      buildRecommendation("rec-a", "Aurora Preview", "Preview Aurora"),
      buildRecommendation("rec-b", "Nebula Preview", "Preview Nebula"),
      buildRecommendation("rec-c", "Harbor Preview", "Preview Harbor"),
    ],
  });
});
