import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { ApiClient } from "../../../api/client";
import { TaskCenter } from "./TaskCenter";

it("renders exact bootstrap counts and real retry time without a fabricated percentage", async () => {
  const summary = {
    total: 63, completed: 18, failed: 1, rate_limited: 44, current_symbol: null,
    next_retry_at: "2026-09-01T00:00:00Z", active_operation: null, paused: false,
    blockers: [{ code: "rate_limited", provider_id: "twelve_data", requirement_id: null, recovery_action: "wait_until_retry" }],
  } as const;
  const api = {
    desktopTasks: vi.fn().mockResolvedValue(summary),
    pauseDesktopTasks: vi.fn().mockResolvedValue({ ...summary, paused: true }),
  } as unknown as ApiClient;
  render(<TaskCenter api={api} />);

  expect(await screen.findByText("18 / 63")).toBeVisible();
  expect(screen.queryByText("10%")).not.toBeInTheDocument();
  expect(screen.getByText(/2026/)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "暂停后台任务" }));
  expect(await screen.findByRole("button", { name: "继续后台任务" })).toBeVisible();
});
