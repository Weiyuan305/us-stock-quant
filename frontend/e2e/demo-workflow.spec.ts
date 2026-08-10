import { expect, test } from "@playwright/test";

test("@desktop demo supports decisions screening stock portfolio and research", async ({ page }) => {
  await page.goto("/today");
  await expect(page.getByRole("heading", { name: "市场环境" })).toBeVisible();
  await expect(page.getByText("数据已就绪")).toBeVisible();

  await page.getByRole("link", { name: "筛选股票" }).first().click();
  await expect(page.getByRole("heading", { name: /把 60 只股票/ })).toBeVisible();
  const stockLink = page.locator(".screening-table tbody a").first();
  const ticker = (await stockLink.locator("strong").textContent())?.trim() ?? "AAPL";
  await stockLink.click();
  await expect(page.getByRole("heading", { name: new RegExp(ticker) })).toBeVisible();
  await expect(page.getByRole("img", { name: /K 线图/ })).toBeVisible();
  await page.getByRole("button", { name: "周线" }).click();

  await page.getByRole("link", { name: "我的持仓" }).first().click();
  await page.getByLabel("第 1 行股票代码").fill("AAPL");
  await page.getByLabel("第 1 行持有数量").fill("10");
  await page.getByLabel("第 1 行平均成本").fill("180");
  await page.getByRole("button", { name: "保存并分析" }).click();
  await expect(page.getByRole("heading", { name: "风险总览" })).toBeVisible();
  await expect(page.getByRole("region", { name: "持仓相关性矩阵" })).toBeVisible();

  await page.getByRole("link", { name: "策略研究" }).first().click();
  await expect(page.getByRole("heading", { name: "信号日志" })).toBeVisible();
  for (const button of ["生成今日信号", "运行价格基线", "研究动量因子", "锁定实验清单"]) {
    const action = page.getByRole("button", { name: button });
    await action.click();
    await expect(action).toBeEnabled({ timeout: 90_000 });
  }
  await expect(page.getByText("完整性校验")).toBeVisible();
  await expect(page.getByRole("img", { name: "策略与基准净值曲线" })).toBeVisible();
  await expect(page.getByText("退市历史缺失")).toBeVisible();
});

test("@iphone layout keeps primary navigation usable without horizontal page overflow", async ({ page }) => {
  await page.goto("/today");
  const mobileNavigation = page.getByRole("navigation", { name: "移动主导航" });
  await expect(mobileNavigation).toBeVisible();
  await mobileNavigation.getByRole("link", { name: "筛选" }).click();
  await expect(page.getByRole("heading", { name: /把 60 只股票/ })).toBeVisible();
  const overflows = await page.evaluate(() => document.documentElement.scrollWidth > document.documentElement.clientWidth);
  expect(overflows).toBe(false);

  await mobileNavigation.getByRole("link", { name: "持仓" }).click();
  await expect(page.getByRole("tab", { name: "手动填写" })).toBeVisible();
  await expect(page.getByLabel("第 1 行股票代码")).toBeVisible();
  const portfolioOverflows = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  );
  expect(portfolioOverflows).toBe(false);
});

test("@desktop News and Event Center refresh leaves screening factors and ranking unchanged", async ({ page }) => {
  await page.goto("/screening");
  await expect(page.getByRole("heading", { name: /把 60 只股票/ })).toBeVisible();
  const screeningRows = page.locator(".screening-table tbody tr");
  await expect(screeningRows).toHaveCount(60);
  const stableScreening = () => screeningRows.evaluateAll((rows) => rows.map((row) =>
    Array.from(row.querySelectorAll("td"))
      .filter((_, index) => index !== 8)
      .map((cell) => cell.textContent?.trim() ?? ""),
  ));
  const before = await stableScreening();

  await page.getByRole("link", { name: "新闻事件" }).first().click();
  await expect(page.getByRole("heading", { name: "新闻与事件" })).toBeVisible();
  await page.getByRole("button", { name: "全部事件" }).click();
  await expect(page.getByTestId("news-event-card")).toHaveCount(6);

  const refresh = page.getByRole("button", { name: "手动刷新" });
  await refresh.click();
  await expect(refresh).toBeEnabled({ timeout: 90_000 });
  await expect(page.getByTestId("news-event-card")).toHaveCount(6);

  await page.getByRole("link", { name: "筛选股票" }).first().click();
  await expect(page.getByRole("heading", { name: /把 60 只股票/ })).toBeVisible();
  await expect(screeningRows).toHaveCount(60);
  expect(await stableScreening()).toEqual(before);
});
