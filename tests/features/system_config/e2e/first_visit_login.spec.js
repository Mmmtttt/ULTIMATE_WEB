const { test, expect } = require("../../../shared/e2e_helpers");

test("first visit requires login before opening a library deep link", async ({ page }) => {
  // The shared business-test server explicitly opts out of authentication.
  await page.route("**/api/v1/auth/status", route => route.fulfill({
    json: { code: 200, data: { enabled: true, authenticated: false, mode: "private" } },
  }));
  await page.route("**/api/v1/auth/login", route => {
    expect(route.request().postDataJSON()).toEqual({ password: "123456" });
    return route.fulfill({
      json: { code: 200, data: { enabled: true, authenticated: true, mode: "normal" } },
    });
  });

  await page.goto("/library");
  await expect(page).toHaveURL(/\/login\?redirect=(?:%2F|\/)library$/);
  const password = page.locator('input[type="password"]');
  await expect(password).toBeVisible();
  await expect(page.locator(".login-btn")).toBeDisabled();
  await password.fill("123456");
  await password.press("Enter");
  await expect(page).toHaveURL(/\/library$/);
});
