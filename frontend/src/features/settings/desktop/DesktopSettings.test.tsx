import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import { DesktopSettings, type DesktopLifecycleClient } from "./DesktopSettings";

it("shows actual login state and rolls back a failed toggle", async () => {
  const desktop: DesktopLifecycleClient = {
    status: vi.fn().mockResolvedValue({ enabled: true }),
    setAutostart: vi.fn().mockRejectedValue(new Error("failed")),
    refresh: vi.fn(), showLogs: vi.fn(), quit: vi.fn(), deleteLocalData: vi.fn(),
  };
  render(<DesktopSettings desktop={desktop} />);

  const toggle = await screen.findByRole("checkbox", { name: /登录时启动/ });
  expect(toggle).toBeChecked();
  await userEvent.click(toggle);
  expect(await screen.findByText(/已恢复原状态/)).toBeVisible();
  expect(toggle).toBeChecked();
});
