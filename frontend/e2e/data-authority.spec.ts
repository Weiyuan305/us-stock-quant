import { expect, test, type Page } from "@playwright/test";

const checksum = "a".repeat(64);
const sources = [
  ["alpaca_sip", "us_equity_daily_bars", "Alpaca SIP"],
  ["massive_bars", "us_equity_daily_bars", "Massive Bars"],
  ["alpaca_corporate_actions", "us_equity_corporate_actions", "Alpaca Corporate Actions"],
  ["massive_corporate_actions", "us_equity_corporate_actions", "Massive Corporate Actions"],
  ["nasdaq_trader", "us_equity_listings", "Nasdaq Trader"],
  ["sec_edgar", "company_facts", "SEC EDGAR"],
  ["wikimedia_sp500", "historical_membership", "Wikimedia S&P 500"],
  ["us_treasury", "daily_rates", "U.S. Treasury"],
] as const;

async function mockAuthorityStatus(
  page: Page,
  state: "ready" | "rate_limited",
): Promise<void> {
  await page.route("**/api/v1/providers/data-authority/status", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        state,
        active_snapshot_id: state === "ready" ? "live-authority-e2e" : null,
        as_of: state === "ready" ? "2026-08-27T21:00:00Z" : null,
        latest_session: state === "ready" ? "2026-08-27" : null,
        snapshot_age_seconds: state === "ready" ? 3600 : null,
        progress: {
          completed: state === "ready" ? 8 : 4,
          total: 8,
          next_retry_at: state === "rate_limited" ? "2026-08-28T12:05:00Z" : null,
        },
        blockers: state === "rate_limited" ? [{
          code: "rate_limited",
          provider: "massive_bars",
          dataset: "us_equity_daily_bars",
          ticker: "INTC",
        }] : [],
        sources: sources.map(([provider, dataset]) => ({
          provider,
          dataset,
          role: provider === "alpaca_sip" ? "primary" : "formal",
          state: state === "ready" ? "ready" : provider === "massive_bars" ? "awaiting" : "ready",
          latest_available_at: state === "ready" ? "2026-08-27T21:00:00Z" : null,
        })),
      }),
    });
  });
}

test("@desktop authority onboarding shows exactly eight sources and never preconfirms", async ({ page }) => {
  await mockAuthorityStatus(page, "ready");
  await page.route("**/api/v1/providers/data-authority/requirements", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: sources.map(([provider, dataset]) => ({
          requirement_id: `${provider}/${dataset}`,
          provider,
          dataset,
          terms_url: `https://example.com/terms/${provider}`,
          permissions: ["live_decision", "historical_backtest", "raw_storage", "derived_storage"],
          document_checksum: checksum,
          captured_at: "2026-08-27T20:00:00Z",
        })),
      }),
    });
  });
  let confirmation: Record<string, unknown> | null = null;
  await page.route("**/api/v1/providers/data-authority/confirmations", async (route) => {
    confirmation = route.request().postDataJSON() as Record<string, unknown>;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        provider: "alpaca_sip",
        dataset: "us_equity_daily_bars",
        license_attestation_id: checksum,
        permissions: ["live_decision", "historical_backtest", "raw_storage", "derived_storage"],
        expires_at: "2027-08-28T23:59:59Z",
        checksum,
      }),
    });
  });

  await page.goto("/more");
  await expect(page.getByRole("heading", { name: "正式数据授权" })).toBeVisible();
  const cards = page.locator(".data-authority-requirement");
  await expect(cards).toHaveCount(8);
  for (const [, , name] of sources) {
    await expect(page.getByText(name, { exact: true })).toBeVisible();
    await expect(page.getByRole("link", { name: `查看 ${name} 官方条款` })).toHaveAttribute(
      "href",
      /https:\/\/example\.com\/terms\//,
    );
  }
  const alpaca = cards.filter({ hasText: "Alpaca SIP" }).first();
  const checkbox = alpaca.getByRole("checkbox", { name: /我已阅读并确认 Alpaca SIP 条款/ });
  const submit = alpaca.getByRole("button", { name: "确认此来源授权" });
  await expect(checkbox).not.toBeChecked();
  await expect(submit).toBeDisabled();
  await checkbox.check();
  await submit.click();
  await expect(page.getByText("Alpaca SIP 已记录本机私有研究授权。")).toBeVisible();
  expect(confirmation).toMatchObject({
    requirement_id: "alpaca_sip/us_equity_daily_bars",
    document_checksum: checksum,
    confirmed: true,
  });
});

test("@desktop rate limits show resumable progress without generic unavailable copy", async ({ page }) => {
  await mockAuthorityStatus(page, "rate_limited");
  await page.goto("/today");

  await expect(page.getByText("数据源限流，已安排继续同步")).toBeVisible();
  await expect(page.getByText("4 / 8")).toBeVisible();
  await expect(page.getByText(/自动继续/).first()).toBeVisible();
  await expect(page.getByLabel("正式数据权威状态")).not.toContainText("不可用");
  await expect(page.getByLabel("正式数据权威状态")).not.toContainText("Demo");
});
