import { expect, test } from "@playwright/test";

test("@desktop realtime monitoring is auditable and does not mutate daily decisions", async ({
  context,
  page,
}) => {
  await page.goto("/today");

  await page.getByRole("button", { name: "数据源" }).click();
  await expect(page.getByRole("dialog", { name: "数据源状态" })).toBeVisible();
  await expect(
    page.getByRole("dialog", { name: "数据源状态" }).getByText("Alpaca", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "关闭" }).click();

  const monitor = page.getByRole("heading", { name: "实时监控" }).locator("..",).locator("..");
  await expect(monitor.getByText("盘中连接正常")).toBeVisible();
  const costRow = page.locator(".monitor-row").filter({ hasText: "COST" });
  await expect(costRow).toBeVisible();
  const dailyDecision = await costRow.locator(".rank-number, .monitor-daily-score strong").allTextContents();
  const livePrice = costRow.locator(".live-quote-price strong");
  const firstPrice = await livePrice.textContent();
  await expect.poll(() => livePrice.textContent()).not.toBe(firstPrice);
  await expect(costRow.locator(".rank-number, .monitor-daily-score strong")).toHaveText(dailyDecision);

  const retainedPrice = await livePrice.textContent();
  await context.setOffline(true);
  await expect(monitor.getByText("正在重连")).toBeVisible();
  await expect(livePrice).toHaveText(retainedPrice ?? "");
  await context.setOffline(false);
  await expect(monitor.getByText("盘中连接正常")).toBeVisible();

  await page.goto("/stocks/AAPL");
  await expect(page.getByText("日线调整后收盘价")).toBeVisible();
  await expect(page.getByText("Alpaca IEX")).toBeVisible();

  await page.goto("/portfolio");
  await page.getByLabel("第 1 行股票代码").fill("AAPL");
  await page.getByLabel("第 1 行持有数量").fill("10");
  await page.getByLabel("第 1 行平均成本").fill("180");
  await page.getByRole("button", { name: "保存并分析" }).click();
  const livePortfolio = page.locator(".live-portfolio-section");
  await expect(livePortfolio.getByText("盘中观察价")).toBeVisible();
  const currentValue = livePortfolio.getByText("当前市值").locator("..").locator("strong");
  const firstValue = await currentValue.textContent();
  const actions = page.locator(".portfolio-actions");
  const actionText = await actions.textContent();
  await expect.poll(() => currentValue.textContent()).not.toBe(firstValue);
  await expect(actions).toHaveText(actionText ?? "");
});

test("@iphone realtime workspace has no horizontal page overflow", async ({ page }) => {
  await page.goto("/today");
  await expect(page.getByRole("heading", { name: "实时监控" })).toBeVisible();
  await expect.poll(
    () => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth),
  ).toBe(true);
});
