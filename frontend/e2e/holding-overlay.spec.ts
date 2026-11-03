import { expect, test, type Page } from "@playwright/test";

async function fillIntcPortfolio(page: Page): Promise<void> {
  await page.goto("/portfolio");
  await page.getByLabel("第 1 行股票代码").fill("INTC");
  await page.getByLabel("第 1 行持有数量").fill("10");
  await page.getByLabel("第 1 行平均成本").fill("22");
  await page.getByLabel("可用美元现金（USD）").fill("1000");
  await page.getByRole("button", { name: "保存并分析" }).click();
}

async function activateAccountAndExecutionProfile(page: Page): Promise<void> {
  const activation = page.getByRole("heading", { name: "启用账户流水" });
  const ledger = page.getByRole("heading", { name: "账户流水与成本基础" });
  await expect(activation.or(ledger)).toBeVisible();
  if (await activation.isVisible()) {
    await page.getByRole("checkbox", { name: /作为期初余额/ }).check();
    await page.getByRole("button", { name: "确认启用账户流水" }).click();
  }
  await expect(ledger).toBeVisible();
  const activeProfile = page.getByText(/执行配置 v\d+ 已启用/);
  if (!await activeProfile.isVisible()) {
    await page.getByRole("button", { name: "保存执行配置" }).click();
  }
  await expect(activeProfile).toBeVisible();
}

function stableScreening(page: Page) {
  return page.locator(".screening-table tbody tr").evaluateAll((rows) => rows.map((row) =>
    Array.from(row.querySelectorAll("td"))
      .filter((_, index) => index !== 8)
      .map((cell) => cell.textContent?.trim() ?? ""),
  ));
}

test("@desktop INTC holding reaches news and fail-closed Today without formal backtest evidence", async ({ page }) => {
  const consoleErrors: string[] = [];
  const failedResponses: Array<{ path: string; status: number }> = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  page.on("response", (response) => {
    if (response.status() >= 400) {
      failedResponses.push({ path: new URL(response.url()).pathname, status: response.status() });
    }
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto("/screening");
  const rows = page.locator(".screening-table tbody tr");
  await expect(rows).toHaveCount(60);
  const before = await stableScreening(page);

  await fillIntcPortfolio(page);
  const retry = page.getByRole("button", { name: "重试 INTC" });
  await expect(page.getByText("INTC 数据待修复")).toBeVisible({ timeout: 90_000 });
  await expect(page.getByText("历史行情暂不可用")).toBeVisible();
  await retry.click();
  await expect(page.getByText("INTC 数据可用")).toBeVisible({ timeout: 90_000 });
  await expect(page.getByText("Yahoo · SEC EDGAR")).toBeVisible();
  await expect(page.getByText("持仓专项分析").first()).toBeVisible();
  await activateAccountAndExecutionProfile(page);

  await page.getByRole("link", { name: "新闻事件" }).first().click();
  await expect(page.getByRole("heading", { name: "新闻与事件" })).toBeVisible();
  await page.getByRole("button", { name: "持仓" }).click();
  await expect(page.getByText(/已跟踪持仓 1 只/)).toBeVisible();
  const intcNews = page.getByTestId("news-event-card").filter({ hasText: "INTC" });
  await expect(intcNews).toHaveCount(1);
  await expect(intcNews).toContainText("Intel announces product roadmap update");

  await page.getByRole("link", { name: "今日决策" }).first().click();
  const decision = page.getByRole("link", { name: "查看 INTC 完整决策" });
  await expect(decision).toBeVisible();
  await expect(decision).toContainText("降低仓位");
  await expect(decision).toContainText(/研究目标持仓 [\d,.]+ 股 · 暂不可执行/);
  await expect(decision).not.toContainText("专项复核");

  await decision.click();
  await expect(page.getByRole("heading", { level: 1, name: /Intel Corporation/ })).toBeVisible();
  await expect(page.getByText("唯一研究结论 · 降低仓位")).toBeVisible();
  await expect(page.getByRole("heading", { level: 2, name: /研究目标持仓 [\d,.]+ 股 · 当前不可执行/ })).toBeVisible();
  await expect(page.getByText("当前仅绑定参考基线，尚未产生通过固定 Judge 的正式策略")).toBeVisible();
  await expect(page.getByText("持仓扩展通过")).toBeVisible();
  await expect(page.getByRole("heading", { name: "K 线与成交量" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "持仓扩展因子画像" })).toBeVisible();
  await expect(page.getByText(/持仓扩展相对排名 #\d+/).first()).toBeVisible();
  const viewedDecisionId = new URL(page.url()).searchParams.get("decision");
  expect(viewedDecisionId).not.toBeNull();
  const authorityResponse = await page.request.get(
    `/api/v1/today/decisions/${encodeURIComponent(viewedDecisionId ?? "")}/companies/INTC`,
  );
  expect(authorityResponse.ok()).toBe(true);
  const authority = await authorityResponse.json() as {
    decision_readiness: { state: string; reason_codes: string[] };
    official_decision: {
      positive_drivers: string[];
      risk_driver: string | null;
    } | null;
  };
  expect(authority.decision_readiness.state).toBe("research_only");
  expect(authority.decision_readiness.reason_codes).toContain("reference_strategy_only");
  expect(authority.official_decision).not.toBeNull();
  const factorEvidence = authority.official_decision;
  expect(factorEvidence?.positive_drivers).toHaveLength(2);
  expect(factorEvidence?.risk_driver).toMatch(/^质量 \d+$/);
  await expect(page.getByRole("heading", {
    level: 3,
    name: factorEvidence?.positive_drivers.join(" · ") ?? "",
  })).toBeVisible();
  await expect(page.getByRole("heading", {
    level: 3,
    name: factorEvidence?.risk_driver ?? "",
  })).toBeVisible();
  await expect(page.getByText("当前最需要继续观察的维度")).toBeVisible();
  await expect(page.getByText("持仓专项复核")).toHaveCount(0);

  await page.getByRole("link", { name: "筛选股票" }).first().click();
  await expect(rows).toHaveCount(60);
  expect(await stableScreening(page)).toEqual(before);
  const normalizedFailures = failedResponses.map(({ path, status }) => ({
    path: path.replace(/\/api\/v1\/accounts\/[^/]+\/execution-profile$/, "/api/v1/accounts/:id/execution-profile"),
    status,
  })).sort((left, right) => left.path.localeCompare(right.path));
  expect(normalizedFailures).toEqual([
    { path: "/api/v1/accounts/:id/execution-profile", status: 404 },
    { path: "/api/v1/stocks/INTC", status: 404 },
    { path: "/api/v1/stocks/INTC/factors", status: 404 },
  ]);
  expect(consoleErrors).toEqual(Array(3).fill(
    "Failed to load resource: the server responded with a status of 404 (Not Found)",
  ));
});

test("@iphone holding overlay stays usable without horizontal overflow", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await fillIntcPortfolio(page);
  const retry = page.getByRole("button", { name: "重试 INTC" });
  const ready = page.getByText("INTC 数据可用");
  await expect(retry.or(ready)).toBeVisible({ timeout: 90_000 });
  if (await retry.isVisible()) await retry.click();
  await expect(ready).toBeVisible({ timeout: 90_000 });
  await expect(page.getByText("持仓专项分析").first()).toBeVisible();
  await activateAccountAndExecutionProfile(page);
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  )).toBe(false);

  const mobileNavigation = page.getByRole("navigation", { name: "移动主导航" });
  await mobileNavigation.getByRole("link", { name: "更多" }).click();
  await page.getByRole("link", { name: "新闻事件" }).first().click();
  await page.getByRole("button", { name: "持仓" }).click();
  await expect(page.getByTestId("news-event-card").filter({ hasText: "INTC" })).toHaveCount(1);
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  )).toBe(false);

  await mobileNavigation.getByRole("link", { name: "决策" }).click();
  const decision = page.getByRole("link", { name: "查看 INTC 完整决策" });
  await expect(decision).toContainText("降低仓位");
  await expect(decision).toContainText(/研究目标持仓 [\d,.]+ 股 · 暂不可执行/);
  await expect(decision).not.toContainText("专项复核");
  await decision.click();
  await expect(page.getByRole("heading", { level: 1, name: /Intel Corporation/ })).toBeVisible();
  await expect(page.getByText("当前仅绑定参考基线，尚未产生通过固定 Judge 的正式策略")).toBeVisible();
  await expect(page.getByText("持仓扩展通过")).toBeVisible();
  await expect(page.getByRole("heading", { name: "K 线与成交量" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "持仓扩展因子画像" })).toBeVisible();
  await expect(page.getByText("持仓专项复核")).toHaveCount(0);
  expect(await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  )).toBe(false);
});
