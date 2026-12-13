const { test, expect } = require("../../../shared/e2e_helpers");

const VIDEO_ID = "VA900001";

test("video position panel stays compact and supports keyboard bookmark navigation", async ({ page }) => {
  const positions = [
    {
      kind: "resume", content_type: "video", source: "local", content_id: VIDEO_ID,
      position: 3661, total: 7200, part: 2, title: "Seed Video",
    },
    {
      kind: "bookmark", content_type: "video", source: "local", content_id: VIDEO_ID,
      position: 125, part: 0, note: "重要片段",
    },
  ];
  const mutations = [];

  await page.route("**/api/v1/history/positions**", async (route) => {
    const request = route.request();
    if (request.method() === "GET") {
      const url = new URL(request.url());
      const items = positions.filter((item) => item.content_type === url.searchParams.get("content_type")
        && (!url.searchParams.get("kind") || item.kind === url.searchParams.get("kind"))
        && item.content_id === VIDEO_ID);
      return route.fulfill({ json: { code: 200, data: { items } } });
    }

    const payload = request.postDataJSON();
    mutations.push({ method: request.method(), payload });
    if (request.method() === "DELETE") {
      const index = positions.findIndex((item) => item.kind === "bookmark"
        && item.content_id === payload.content_id && item.position === payload.position
        && item.part === payload.part);
      if (index >= 0) positions.splice(index, 1);
      return route.fulfill({ json: { code: 200, data: { ok: true } } });
    }
    const saved = { ...payload };
    positions.push(saved);
    return route.fulfill({ json: { code: 200, data: saved } });
  });

  await page.goto(`/video/${VIDEO_ID}`);
  await expect(page.locator(".video-title, .detail-title").first()).toContainText("Seed Video");

  const toggle = page.getByRole("button", { name: /精彩瞬间/ });
  await expect(toggle).toHaveAttribute("aria-expanded", "false");
  await expect(toggle).toContainText("1 个书签");
  await expect(page.getByRole("button", { name: /续看 1:01:01/ })).toBeVisible();
  await expect(page.getByText("重要片段")).toBeHidden();

  await toggle.focus();
  await page.keyboard.press("Enter");
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByText("重要片段")).toBeVisible();
  await expect(page.getByRole("button", { name: "删除书签" })).toBeVisible();
  await page.getByRole("button", { name: "删除书签" }).click();
  await expect(toggle).toContainText("0 个书签");
  expect(mutations.some((item) => item.method === "DELETE" && item.payload.kind === "bookmark")).toBeTruthy();
});
