const {
  BACKEND_BASE_URL,
  test,
  expect,
  startApiRequestRecorder,
  hasApiCall,
} = require("../../../shared/e2e_helpers");

const PRIMARY_VIDEO_ID = "VA900001";
const VIDEO_TITLE = "Seed Video";

const TRASH_API = `${BACKEND_BASE_URL}/api/v1/video/trash`;

async function videoInTrash(request) {
  const response = await request.get(`${TRASH_API}/list`);
  expect(response.ok()).toBeTruthy();
  const payload = await response.json();
  expect(payload.code, payload.msg).toBe(200);
  return payload.data.some(video => video.id === PRIMARY_VIDEO_ID);
}

async function restoreVideoIfInTrash(request) {
  if (!await videoInTrash(request)) return;
  const response = await request.put(`${TRASH_API}/restore`, { data: { video_id: PRIMARY_VIDEO_ID } });
  expect(response.ok()).toBeTruthy();
  const payload = await response.json();
  expect(payload.code, payload.msg).toBe(200);
  expect(await videoInTrash(request)).toBe(false);
}

test("video detail page updates score via API", async ({ page }) => {
  const apiRequests = startApiRequestRecorder(page);

  await page.goto(`/video/${PRIMARY_VIDEO_ID}`);
  await expect(page.locator(".video-title, .detail-title").first()).toContainText(VIDEO_TITLE);

  const rateOptions = page.getByRole("radio");
  const optionCount = await rateOptions.count();
  let targetIndex = -1;
  for (let index = 0; index < optionCount; index += 1) {
    const checked = await rateOptions.nth(index).getAttribute("aria-checked");
    if (checked !== "true") {
      targetIndex = index;
      break;
    }
  }
  if (targetIndex < 0) {
    targetIndex = 0;
  }
  const rateComponent = rateOptions.nth(targetIndex);
  await rateComponent.click();

  await expect
    .poll(
      () =>
        hasApiCall(
          apiRequests,
          (item) => item.url.includes("/api/v1/video/score") && item.method === "PUT",
        ),
      { timeout: 5000 },
    )
    .toBeTruthy();
});

test("video detail page toggles favorite via API", async ({ page }) => {
  const apiRequests = startApiRequestRecorder(page);

  await page.goto(`/video/${PRIMARY_VIDEO_ID}`);
  await expect(page.locator(".video-title, .detail-title").first()).toContainText(VIDEO_TITLE);

  // van-icon 渲染为 <i> 元素，不是 <button>
  const favoriteButton = page.locator('[title="收藏"], [title="取消收藏"]');
  await favoriteButton.click();

  await expect
    .poll(
      () =>
        hasApiCall(
          apiRequests,
          (item) => item.url.includes("/api/v1/list/video/favorite/toggle") && item.method === "PUT",
        ),
      { timeout: 5000 },
    )
    .toBeTruthy();
});

test("video detail page moves to trash via API", async ({ page, request }) => {
  await restoreVideoIfInTrash(request);
  try {
    await page.goto(`/video/${PRIMARY_VIDEO_ID}`);
    await expect(page.locator(".video-title, .detail-title").first()).toContainText(VIDEO_TITLE);
    await page.getByRole("button", { name: "删除" }).click();
    const moved = page.waitForResponse(response =>
      response.url() === `${TRASH_API}/move` && response.request().method() === "PUT"
    );
    await page.locator(".van-dialog__confirm").click();
    // The success handler navigates back, so Chromium may already have released the body.
    expect((await moved).ok()).toBeTruthy();
    expect(await videoInTrash(request)).toBe(true);
  } finally {
    // The default UI mode is comic. Restore the exact video directly, even after a failed assertion.
    await restoreVideoIfInTrash(request);
  }
});

test("video detail page tag click navigates to library with filter", async ({ page }) => {
  await page.goto(`/video/${PRIMARY_VIDEO_ID}`);
  await expect(page.locator(".video-title, .detail-title").first()).toContainText(VIDEO_TITLE);

  const tagItem = page.locator(".tag-item").first();
  if (await tagItem.isVisible().catch(() => false)) {
    await tagItem.click();
    await expect(page).toHaveURL(/\/library/);
  }
});
