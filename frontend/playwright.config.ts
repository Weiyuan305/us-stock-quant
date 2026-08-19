import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:5183",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    { name: "desktop-chromium", grep: /@desktop/, use: { ...devices["Desktop Chrome"] } },
    { name: "iphone", grep: /@iphone/, use: { ...devices["iPhone 15"], browserName: "chromium" } },
  ],
  webServer: [
    {
      command: "PYTHONPATH=src NORTHSTAR_E2E_HOLDINGS=1 .venv/bin/python -m us_stock_quant.testing.e2e_seed --runtime ../runtime/e2e-live --project-root .. && PYTHONPATH=src NORTHSTAR_E2E_QUOTES=1 NORTHSTAR_E2E_HOLDINGS=1 NORTHSTAR_E2E_HOLDING_FAIL_ONCE=1 NEWS_BACKGROUND_ENABLED=false .venv/bin/python -m us_stock_quant.cli --runtime ../runtime/e2e-live serve --host 127.0.0.1 --port 8011",
      cwd: "../backend",
      url: "http://127.0.0.1:8011/api/v1/health",
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: "NORTHSTAR_API_TARGET=http://127.0.0.1:8011 npm run dev -- --port 5183",
      cwd: ".",
      url: "http://127.0.0.1:5183",
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
