import { expect, test, type Page } from "@playwright/test";

async function installDesktopLifecycleFixture(page: Page) {
  await page.addInitScript(() => {
    const calls: string[] = [];
    let paused = false;
    let autostart = true;
    const json = (body: unknown, status = 200) => ({
      status,
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    const taskSummary = () => ({
      total: 63, completed: 63, failed: 0, rate_limited: 0, current_symbol: null,
      next_retry_at: null, active_operation: null, paused, blockers: [],
    });
    Object.assign(window, {
      __northstarDesktopCalls: calls,
      __TAURI_INTERNALS__: {
        invoke: async (command: string, args: Record<string, unknown> = {}) => {
          calls.push(command);
          if (command === "runtime_connection") return { base_url: "http://127.0.0.1:49152", websocket_base_url: "ws://127.0.0.1:49152", token_generation: 1 };
          if (command === "core_health") return { state: "running", pid: 4321, generation: 1, safe_error_code: null };
          if (command === "autostart_status") return { enabled: autostart };
          if (command === "set_autostart") { autostart = Boolean(args.enabled); return { enabled: autostart }; }
          if (["refresh_now", "show_logs", "show_main_window", "quit_northstar", "open_release_page"].includes(command)) return null;
          if (command === "get_build_info") return { version: "0.2.0", commit: "a".repeat(40), built_at: "2026-08-31T10:44:44+00:00", target: "aarch64-apple-darwin", release_page_url: "https://github.com/Weiyuan305/us-stock-quant/releases" };
          if (command === "api_request") {
            const method = String(args.method);
            const path = String(args.path);
            if (path === "/api/v1/desktop/onboarding") return json({ current_step: "complete", profile_ready: true, providers_ready: true, terms_ready: true, bootstrap_ready: true, blockers: [] });
            if (path === "/api/v1/desktop/tasks" && method === "GET") return json(taskSummary());
            if (path === "/api/v1/desktop/tasks/pause" && method === "PUT") { paused = JSON.parse(String(args.body)).paused; return json(taskSummary()); }
            if (path === "/api/v1/desktop/backups") return json({ items: [] });
            return json({ error: { code: "fixture_not_available", message: "fixture not available", details: {}, retryable: false } }, 503);
          }
          throw new Error("fixture_command_unavailable");
        },
      },
    });
  });
}

test("@desktop lifecycle controls preserve background state and issue an explicit full quit", async ({ page }) => {
  await installDesktopLifecycleFixture(page);
  await page.goto("/settings/providers");

  const initialHealth = await page.evaluate(() => (window as unknown as {
    __TAURI_INTERNALS__: { invoke(command: string): Promise<unknown> };
  }).__TAURI_INTERNALS__.invoke("core_health"));
  expect(initialHealth).toMatchObject({ state: "running", pid: 4321 });

  const autostart = await page.getByRole("checkbox", { name: /登录时启动/ });
  await expect(autostart).toBeChecked();
  await autostart.click();
  await expect(autostart).not.toBeChecked();

  await expect(page.getByText("63 / 63")).toBeVisible();
  await page.getByRole("button", { name: "暂停后台任务" }).click();
  await expect(page.getByRole("button", { name: "继续后台任务" })).toBeVisible();
  await page.getByRole("button", { name: "继续后台任务" }).click();
  await expect(page.getByRole("button", { name: "暂停后台任务" })).toBeVisible();

  await page.getByRole("button", { name: "立即刷新真实数据" }).click();
  await page.getByRole("button", { name: "打开本机日志" }).click();
  await page.evaluate(() => (window as unknown as {
    __TAURI_INTERNALS__: { invoke(command: string): Promise<unknown> };
  }).__TAURI_INTERNALS__.invoke("show_main_window"));
  await page.getByRole("button", { name: "完全退出 Northstar" }).click();

  const calls = await page.evaluate(() => (window as unknown as { __northstarDesktopCalls: string[] }).__northstarDesktopCalls);
  expect(calls).toEqual(expect.arrayContaining([
    "core_health", "set_autostart", "refresh_now", "show_logs", "show_main_window", "quit_northstar",
  ]));
});
