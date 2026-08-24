import { expect, test } from "@playwright/test";

test("@desktop operations panel matches the safe API without simulated progress", async ({ page }) => {
  const api = await page.request.get("http://127.0.0.1:8011/api/v1/operations/status");
  expect(api.ok()).toBe(true);
  const status = await api.json();

  await page.goto("/more");
  const panel = page.getByRole("region", { name: "本机研究运行" });
  await expect(panel).toBeVisible();
  await expect(panel.getByText("正式 VWAP 尚不可用")).toBeVisible();
  await expect(panel.getByText(`月末观察 ${status.maturity.monthly_observations} / 20`)).toBeVisible();
  await expect(panel.getByText(`影子交易日 ${status.maturity.shadow_sessions} / 63`)).toBeVisible();
  await expect(panel).not.toContainText("100%");
  await expect(panel).not.toContainText("DEMO");
});

test("@iphone operations panel has no horizontal overflow or duplicate safe content", async ({ page }) => {
  await page.goto("/more");
  const panel = page.getByRole("region", { name: "本机研究运行" });
  await expect(panel).toBeVisible();
  await expect(panel.getByText("正式 VWAP 尚不可用")).toHaveCount(1);
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  );
  expect(overflow).toBe(false);
});
