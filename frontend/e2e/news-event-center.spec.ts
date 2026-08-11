import { expect, test, type Page } from "@playwright/test";

const filterLabels = ["需要关注", "持仓", "候选股", "官方公告", "财报", "全部事件"];

async function selectDemoMode(page: Page): Promise<void> {
  const mode = page.getByRole("combobox", { name: "数据模式" });
  await expect(mode).toBeVisible();
  await mode.selectOption("demo");
  await expect(mode).toHaveValue("demo");
}

test("@desktop News and Event Center supports offline filters detail and AI handoff", async ({ page }) => {
  await page.goto("/news");
  await selectDemoMode(page);
  await expect(page.getByRole("heading", { name: "新闻与事件" })).toBeVisible();

  const filters = page.getByRole("group", { name: "新闻筛选" });
  await expect(filters.getByRole("button")).toHaveCount(6);
  await expect(filters.getByRole("button").allTextContents()).resolves.toEqual(filterLabels);

  await filters.getByRole("button", { name: "全部事件" }).click();
  const cards = page.getByTestId("news-event-card");
  await expect(cards).toHaveCount(6);

  await filters.getByRole("button", { name: "官方公告" }).click();
  await expect(page.getByText("没有符合当前筛选的新闻事件")).toBeVisible();
  await expect(cards).toHaveCount(0);

  await filters.getByRole("button", { name: "全部事件" }).click();
  await expect(cards).toHaveCount(6);
  const aaplCard = cards.filter({ hasText: "AAPL" });
  await expect(aaplCard).toHaveCount(1);
  await aaplCard.getByRole("button", { name: /查看事件详情/ }).click();

  const dialog = page.getByRole("dialog", { name: /AAPL/ });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByRole("heading", { name: "原始来源" })).toBeVisible();
  const originalSource = dialog.locator(".news-original-sources a").first();
  await expect(originalSource).toHaveAttribute("href", /^https:\/\//);
  const handoff = dialog.getByRole("link", { name: "用 AI 深度分析（AAPL）" });
  await expect(handoff).toHaveAttribute("href", "/ai-research?symbol=AAPL");

  await handoff.click();
  await expect(page).toHaveURL(/\/ai-research\?symbol=AAPL$/);
  await expect(page.getByLabel("股票代码")).toHaveValue("AAPL");
  await expect(page.getByRole("heading", { name: "等待第一次分析" })).toBeVisible();
});

test("@iphone News and Event Center keeps exact More navigation and responsive order", async ({ page }) => {
  await page.goto("/today");
  await selectDemoMode(page);
  const mobileNavigation = page.getByRole("navigation", { name: "移动主导航" });
  const mobileLinks = mobileNavigation.getByRole("link");
  await expect(mobileLinks).toHaveCount(5);
  await expect(mobileLinks.allTextContents()).resolves.toEqual(["决策", "筛选", "持仓", "研究", "更多"]);

  await mobileNavigation.getByRole("link", { name: "更多" }).click();
  await expect(page.getByRole("heading", { name: "更多" })).toBeVisible();
  await page.getByRole("link", { name: "新闻事件" }).first().click();
  await expect(page.getByRole("heading", { name: "新闻与事件" })).toBeVisible();
  await page.getByRole("button", { name: "全部事件" }).click();
  await expect(page.getByTestId("news-event-card")).toHaveCount(6);

  await expect(mobileNavigation.getByRole("link", { name: "更多" })).toHaveAttribute("aria-current", "page");
  const sourceHealth = page.locator("details.news-source-health");
  await expect(sourceHealth).toHaveCount(1);
  await expect(sourceHealth).not.toHaveAttribute("open", "");

  const operationBox = await page.locator(".news-operational-strip").boundingBox();
  const filtersBox = await page.locator(".news-filters").boundingBox();
  const timelineBox = await page.locator(".news-timeline").boundingBox();
  const railBox = await page.locator(".news-decision-rail").boundingBox();
  expect(operationBox).not.toBeNull();
  expect(filtersBox).not.toBeNull();
  expect(timelineBox).not.toBeNull();
  expect(railBox).not.toBeNull();
  expect(operationBox!.y).toBeLessThan(filtersBox!.y);
  expect(filtersBox!.y).toBeLessThan(timelineBox!.y);
  expect(timelineBox!.y).toBeLessThan(railBox!.y);

  const hasHorizontalOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  );
  expect(hasHorizontalOverflow).toBe(false);
});
