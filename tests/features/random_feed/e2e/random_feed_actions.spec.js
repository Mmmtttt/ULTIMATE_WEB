const { test, expect } = require("../../../shared/e2e_helpers");

test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

async function openControls(page) {
  await page.locator(".feed-image-shell").first().tap({ position: { x: 150, y: 240 } });
  await expect(page.locator(".feed-overlay")).toBeVisible();
}

test("comic feed filters, steps to the next page and opens the same page it bookmarked", async ({ page }) => {
  const comic = {
    mode: "comic", content_id: "CA100001", source: "local", title: "Chapter comic",
    image_url: "/api/v1/comic/image?comic_id=CA100001&page_num=2", page_num: 2, total_pages: 4,
    detail_route_name: "ComicDetail", detail_id: "CA100001",
  };
  await page.route("**/feed/items?**", route => route.fulfill({
    json: { code: 200, data: { items: Array(6).fill(comic) } },
  }));
  await page.goto("/random-feed");
  await openControls(page);
  await page.getByText("筛选", { exact: true }).click();
  const panel = page.locator(".filter-panel");
  await expect(panel.locator(".tab-btn")).toHaveText(["标签", "作者", "清单", "最低评分", "状态与范围", "推荐偏好"]);
  await panel.locator(".tag-item").first().click();
  await panel.getByText("作者", { exact: true }).click();
  await panel.locator(".author-item").first().click();
  await panel.getByText("清单", { exact: true }).click();
  await panel.locator(".list-item").first().click();
  await panel.locator(".list-item").nth(1).click();
  await panel.locator(".tab-btn", { hasText: "最低评分" }).click();
  await panel.locator(".van-stepper__plus").click();
  await panel.getByText("状态与范围", { exact: true }).click();
  await panel.getByRole("button", { name: "未读", exact: true }).click();
  await panel.getByText("推荐偏好", { exact: true }).click();
  await page.getByText("高分优先").click();
  const refresh = page.waitForRequest("**/feed/session/refresh");
  await panel.getByText("确定", { exact: true }).click();
  const filters = (await refresh).postDataJSON().filters;
  expect(filters.preference).toBe("score");
  expect(filters.include_tag_ids).toHaveLength(1);
  expect(filters.authors).toHaveLength(1);
  expect(filters.list_ids).toHaveLength(2);
  expect(filters.min_score).toBe(0.5);
  expect(JSON.parse(filters.rules).status).toBe("unread");
  await expect(page.locator(".feed-overlay")).toBeHidden();
  await openControls(page);
  await page.getByLabel("下一页").click();
  await expect(page.locator(".feed-page")).toContainText("3");
  const save = page.waitForRequest(r => r.method() === "POST" && r.url().includes("/history/positions"));
  await page.getByText("书签", { exact: true }).click();
  expect((await save).postDataJSON()).toMatchObject({ kind: "bookmark", position: 3, content_id: "CA100001" });
  await expect(page.getByText("已保存到书签")).toBeVisible();
  await page.getByText("从此页阅读").click();
  await expect(page).toHaveURL(/\/reader\/CA100001\?page=3$/);
  await page.goBack();
  await expect(page.locator(".feed-page")).toContainText("3");
  const heart = page.locator(".bookmark-toggle");
  await expect(heart).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "书签墙" }).click();
  const card = page.locator(".wall-card").filter({ has: page.locator('img[src*="CA100001&position=3"]') });
  await expect(card.locator("img.loaded")).toBeVisible();
  await card.locator(".wall-picture").click();
  await page.getByRole("button", { name: "从第 3 页阅读" }).click();
  await expect(page).toHaveURL(/\/reader\/CA100001\?page=3$/);
  await page.goBack();
  await expect(card).toBeVisible();
  await page.getByRole("button", { name: "随机浏览" }).click();
  await heart.click();
  await expect(heart).toHaveAttribute("aria-pressed", "false");
  await page.getByRole("button", { name: "书签墙" }).click();
  await expect(card).toHaveCount(0);
});

async function prepareVideo(page, seekable, nativePlayback = false) {
  if (nativePlayback) {
    await page.addInitScript(() => localStorage.setItem("app_mode", "video"));
  } else {
    await mockMedia(page, seekable);
  }
  await openClips(page);
}

async function mockMedia(page, seekable) {
  await page.addInitScript((canSeek) => {
    localStorage.setItem("app_mode", "video");
    const proto = HTMLMediaElement.prototype;
    Object.defineProperties(proto, {
      src: { set(value) {
        this.setAttribute("data-source", value);
        queueMicrotask(() => this.dispatchEvent(new Event("loadedmetadata")));
      } },
      duration: { get() { return 900; } },
      currentTime: { get() { return this.seconds || 0; }, set(v) { this.seconds = canSeek ? v : 0; } },
    });
    proto.play = async function () {
      if (!this.muted && (window.blockSound || (window.audiblePlayer && window.audiblePlayer !== this))) {
        throw new DOMException("Sound requires activation", "NotAllowedError");
      }
      if (!this.muted) window.audiblePlayer = this;
      this.dispatchEvent(new Event("playing"));
    };
    proto.pause = function () { this.dispatchEvent(new Event("pause")); };
  }, seekable);
}

async function openClips(page) {
  await page.route("**/play-urls**", route => route.fulfill({
    json: { code: 200, data: { provider_groups: [{ key: "local", sources: [{ url: "/test.webm" }] }] } },
  }));
  await page.goto("/random-feed");
  await openControls(page);
  const item = {
    mode: "video", content_id: "VA900001", source: "local", clip_episode: 1,
    image_url: "/static/cover/VA/900001.png", detail_route_name: "VideoDetail", detail_id: "VA900001"
  };
  await page.route("**/feed/items?**", route => route.fulfill({
    json: { code: 200, data: { items: Array(6).fill(item) } },
  }));
  await page.getByText("短片", { exact: true }).click();
}

test("native playback advances after swiping with sound enabled", async ({ page }) => {
  // A silent PCM track exercises native seeking and playback without a codec dependency.
  const wav = Buffer.alloc(44 + 8000 * 60, 128);
  wav.write("RIFF");
  wav.writeUInt32LE(wav.length - 8, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24);
  wav.writeUInt32LE(8000, 28);
  wav.writeUInt16LE(1, 32);
  wav.writeUInt16LE(8, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(wav.length - 44, 40);
  await page.route("**/video/local-stream/**", route => {
    const range = route.request().headers().range;
    const start = Number(range?.match(/bytes=(\d+)/)?.[1] || 0);
    const headers = { "Accept-Ranges": "bytes" };
    if (range) headers["Content-Range"] = `bytes ${start}-${wav.length - 1}/${wav.length}`;
    return route.fulfill({ status: range ? 206 : 200, headers, contentType: "audio/wav", body: wav.subarray(start) });
  });
  await prepareVideo(page, true, true);
  await page.getByRole("button", { name: "静音", exact: true }).tap();
  const card = page.locator(".feed-card").nth(1);
  await card.evaluate(el => el.scrollIntoView({ behavior: "instant" }));
  const clip = card.locator("video.clip.ready");
  await expect(clip).toHaveJSProperty("paused", false);
  await expect(clip).toHaveJSProperty("muted", false);
  const start = await clip.evaluate(el => el.currentTime);
  await expect.poll(() => clip.evaluate(el => el.currentTime)).toBeGreaterThan(start + 0.2);
});

test("clip sound follows the current feed until refresh", async ({ page }) => {
  await prepareVideo(page, true);
  const cards = page.locator(".feed-card");
  const first = cards.first().locator("video.clip.ready");
  const second = cards.nth(1).locator("video.clip.ready");
  await expect(first).toHaveJSProperty("muted", true);
  await page.getByRole("button", { name: "静音", exact: true }).tap();
  await expect(first).toHaveJSProperty("muted", false);
  await cards.nth(1).evaluate(el => el.scrollIntoView({ behavior: "instant" }));
  await expect(second).toHaveJSProperty("muted", false);
  await expect(cards.nth(1).getByLabel("暂停片段")).toBeVisible();
  expect(await second.evaluate(el => el === window.audiblePlayer)).toBe(true);
  await page.getByRole("button", { name: "有声", exact: true }).tap();
  await cards.first().evaluate(el => el.scrollIntoView({ behavior: "instant" }));
  await expect(first).toHaveJSProperty("muted", true);
  await page.getByRole("button", { name: "静音", exact: true }).tap();
  await expect(first).toHaveJSProperty("muted", false);
  await openControls(page);
  await page.getByTestId("random-feed-refresh").click();
  await expect(first).toHaveJSProperty("muted", true);
});

test("blocked audible autoplay continues muted and can be unmuted again", async ({ page }) => {
  await prepareVideo(page, true);
  await page.getByRole("button", { name: "静音", exact: true }).tap();
  await page.evaluate(() => { window.blockSound = true; });
  const second = page.locator(".feed-card").nth(1);
  await second.evaluate(el => el.scrollIntoView({ behavior: "instant" }));
  await expect(second.getByLabel("暂停片段")).toBeVisible();
  await expect(second.locator("video")).toHaveJSProperty("muted", true);
  await page.evaluate(() => { window.blockSound = false; });
  await second.getByText("点击开声").tap();
  await expect(second.locator("video")).toHaveJSProperty("muted", false);
  await expect(second.getByLabel("暂停片段")).toBeVisible();
});

test("one active clip loops 30s and sends the current timestamp, not the start, to the original player", async ({ page }) => {
  await prepareVideo(page, true);
  const clip = page.locator("video.clip.ready");
  await expect(clip).toHaveCount(1);
  await expect(clip).toHaveAttribute("data-source", /\/video\/local-stream\/VA900001\?episode=1$/);
  const start = await clip.evaluate(el => el.currentTime);
  expect(start).toBeGreaterThan(0);
  await clip.evaluate(el => {
    el.currentTime += 31;
    el.dispatchEvent(new Event("timeupdate"));
  });
  expect(await clip.evaluate(el => el.currentTime)).toBe(start);
  await clip.evaluate(el => {
    el.currentTime += 7;
    el.dispatchEvent(new Event("timeupdate"));
  });
  await openControls(page);
  const heart = page.locator(".bookmark-toggle");
  await heart.click();
  await expect(heart).toHaveAttribute("aria-pressed", "true");
  await clip.evaluate(el => {
    el.currentTime += 5;
    el.dispatchEvent(new Event("timeupdate"));
  });
  await expect(heart).toHaveAttribute("aria-pressed", "true");
  const deletion = page.waitForRequest(r => r.method() === "DELETE" && r.url().includes("/history/positions"));
  await heart.click();
  expect((await deletion).postDataJSON()).toMatchObject({ position: start + 7, part: 0 });
  await expect(heart).toHaveAttribute("aria-pressed", "false");
  await page.getByText("从这里播放").click();
  await expect(page).toHaveURL(new RegExp("play=1&t=" + (start + 12) + "&part=0"));
  await expect(page.locator("video.clip")).toHaveCount(0);
  await expect.poll(() => page.locator("video.video-element").first().evaluate(el => el.currentTime)).toBe(start + 12);
});

test("a non-seekable source never reports a false clip and allows switching back", async ({ page }) => {
  await prepareVideo(page, false);
  await expect(page.getByText(/片段不可用/)).toBeVisible();
  await openControls(page);
  await expect(page.getByText("从这里播放")).toHaveCount(0);
  await page.getByText("缩略图", { exact: true }).click();
  await expect(page.locator("video.clip")).toHaveCount(0);
  await expect(page.locator(".feed-card img").first()).toBeVisible();
});
