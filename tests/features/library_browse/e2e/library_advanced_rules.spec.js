const { test, expect } = require("../../../shared/e2e_helpers");

test("smart rules shared with a second browser, edited, then applied to a feed", async ({ page, browser, baseURL }) => {
  test.setTimeout(60000);
  const name = "Shared-" + Date.now();
  await page.goto("/library");
  await page.locator(".toolbar .van-icon-filter-o").click();
  const panel = page.locator(".filter-panel");
  await panel.getByRole("button", { name: "任一满足" }).click();
  await panel.locator(".tag-item", { hasText: "Action" }).first().click();
  await panel.getByRole("button", { name: "状态与范围" }).click();
  await panel.getByLabel("最少页数").fill("2");
  await panel.getByLabel("最多页数").fill("4");
  await panel.getByRole("button", { name: "保存为智能清单" }).click();
  await page.locator(".van-dialog input").fill(name);
  await page.locator(".van-dialog__confirm").click();
  await expect(page.locator(".van-dialog")).toBeHidden();

  const phone = await browser.newPage({ baseURL, viewport: { width: 360, height: 780 } });
  try {
    await phone.goto("/lists");
    const row = phone.locator(".smart-row", { hasText: name });
    await row.getByText("编辑").click();
    const editor = phone.locator(".filter-panel");
    await editor.getByText("状态与范围").click();
    await expect(editor.getByLabel("最少页数")).toHaveValue("2");
    await editor.getByLabel("最多页数").fill("5");
    await editor.getByRole("button", { name: "更新智能清单" }).click();
    await phone.locator(".van-dialog").getByPlaceholder("不限").fill("Alpha");
    await phone.locator(".van-dialog input").last().fill(name + "-edited");
    await phone.locator(".van-dialog__confirm").click();
    await expect(editor).toBeHidden();
    await expect(phone.locator(".active-filters")).toContainText("最多页数：5");
  } finally {
    await phone.close();
  }
  await page.goto("/lists");
  const edited = page.locator(".smart-row", { hasText: name + "-edited" });
  const refresh = page.waitForRequest("**/feed/session/refresh");
  await edited.getByText("随机").click();
  const filters = (await refresh).postDataJSON().filters;
  expect(filters.source).toBe("local");
  expect(filters.keyword).toBe("Alpha");
  expect(JSON.parse(filters.rules)).toMatchObject({ minPages: 2, maxPages: 5, anyTags: ["tag_action"] });
  await expect(page.locator(".feed-card").first()).toBeVisible();
  await page.goto("/lists");
  await edited.getByText("删除").click();
  await page.locator(".van-dialog__confirm").click();
  await expect(edited).toHaveCount(0);
});

test("video lists send repeated filter keys without brackets and omit page ranges", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("app_mode", "video"));
  await page.goto("/library");
  await page.locator(".toolbar .van-icon-filter-o").click();
  const panel = page.locator(".filter-panel");
  await panel.locator(".tag-item").first().click();
  await panel.getByText("状态与范围").click();
  await expect(panel.getByLabel("最少页数")).toHaveCount(0);
  await panel.getByRole("button", { name: "进行中" }).click();
  const query = page.waitForRequest(r => r.url().includes("/video/list?") && r.url().includes("rules="));
  await panel.getByText("确定", { exact: true }).click();
  const params = new URL((await query).url()).searchParams;
  expect(params.getAll("include_tag_ids")).toHaveLength(1);
  expect(JSON.parse(params.get("rules"))).toEqual({ status: "ongoing" });
});

test("mobile diagnostics run on demand and metadata snapshots can be managed", async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 });
  await page.goto("/config");
  await page.getByText("媒体库健康与备份").click();
  const panel = page.locator(".maintenance");
  await panel.getByText("开始检查").click();
  await expect(panel.locator(".report")).toContainText("已检查", { timeout: 15000 });
  const created = page.waitForResponse(r => r.url().endsWith("/library/snapshots") && r.request().method() === "POST");
  await panel.getByText("立即备份").click();
  expect((await (await created).json()).code).toBe(200);
  await expect(panel.locator("section").first()).toContainText("手动备份");
  expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth + 1)).toBe(true);
  await panel.locator("section").first().getByText("删除").click();
  await page.locator(".van-dialog__confirm").click();
  await expect(page.locator(".van-dialog")).toBeHidden();
});
