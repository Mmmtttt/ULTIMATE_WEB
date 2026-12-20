const { chromium, expect } = require("../../comic_frontend/node_modules/@playwright/test");
const plugins = require("../../scripts/gist_extensions.json");
const [action, origin] = process.argv.slice(2);

async function run() {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.route("**/*", route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    let index = 0;
    for (const [key, spec] of Object.entries(plugins)) {
      const id = (++index).toString(16).padStart(32, "0");
      await page.goto(origin + "/config/third-party");
      const install = action === "ui-install";
      const endpoint = install ? "install-github" : spec.id + "/reinstall";
      if (install) {
        await page.getByPlaceholder("仓库地址或 Gist 链接").fill("https://gist.github.com/test/" + id + "/" + key);
      } else {
        const row = page.locator(".plugin-cell").filter({ hasText: spec.id });
        await expect(row).toContainText("Gist 安装");
        await row.click();
      }
      const response = page.waitForResponse(r => r.url().endsWith("/extensions/" + endpoint));
      await page.getByRole("button", { name: install ? "安装" : "更新插件", exact: true }).click();
      const result = await (await response).json();
      expect(result.code, result.msg).toBe(200);
      expect(result.data.plugin_id).toBe(spec.id);
      if (install) await expect(page.getByPlaceholder("仓库地址或 Gist 链接")).toHaveValue("");
      else await expect(page.locator(".extension-meta")).toContainText("9.8.7");
      console.log(action, spec.id);
    }
  } finally {
    await browser.close();
  }
}

run().catch(err => { console.error(err); process.exitCode = 1; });
