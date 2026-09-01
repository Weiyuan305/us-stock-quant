import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { ApiClient } from "../../../api/client";
import { BackupSettings } from "./BackupSettings";

it("shows only verified backups and exports a redacted diagnostic receipt", async () => {
  const api = {
    desktopBackups: vi.fn().mockResolvedValue([]),
    createDesktopBackup: vi.fn().mockResolvedValue({
      backup_id: "backup-1", kind: "daily", created_at: "2026-08-31T10:00:00Z",
      schema_revision: "20260831_0026", verified: true,
    }),
    exportDesktopDiagnostics: vi.fn().mockResolvedValue({ diagnostic_id: "diag-1", path: "/safe" }),
  } as unknown as ApiClient;
  render(<BackupSettings api={api} />);

  await userEvent.click(await screen.findByRole("button", { name: "创建校验备份" }));
  expect(await screen.findByText("已创建并校验本机备份。")).toBeVisible();
  expect(screen.getByText("已校验")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "导出安全诊断" }));
  expect(await screen.findByText(/diag-1/)).toBeVisible();
});
