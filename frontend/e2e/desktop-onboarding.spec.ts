import { expect, test, type Page } from "@playwright/test";

const requiredProviders = [
  ["alpaca", "Alpaca", [["api_key_id", "API Key ID"], ["secret_key", "Secret Key"]]],
  ["twelve_data", "Twelve Data", [["api_key", "API Key"]]],
  ["sec", "SEC EDGAR", [["user_agent", "Contact User-Agent"]]],
  ["nasdaq_trader", "Nasdaq Trader", []],
  ["us_treasury", "U.S. Treasury", []],
  ["wikimedia_sp500", "Wikimedia S&P 500", []],
] as const;

async function installDesktopOnboardingFixture(page: Page) {
  await page.addInitScript(() => {
    const allIds = [
      "alpaca", "twelve_data", "finnhub", "massive", "sec", "marketaux",
      "alpha_vantage", "openai_compatible", "nasdaq_trader", "us_treasury",
      "wikimedia_sp500", "gdelt", "yahoo", "federal_reserve", "openfda", "ffiec_pws",
    ];
    const displayNames: Record<string, string> = {
      alpaca: "Alpaca", twelve_data: "Twelve Data", sec: "SEC EDGAR",
      nasdaq_trader: "Nasdaq Trader", us_treasury: "U.S. Treasury",
      wikimedia_sp500: "Wikimedia S&P 500",
    };
    const fields: Record<string, Array<{ field: string; label: string; secret: boolean; required: boolean }>> = {
      alpaca: [
        { field: "api_key_id", label: "API Key ID", secret: true, required: true },
        { field: "secret_key", label: "Secret Key", secret: true, required: true },
      ],
      twelve_data: [{ field: "api_key", label: "API Key", secret: true, required: true }],
      sec: [{ field: "user_agent", label: "Contact User-Agent", secret: true, required: true }],
    };
    const required = new Set([
      "alpaca", "twelve_data", "sec", "nasdaq_trader", "us_treasury", "wikimedia_sp500",
    ]);
    const configurations = new Map(allIds.map((providerId) => {
      const providerFields = fields[providerId] ?? [];
      return [providerId, {
        provider_id: providerId,
        display_name: displayNames[providerId] ?? providerId.replaceAll("_", " "),
        registration_url: `https://providers.example/${providerId}`,
        help_url: `https://providers.example/${providerId}/help`,
        capabilities: ["bars"],
        credential_fields: providerFields,
        required: required.has(providerId),
        enabled: providerFields.length === 0,
        non_secret: {},
        secret_present: Object.fromEntries(providerFields.map((field) => [field.field, false])),
        secret_suffix: Object.fromEntries(providerFields.map((field) => [field.field, null])),
        updated_at: null,
      }];
    }));
    let profileReady = false;
    const verified = new Set<string>();
    let termsReady = false;
    let captured = false;
    let confirmations = 0;
    let bootstrapChecks = 0;
    const calls: string[] = [];
    const requirements = Array.from({ length: 8 }, (_, index) => ({
      requirement_id: `requirement-${index + 1}`,
      provider: `official-${index + 1}`,
      dataset: `dataset-${index + 1}`,
      terms_url: `https://terms.example/provider-${index + 1}`,
      permissions: ["live_decision", "historical_backtest"],
      document_checksum: captured ? "a".repeat(64) : null,
      captured_at: captured ? "2026-08-31T10:00:00Z" : null,
    }));
    const json = (body: unknown, status = 200) => ({
      status,
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    const onboarding = () => {
      if (!profileReady) return {
        current_step: "profile", profile_ready: false, providers_ready: false,
        terms_ready: false, bootstrap_ready: false,
        blockers: [{ code: "profile_missing", provider_id: null, requirement_id: null, recovery_action: "complete_profile" }],
      };
      if (verified.size < required.size) return {
        current_step: "providers", profile_ready: true, providers_ready: false,
        terms_ready: false, bootstrap_ready: false,
        blockers: [{ code: "provider_unhealthy", provider_id: "alpaca", requirement_id: null, recovery_action: "test_provider" }],
      };
      if (!termsReady) return {
        current_step: "terms", profile_ready: true, providers_ready: true,
        terms_ready: false, bootstrap_ready: false,
        blockers: [{ code: "terms_missing", provider_id: null, requirement_id: "requirement-1", recovery_action: "confirm_terms" }],
      };
      bootstrapChecks += 1;
      const complete = bootstrapChecks > 1;
      return {
        current_step: complete ? "complete" : "bootstrap",
        profile_ready: true, providers_ready: true, terms_ready: true,
        bootstrap_ready: complete,
        blockers: complete ? [] : [{ code: "bootstrap_in_progress", provider_id: null, requirement_id: null, recovery_action: "retry_task" }],
      };
    };
    const api = (method: string, path: string, body: string | null) => {
      if (path === "/api/v1/desktop/onboarding" && method === "GET") return json(onboarding());
      if (path === "/api/v1/accounts" && method === "POST") {
        profileReady = true;
        return json({ id: "account-1", name: "我的研究账户", currency: "USD", portfolio_id: null, activated_at: "2026-08-31T10:00:00Z", created_at: "2026-08-31T10:00:00Z" });
      }
      if (path === "/api/v1/provider-configurations" && method === "GET") {
        return json({ items: [...configurations.values()] });
      }
      const configurationMatch = path.match(/^\/api\/v1\/provider-configurations\/([^/]+)$/);
      if (configurationMatch && method === "PUT") {
        const providerId = decodeURIComponent(configurationMatch[1]);
        const current = configurations.get(providerId) as Record<string, unknown>;
        const update = JSON.parse(body ?? "{}") as Record<string, unknown>;
        const suffix = update.secret_suffix as Record<string, string | null>;
        const next = {
          ...current,
          ...update,
          secret_present: Object.fromEntries(Object.entries(suffix).map(([key, value]) => [key, value !== null])),
          updated_at: "2026-08-31T10:00:00Z",
        };
        configurations.set(providerId, next as never);
        return json(next);
      }
      const testMatch = path.match(/^\/api\/v1\/provider-configurations\/([^/]+)\/test$/);
      if (testMatch && method === "POST") {
        const providerId = decodeURIComponent(testMatch[1]);
        verified.add(providerId);
        return json({ provider_id: providerId, state: "healthy", capabilities: { bars: "available" }, quota: null, checked_at: "2026-08-31T10:00:00Z", error: null });
      }
      if (path === "/api/v1/providers/data-authority/requirements" && method === "GET") {
        return json({ items: requirements.map((item) => ({ ...item, document_checksum: captured ? "a".repeat(64) : null, captured_at: captured ? "2026-08-31T10:00:00Z" : null })) });
      }
      if (path === "/api/v1/providers/data-authority/requirements/refresh" && method === "POST") {
        captured = true;
        return json({ items: requirements.map((item) => ({ ...item, document_checksum: "a".repeat(64), captured_at: "2026-08-31T10:00:00Z" })) });
      }
      if (path === "/api/v1/providers/data-authority/confirmations" && method === "POST") {
        confirmations += 1;
        termsReady = confirmations === 8;
        return json({ provider: "official", dataset: "dataset", license_attestation_id: "b".repeat(64), permissions: ["live_decision", "historical_backtest"], expires_at: "2027-08-31T10:00:00Z", checksum: "c".repeat(64) });
      }
      if (path === "/api/v1/desktop/tasks" && method === "GET") {
        const complete = bootstrapChecks > 1;
        return json({ total: 63, completed: complete ? 63 : 18, failed: 0, rate_limited: complete ? 0 : 45, current_symbol: complete ? null : "INTC", next_retry_at: complete ? null : "2026-09-01T00:00:00Z", active_operation: complete ? null : { id: "bootstrap-1", state: "running" }, paused: false, blockers: complete ? [] : [{ code: "bootstrap_in_progress", provider_id: null, requirement_id: null, recovery_action: "retry_task" }] });
      }
      return json({ error: { code: "fixture_not_available", message: "fixture not available", details: {}, retryable: false } }, 503);
    };
    Object.assign(window, {
      __northstarDesktopCalls: calls,
      __TAURI_INTERNALS__: {
        invoke: async (command: string, args: Record<string, unknown> = {}) => {
          calls.push(command);
          if (command === "runtime_connection") return { base_url: "http://127.0.0.1:49152", websocket_base_url: "ws://127.0.0.1:49152", token_generation: 1 };
          if (command === "save_provider_secret") return { present: true, suffix: "1234", core_restarted: true };
          if (command === "set_autostart") return { enabled: true };
          if (command === "api_request") return api(String(args.method), String(args.path), args.body === null ? null : String(args.body));
          throw new Error("fixture_command_unavailable");
        },
      },
    });
  });
}

test("@desktop packaged onboarding uses user credentials, exact counts, and reaches Today", async ({ page }) => {
  await installDesktopOnboardingFixture(page);
  await page.goto("/today");

  await page.getByLabel("账户名称").fill("我的研究账户");
  await page.getByRole("button", { name: "保存并继续" }).click();

  for (const [providerId, displayName, fields] of requiredProviders) {
    const card = page.locator("article").filter({ has: page.getByRole("heading", { name: displayName }) });
    for (const [, label] of fields) {
      await card.getByLabel(label).fill(`${providerId}-private-1234`);
    }
    const testButtonName = fields.length ? "保存并测试" : "测试连接";
    await card.getByRole("button", { name: testButtonName }).click();
    if (providerId !== "wikimedia_sp500") await expect(card.getByText("全部能力已验证")).toBeVisible();
  }

  await page.getByRole("button", { name: "下一步：官方条款" }).click();
  await expect(page.getByRole("heading", { name: "官方条款" })).toBeVisible();
  await expect(page.getByRole("button", { name: /查看官方条款/ })).toHaveCount(8);
  await page.getByRole("button", { name: "我已逐项阅读并确认" }).click();

  await page.getByRole("button", { name: "下一步：真实数据初始化" }).click();
  await expect(page.getByRole("heading", { name: "真实数据初始化" })).toBeVisible();
  await expect(page.getByText("18 / 63")).toBeVisible();
  await expect(page.getByText("失败 0 · 限流等待 45")).toBeVisible();
  await page.getByRole("button", { name: "检查进度" }).click();
  await page.getByRole("button", { name: "进入 Northstar" }).click();

  await expect(page.getByRole("link", { name: "Northstar 首页" })).toBeVisible();
  expect(new URL(page.url()).pathname).toBe("/today");
  await expect(page.getByText("alpaca-private-1234")).toHaveCount(0);
  expect(await page.evaluate(() => (window as unknown as { __northstarDesktopCalls: string[] }).__northstarDesktopCalls)).toContain("save_provider_secret");
});
