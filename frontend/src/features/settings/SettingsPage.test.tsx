import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import { SettingsPage } from "./SettingsPage";

it("labels the settings center as real-data configuration without a demo switch", async () => {
  const api = {
    providerConfigurations: vi.fn().mockResolvedValue([]),
    desktopTasks: vi.fn().mockResolvedValue({
      total: 0, completed: 0, failed: 0, rate_limited: 0, current_symbol: null,
      next_retry_at: null, active_operation: null, paused: false, blockers: [],
    }),
    desktopBackups: vi.fn().mockResolvedValue([]),
  } as unknown as ApiClient;
  render(<ApiProvider client={api}><SettingsPage /></ApiProvider>);

  expect(screen.getByRole("heading", { name: "本机设置" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "数据源" })).toBeVisible();
  expect(document.body.textContent).not.toContain("演示模式");
});
