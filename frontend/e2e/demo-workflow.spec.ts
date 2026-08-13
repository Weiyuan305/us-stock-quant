import { expect, test, type Page } from "@playwright/test";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function refreshNewsAndWaitForSuccess(page: Page): Promise<string> {
  const refresh = page.getByRole("button", { name: "手动刷新" });
  const acceptedResponsePromise = page.waitForResponse((response) =>
    response.request().method() === "POST"
      && new URL(response.url()).pathname === "/api/v1/news/refresh",
  );
  await refresh.click();
  const acceptedResponse = await acceptedResponsePromise;
  if (acceptedResponse.status() !== 202) {
    throw new Error(`Expected news refresh HTTP 202, received ${acceptedResponse.status()}.`);
  }
  const accepted: unknown = await acceptedResponse.json();
  if (!isRecord(accepted) || typeof accepted.run_id !== "string" || !accepted.run_id.trim()) {
    throw new Error("News refresh response did not contain a valid run_id.");
  }
  if (accepted.state !== "queued") {
    throw new Error("News refresh response was not queued.");
  }
  const runId = accepted.run_id;
  const terminalResponse = await page.waitForResponse(async (response) => {
    if (
      response.request().method() !== "GET"
      || new URL(response.url()).pathname !== `/api/v1/runs/${encodeURIComponent(runId)}`
    ) return false;
    if (response.status() !== 200) return true;
    const payload: unknown = await response.json().catch(() => null);
    return isRecord(payload) && (payload.state === "succeeded" || payload.state === "failed");
  }, { timeout: 90_000 });
  if (terminalResponse.status() !== 200) {
    throw new Error(`News refresh run ${runId} returned HTTP ${terminalResponse.status()}.`);
  }
  const terminal: unknown = await terminalResponse.json();
  if (
    !isRecord(terminal)
    || terminal.id !== runId
    || typeof terminal.kind !== "string"
    || typeof terminal.progress !== "number"
    || !Number.isFinite(terminal.progress)
    || !(terminal.result_id === null || typeof terminal.result_id === "string")
    || !(terminal.error === null || isRecord(terminal.error))
  ) {
    throw new Error(`News refresh run ${runId} returned an invalid terminal contract.`);
  }
  if (terminal.state !== "succeeded") {
    throw new Error(`News refresh run ${runId} finished as ${String(terminal.state)}.`);
  }
  await expect(refresh).toBeEnabled({ timeout: 90_000 });
  await expect(page.locator(".news-page").getByRole("alert")).toHaveCount(0);
  return runId;
}

async function mockSuccessfulNewsRefresh(page: Page): Promise<void> {
  await page.route("**/api/v1/news/refresh", async (route) => {
    await route.fulfill({
      status: 202,
      contentType: "application/json",
      body: JSON.stringify({ run_id: "e2e-news-refresh", state: "queued" }),
    });
  });
  await page.route("**/api/v1/runs/e2e-news-refresh", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        id: "e2e-news-refresh",
        kind: "news_refresh",
        state: "succeeded",
        progress: 1,
        result_id: "e2e-news-result",
        error: null,
      }),
    });
  });
}

test("@desktop live fixture supports decisions screening stock portfolio and research", async ({ page }) => {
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
  for (const button of ["检查月末价格信号", "运行价格策略 V2", "研究动量因子", "锁定实验清单"]) {
    const action = page.getByRole("button", { name: button });
    await action.click();
    await expect(action).toBeEnabled({ timeout: 90_000 });
  }
  await expect(page.getByText("完整性校验")).toBeVisible();
  await expect(page.getByRole("img", { name: "策略与基准净值曲线" })).toBeVisible();
  await expect(page.getByText("退市历史缺失")).toBeVisible();
});

test("@desktop strategy evidence keeps the live price strategy research-only", async ({ page }) => {
  await page.goto("/research");
  const evidence = page.getByRole("status", { name: "策略可信度" });
  await expect(evidence).toContainText("价格策略 V2");

  const run = page.getByRole("button", { name: "运行价格策略 V2" });
  if (await run.isEnabled()) {
    await run.click();
    await expect(run).toBeEnabled({ timeout: 90_000 });
  }
  const generateSignals = page.getByRole("button", { name: "检查月末价格信号" });
  await generateSignals.click();
  await expect(generateSignals).toBeEnabled({ timeout: 90_000 });

  await expect(evidence).toContainText("仅研究");
  await expect(evidence).toContainText("证据状态不代表未来收益，也不是实盘资格");
  await expect(page.getByText("研究记录，不是交易指令")).toBeVisible();
  await expect(page.getByRole("heading", { name: "还没有价格策略信号批次" })).toBeVisible();
  await expect(page.getByText("每月最后一个完成交易日刷新后", { exact: false })).toBeVisible();
  await expect(page.getByText("研究候选").first()).toHaveCount(0);
  await expect(page.getByText("demo-snapshot", { exact: false })).toHaveCount(0);
  await expect(page.getByText("可实盘", { exact: false })).toHaveCount(0);
  await expect(page.getByText("自动下单", { exact: false })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /买入/ })).toHaveCount(0);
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

  await mockSuccessfulNewsRefresh(page);
  await refreshNewsAndWaitForSuccess(page);
  await expect(page.getByTestId("news-event-card")).toHaveCount(6);

  await page.getByRole("link", { name: "筛选股票" }).first().click();
  await expect(page.getByRole("heading", { name: /把 60 只股票/ })).toBeVisible();
  await expect(screeningRows).toHaveCount(60);
  expect(await stableScreening()).toEqual(before);
});

test("@desktop News and Event Center refresh guard rejects a non-202 response", async ({ page }) => {
  await page.goto("/news");
  await page.route("**/api/v1/news/refresh", async (route) => {
    await route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({
        error: {
          code: "acceptance_fault",
          message: "Injected acceptance fault.",
          details: {},
          retryable: false,
        },
      }),
    });
  });

  await expect(refreshNewsAndWaitForSuccess(page)).rejects.toThrow(/202/);
  await expect(page.locator(".news-page").getByRole("alert")).toHaveText("Injected acceptance fault.");
});
