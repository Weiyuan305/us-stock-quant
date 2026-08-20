import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import type { CapitalGateCode } from "../../api/contracts";
import { CapitalReferencePanel } from "./CapitalReferencePanel";

const GATES: CapitalGateCode[] = [
  "live_only",
  "historical_promotion",
  "authoritative_data",
  "qlib_baselines",
  "qlib_incremental_rank_ic",
  "qlib_seed_stability",
  "deflated_sharpe",
  "backtest_overfitting",
  "execution_calibration",
  "stress_tests",
  "shadow_observations",
  "shadow_duration",
  "shadow_tracking_error",
  "unresolved_warnings",
];

function fixture() {
  return {
    capitalReadiness: vi.fn(async () => ({
      id: "assessment-1",
      strategy_version_id: "strategy-1",
      context_snapshot_id: "context-1",
      qlib_run_id: "qlib-1",
      policy_version: "capital-reference-v1" as const,
      state: "shadow_observing" as const,
      ready: false,
      metrics: {
        qlib_status: "completed" as const,
        qlib_reason: null,
        qlib_incremental_rank_ic: 0.0134,
        qlib_seed_runs: 20,
        dsr_probability: 0.965,
        pbo_probability: 0.18,
        execution_status: "unavailable" as const,
        execution_observations: 7,
        execution_rmse: null,
        regime_status: "completed" as const,
        shadow_observations: 30,
        shadow_sessions: 120,
        shadow_tracking_error: 0.002,
        warnings: [
          "execution_model_uncalibrated" as const,
          "provider_license_unverified" as const,
        ],
        required_license_providers: ["market-data"],
        missing_license_providers: ["market-data"],
      },
      gates: GATES.map((code) => ({
        code,
        passed: code !== "execution_calibration",
        actual: code !== "execution_calibration",
        required: true,
      })),
      checksum: "a".repeat(64),
      created_at: "2026-08-20T08:00:00Z",
    })),
    qlibValidationStatus: vi.fn(async () => ({
      installed: true,
      required_for_capital_reference: true as const,
      message: "Qlib validation is available.",
      latest: null,
    })),
    runQlibValidation: vi.fn(async () => ({ state: "succeeded" })),
    assessCapitalReadiness: vi.fn(async () => ({ state: "succeeded" })),
    recordExecutionObservation: vi.fn(async () => ({
      id: "execution-1",
      strategy_version_id: "strategy-1",
      signal_id: "signal-1",
      executed_at: "2026-08-20T02:30:00Z",
      shares: 5,
      reference_price: 100,
      fill_price: 100.2,
      fees: 1,
      source: "user_confirmed" as const,
      checksum: "b".repeat(64),
      created_at: "2026-08-20T02:31:00Z",
    })),
    recordDataLicenseAttestation: vi.fn(async () => ({
      id: "c".repeat(64),
      provider: "market-data",
      usage_scope: "private_research" as const,
      terms_url: "https://licenses.example/market-data",
      document_checksum: "d".repeat(64),
      private_research_permitted: true as const,
      source: "user_attested" as const,
      checksum: "c".repeat(64),
      expires_at: "2027-08-20T00:00:00Z",
      created_at: "2026-08-20T00:00:00Z",
    })),
  } as unknown as ApiClient;
}

function renderPanel(client = fixture()) {
  return {
    client,
    ...render(
      <ApiProvider client={client}>
        <CapitalReferencePanel authority={{
          strategy_version_id: "strategy-1",
          context_snapshot_id: "context-1",
        }} />
      </ApiProvider>,
    ),
  };
}

it("shows fixed capital gates instead of a generic green strategy label", async () => {
  renderPanel();

  expect(await screen.findByText("前瞻影子观察中")).toBeInTheDocument();
  expect(screen.getByText("0.0134")).toBeInTheDocument();
  expect(screen.getByText("96.5%")).toBeInTheDocument();
  expect(screen.getByText("真实成交成本校准")).toBeInTheDocument();
  expect(screen.getByText("真实成交样本不足，成本模型尚未校准")).toBeInTheDocument();
  expect(document.body.textContent).not.toMatch(/自动下单|演示数据|Demo/i);
});

it("runs Qlib and capital assessment only against the bound authority", async () => {
  const user = userEvent.setup();
  const { client } = renderPanel();

  await user.click(await screen.findByRole("button", { name: "运行 Qlib 复核" }));
  await waitFor(() => expect(client.runQlibValidation).toHaveBeenCalledWith({
    strategy_version_id: "strategy-1",
    context_snapshot_id: "context-1",
  }));
  await user.click(screen.getByRole("button", { name: "重新评估资本参考" }));
  await waitFor(() => expect(client.assessCapitalReadiness).toHaveBeenCalledWith({
    strategy_version_id: "strategy-1",
    context_snapshot_id: "context-1",
  }));
});

it("records a user-confirmed fill without exposing an order action", async () => {
  const user = userEvent.setup();
  const { client } = renderPanel();
  await screen.findByText("前瞻影子观察中");

  await user.click(screen.getByText("录入人工确认的真实成交，用于校准滑点与费用"));
  await user.type(screen.getByLabelText("LIVE 信号 ID"), "signal-1");
  fireEvent.change(screen.getByLabelText("实际成交时间"), {
    target: { value: "2026-08-20T10:30" },
  });
  await user.type(screen.getByLabelText("成交股数"), "5");
  await user.type(screen.getByLabelText("成交价（美元）"), "100.2");
  await user.clear(screen.getByLabelText("费用（美元）"));
  await user.type(screen.getByLabelText("费用（美元）"), "1");
  await user.click(screen.getByRole("button", { name: "保存成交校准样本" }));

  await waitFor(() => expect(client.recordExecutionObservation).toHaveBeenCalledWith(
    expect.objectContaining({
      strategy_version_id: "strategy-1",
      signal_id: "signal-1",
      shares: 5,
      fill_price: 100.2,
      fees: 1,
    }),
  ));
  expect(await screen.findByText(/execution-1/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /下单|买入|卖出/ })).not.toBeInTheDocument();
});

it("records an explicit license attestation without treating an API key as permission", async () => {
  const user = userEvent.setup();
  const { client } = renderPanel();
  await screen.findByText("前瞻影子观察中");

  await user.click(screen.getByText("补充缺失的数据许可凭据（仅私人投研用途）"));
  expect(screen.getByText(/API Key 只证明可访问/)).toBeInTheDocument();
  await user.type(
    screen.getByLabelText("官方许可条款 HTTPS 地址"),
    "https://licenses.example/market-data",
  );
  await user.type(screen.getByLabelText("条款文件 SHA-256"), "d".repeat(64));
  fireEvent.change(screen.getByLabelText("许可到期时间"), {
    target: { value: "2027-08-20T10:30" },
  });
  await user.click(screen.getByLabelText(/我已核对上述条款/));
  await user.click(screen.getByRole("button", { name: "保存不可变许可声明" }));

  await waitFor(() => expect(client.recordDataLicenseAttestation).toHaveBeenCalledWith(
    expect.objectContaining({
      provider: "market-data",
      terms_url: "https://licenses.example/market-data",
      document_checksum: "d".repeat(64),
      private_research_permitted: true,
    }),
  ));
});
