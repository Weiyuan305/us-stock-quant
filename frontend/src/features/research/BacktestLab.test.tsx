import { render, screen, within } from "@testing-library/react";
import { vi } from "vitest";
import { ApiProvider } from "../../app/ApiProvider";
import { ApiError, type ApiClient } from "../../api/client";
import { BacktestLab } from "./BacktestLab";

const checksum = "c".repeat(64);
const scenarioCodes = ["base_open", "cost_30", "cost_50", "next_vwap", "delay_one_session"];

function candidate() {
  return {
    id: "strategy-candidate-1",
    parent_version_id: "strategy-formal",
    target_size: 15,
    rebalance_rule: "weekly",
    hard_risk_policy_id: "northstar-hard-risk-v1",
    created_by_run_id: "agent-run-1",
    content_checksum: checksum,
    created_at: "2026-08-19T10:00:00Z",
    status: "candidate",
    backtest_id: "backtest-1",
    gates: [],
    required_warnings: [],
    activation_eligible: false,
    failure: null,
  };
}

it("shows fixed scenarios, comparison fields, and missing metrics without invention", async () => {
  const version = candidate();
  const client = {
    strategyVersions: vi.fn(async () => ({ items: [version], next_cursor: null })),
    strategyVersion: vi.fn(async () => ({
      version,
      factors: [{ factor_version_id: "factor-1", weight: 1, direction: 1, transform: { operator: "identity" }, missing_policy: { missing: null } }],
      events: [],
      scenarios: scenarioCodes.map((code) => ({
        code,
        status: code === "next_vwap" ? "unavailable" : "completed",
        reason_code: code === "next_vwap" ? "provider_vwap_unavailable" : null,
        full_checksum: checksum,
        fold_checksums: Array(5).fill(checksum),
        holdout_checksum: checksum,
        formal_full_checksum: checksum,
        formal_fold_checksums: Array(5).fill(checksum),
        formal_holdout_checksum: checksum,
      })),
      metrics: {
        holdout_sharpe: 0.8,
        holdout_sharpe_gain: 0.2,
        holdout_net_return_gain: 0.04,
        drawdown_degradation: null,
        better_fold_ratio: 0.8,
        cost_30bps_ir: 0.1,
        stress_holdout_return: 0.01,
        delayed_excess_return: 0.02,
        breakeven_cost_multiple: 2,
        maximum_adv_participation: 0.02,
        portfolio_valid: 1,
        deflated_sharpe_probability: 0.97,
      },
    })),
    strategyVersionDiff: vi.fn(async () => ({
      formal_strategy_version_id: "strategy-formal",
      candidate_strategy_version_id: version.id,
      factor_changes: [{ factor_version_id: "factor-1", formal_weight: null, candidate_weight: 1, formal_direction: null, candidate_direction: 1 }],
      target_size: { formal: 20, candidate: 15 },
      rebalance_rule: { formal: "monthly", candidate: "weekly" },
      holdings: { formal: [{ ticker: "SPY", weight: 1 }], candidate: [{ ticker: "AAPL", weight: 0.2 }] },
      cash: { formal: 0, candidate: 0.8 },
      turnover: { formal: 0, candidate: 0.2 },
      evidence_checksum: checksum,
    })),
    capitalReadiness: vi.fn(async () => ({
      id: "capital-1", strategy_version_id: version.id, context_snapshot_id: "context-1",
      qlib_run_id: "qlib-1", policy_version: "capital-reference-v1",
      state: "shadow_observing", ready: false,
      metrics: {
        qlib_status: "completed", qlib_reason: null, qlib_incremental_rank_ic: 0.02,
        qlib_seed_runs: 20, dsr_probability: 0.97, pbo_probability: 0.1,
        execution_status: "completed", execution_observations: 30, execution_rmse: 0.01,
        regime_status: "completed", shadow_observations: 12, shadow_sessions: 80,
        shadow_tracking_error: 0.02, warnings: [], required_license_providers: [],
        missing_license_providers: [],
      },
      gates: [
        { code: "shadow_observations", passed: false, actual: 12, required: 52 },
        { code: "shadow_duration", passed: false, actual: 80, required: 252 },
        { code: "shadow_tracking_error", passed: true, actual: 0.02, required: 0.08 },
      ],
      checksum, created_at: "2026-08-19T12:00:00Z",
    })),
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><BacktestLab /></ApiProvider>);

  const scenarios = await screen.findByRole("table", { name: "固定回测场景" });
  expect(within(scenarios).getAllByRole("row").slice(1).map((row) => row.textContent)).toEqual([
    expect.stringContaining("基础·次日开盘"),
    expect.stringContaining("30 bps 成本"),
    expect.stringContaining("50 bps 压力"),
    expect.stringContaining("次日 VWAP"),
    expect.stringContaining("延迟一交易日"),
  ]);
  expect(scenarios).toHaveTextContent("provider_vwap_unavailable");
  expect(screen.getByText("正式 20 · 候选 15")).toBeInTheDocument();
  expect(screen.getByText("正式 monthly · 候选 weekly")).toBeInTheDocument();
  expect(screen.getByTestId("drawdown-degradation")).toHaveTextContent("—");
  expect(screen.getByLabelText("影子观察硬门槛")).toHaveTextContent("12 次 / 80 个交易日");
  expect(screen.getByLabelText("影子观察硬门槛")).toHaveTextContent("不能激活");
});

it("distinguishes stale evidence from an unspecified failure", async () => {
  const client = {
    strategyVersions: vi.fn(async () => { throw new ApiError(409, "stale_evidence", "unsafe raw"); }),
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><BacktestLab /></ApiProvider>);

  expect(await screen.findByRole("alert")).toHaveTextContent("证据已过期");
  expect(document.body.textContent).not.toContain("unsafe raw");
});
