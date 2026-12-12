const { test, expect } = require("../../../shared/e2e_helpers");

const total = 1200;
const resume = 631;

async function openLongReader(page, {
  reversed = false, vertical = false, preview = false, streaming = false, touch = false,
} = {}) {
  await page.setViewportSize({ width: 600, height: 800 });
  await page.addInitScript((config) => {
    localStorage.setItem("comic_config", JSON.stringify(config));
  }, {
    defaultPageMode: vertical ? "up_down" : "left_right",
    leftRightReadingReversed: reversed,
    singlePageBrowsing: false,
  });
  const saved = [];
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  const pages = Array.from({ length: total }, (_, i) => i + 1);
  let cached = streaming ? [] : pages;
  await page.route("**/api/v1/**", async route => {
    const url = new URL(route.request().url());
    const reply = data => route.fulfill({ json: { code: 200, data } });
    if (url.pathname.endsWith("/detail")) {
      return reply({ id: "LONG", current_page: resume, total_page: total });
    }
    if (url.pathname.endsWith("/images")) return reply(pages);
    if (url.pathname.endsWith("/cache/status")) return reply({ is_cached: cached.length > 0, cached_pages: cached });
    if (url.pathname.endsWith("/cache/download")) {
      cached = pages.slice(0, 640);
      await gate;
      cached = pages;
      return reply({ total_pages: total });
    }
    if (url.pathname.endsWith("/progress")) saved.push(route.request().postDataJSON().current_page);
    if (!url.pathname.endsWith("/image")) return reply({});
    const n = Number(url.searchParams.get("page_num"));
    if (![resume, resume + 1, 1073].includes(n)) await gate;
    const width = n % 2 ? 600 : 420;
    const height = vertical && n % 2 === 0 ? 520 : 800;
    return route.fulfill({
      contentType: "image/svg+xml",
      body: `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}"><rect width="100%" height="100%" fill="gray"/></svg>`,
    });
  });
  await page.goto(`/${preview ? "recommendation-reader" : "reader"}/LONG`, { waitUntil: "domcontentloaded" });
  const image = n => page.locator(".comic-image").nth(reversed ? -n : n - 1);
  await expect.poll(() => image(resume).evaluate(img => img.naturalWidth)).toBe(600);
  if (touch) await page.touchscreen.tap(300, 400);
  else await page.keyboard.press("m");
  await expect(page.locator(".progress-slider")).toHaveValue(String(resume));
  return { image, release, saved };
}

for (const reversed of [false, true]) {
  test(`continuous ${reversed ? "RTL" : "LTR"}: immediate scroll survives late images`, async ({ page }) => {
    const { image, release, saved } = await openLongReader(page, { reversed });
    const target = image(resume + 1);
    await expect.poll(() => target.evaluate(img => img.naturalWidth)).toBe(420);
    await page.mouse.move(300, 400);
    await page.mouse.wheel(reversed ? -410 : 550, 0);
    await expect(page.locator(".progress-slider")).toHaveValue(String(resume + 1), { timeout: 1500 });
    const x = await target.evaluate(el => el.getBoundingClientRect().left);
    release();
    await expect.poll(() => image(resume + 2).evaluate(img => img.naturalWidth)).toBeGreaterThan(0);
    await expect.poll(() => saved.at(-1)).toBe(resume + 1);
    expect(Math.abs(await target.evaluate(el => el.getBoundingClientRect().left) - x)).toBeLessThan(2);
    await expect(page.locator(".progress-slider")).toHaveValue(String(resume + 1));
  });
}

test.describe("touch preview reader", () => {
  test.use({ hasTouch: true, isMobile: true });

  test("RTL swipe during progressive caching keeps the visible page when more pages arrive", async ({ page }) => {
    const { image, release, saved } = await openLongReader(page, {
      reversed: true, preview: true, streaming: true, touch: true,
    });
    const target = image(resume + 1);
    await expect.poll(() => target.evaluate(img => img.naturalWidth)).toBe(420);
    const cdp = await page.context().newCDPSession(page);
    const touch = (type, x) => cdp.send("Input.dispatchTouchEvent", {
      type, touchPoints: x ? [{ x, y: 400, id: 1 }] : [],
    });
    await touch("touchStart", 70);
    for (const x of [150, 260, 380, 490]) await touch("touchMove", x);
    const slider = page.locator(".progress-slider");
    await expect(slider).toHaveValue("632");
    const x = await target.evaluate(el => el.getBoundingClientRect().left);
    release();
    await expect(slider).toHaveAttribute("max", String(total));
    await touch("touchEnd");
    await expect.poll(() => saved.at(-1)).toBe(632);
    await expect(slider).toHaveValue("632");
    expect(Math.abs(await target.evaluate(el => el.getBoundingClientRect().left) - x)).toBeLessThan(2);
  });
});

test("continuous zoom: jump, pan to the next page and reset keep the new progress", async ({ page }) => {
  const { image, release, saved } = await openLongReader(page);
  const slider = page.locator(".progress-slider");
  await page.mouse.move(300, 400);
  await page.keyboard.down("Control");
  await page.mouse.wheel(0, -120);
  await page.keyboard.up("Control");
  await expect(page.locator(".desktop-zoom-info")).toBeVisible();
  await slider.evaluate(el => {
    el.value = "1073";
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
  release();
  await expect.poll(() => image(1074).evaluate(img => img.naturalWidth)).toBe(420);
  await expect(image(1073)).toBeInViewport({ ratio: 0.6 });
  await page.mouse.wheel(710, 0);
  await expect(slider).toHaveValue("1074");
  await page.keyboard.press("0");
  await expect(page.locator(".desktop-zoom-info")).toHaveCount(0);
  await expect.poll(() => saved.at(-1)).toBe(1074);
  await expect(slider).toHaveValue("1074");
  await expect(image(1074)).toBeInViewport({ ratio: 0.95 });
});

for (const vertical of [false, true]) {
  test(`continuous ${vertical ? "vertical" : "horizontal"}: latest distant jump wins during resume`, async ({ page }) => {
    const { image, release, saved } = await openLongReader(page, { vertical, preview: !vertical, reversed: !vertical });
    const slider = page.locator(".progress-slider");
    await slider.evaluate(el => {
      for (const n of [110, 1073]) {
        el.value = String(n);
        el.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
    release();
    await expect.poll(() => image(1073).evaluate(img => img.naturalWidth)).toBe(600);
    await expect.poll(() => image(vertical ? 1072 : 1074).evaluate(img => img.naturalWidth)).toBe(420);
    await page.waitForTimeout(500);
    await expect(slider).toHaveValue("1073");
    await expect(page.locator(".page-indicator")).toHaveText("1073 / 1200");
    await expect(image(1073)).toBeInViewport({ ratio: 0.98 });
    expect(saved.at(-1)).toBe(1073);
  });
}
