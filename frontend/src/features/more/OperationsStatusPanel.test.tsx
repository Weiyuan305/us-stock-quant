import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import type { ApiClient } from "../../api/client";
import type { OperationsStatus } from "../../api/contracts";
import { OperationsStatusPanel } from "./OperationsStatusPanel";

const partial: OperationsStatus = {
  service: "running",
  runner: "idle",
  last_completed_session: "2026-08-21",
  current_run: null,
  next_due_at: "2026-08-24T20:30:00+00:00",
  evidence: {
    state: "partial",
    sip: "unavailable",
    corporate_actions: "healthy",
    sec: "healthy",
    latest_receipt_at: null,
  },
  backup: {
    state: "healthy",
    latest_backup_id: "backup-safe",
    last_verified_at: "2026-08-24T13:00:00+00:00",
  },
  maturity: {
    monthly_observations: 3,
    monthly_required: 20,
    shadow_sessions: 14,
    shadow_required: 63,
  },
  limitations: ["sip_evidence_unavailable", "observations_immature"],
  generated_at: "2026-08-24T13:00:00+00:00",
};

it("shows real evidence and natural maturity without simulated progress", async () => {
  const client = { operationsStatus: async () => partial } as ApiClient;
  render(<OperationsStatusPanel client={client} />);

  expect(await screen.findByText("正式 VWAP 尚不可用")).toBeInTheDocument();
  expect(screen.getByText("月末观察 3 / 20")).toBeInTheDocument();
  expect(screen.getByText("影子交易日 14 / 63")).toBeInTheDocument();
  expect(screen.getByText("公司行动 双源健康")).toBeInTheDocument();
  expect(screen.getByText("SEC 点时因子健康")).toBeInTheDocument();
  expect(screen.getByText("最近运行 2026-08-21")).toBeInTheDocument();
  expect(screen.queryByText(/100%/)).not.toBeInTheDocument();
});

it("uses a fixed safe error instead of exposing response details", async () => {
  const client = {
    operationsStatus: async () => {
      throw new Error("api_key=secret");
    },
  } as unknown as ApiClient;
  render(<OperationsStatusPanel client={client} />);
  expect(await screen.findByText("运行状态暂时不可读取")).toBeInTheDocument();
  expect(screen.queryByText(/secret/)).not.toBeInTheDocument();
});

it("does not call a partial SIP receipt healthy or merely expired", async () => {
  const client = {
    operationsStatus: async () => ({
      ...partial,
      evidence: { ...partial.evidence, sip: "stale" as const },
    }),
  } as ApiClient;
  render(<OperationsStatusPanel client={client} />);

  expect(await screen.findByText("正式 VWAP 覆盖待更新")).toBeInTheDocument();
  expect(screen.queryByText("SIP 健康")).not.toBeInTheDocument();
});
