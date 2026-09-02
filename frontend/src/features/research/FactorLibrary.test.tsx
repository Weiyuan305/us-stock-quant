import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import { FactorLibrary } from "./FactorLibrary";

const checksum = "b".repeat(64);
const metrics = {
  minimum_price_market_sessions: 1260,
  minimum_sec_quarters: null,
  minimum_news_sessions: null,
  minimum_news_clusters: null,
  minimum_median_coverage: 0.8,
  minimum_fold_coverage: 0.7,
  minimum_rank_ic_20d: 0,
  minimum_icir: 0.4,
  minimum_direction_hit_rate: 0.55,
  minimum_aligned_horizons: 3,
  maximum_reverse_rank_ic: 0,
  minimum_quintile_fold_ratio: 0.8,
  minimum_neutralized_rank_ic: 0.02,
  maximum_rank_correlation: 0.5,
  minimum_ablation_sharpe_gain: null,
  minimum_deflated_sharpe_probability: 0.96,
  optional_source_coverage: null,
};
const gateCodes = Object.keys(metrics);

function factor(id: string, name: string) {
  return {
    id,
    name,
    family: "momentum",
    source_dependencies: ["price_volume"],
    expected_direction: 1,
    primary_horizon: 20,
    code_checksum: checksum,
    parent_factor_version_id: null,
    created_by_run_id: "agent-run-1",
    created_at: "2026-08-19T10:00:00Z",
    latest_evaluation: null,
  };
}

function factorEvidence(id: string, state: "active" | "rejected" = "active") {
  return {
    factor_version_id: id,
    lifecycle_state: state,
    semantic_trial_count: 3,
    first_hard_failure: state === "rejected" ? "cost_rejected" : null,
    analytics: {},
    equity: [
      { session: "2026-01-02", candidate: 1, SPY: 1, investable_equal_weight: 1 },
      { session: "2026-01-05", candidate: 1.02, SPY: 1.01, investable_equal_weight: 0.99 },
    ],
    partitions: [{
      partition: "final_holdout", start_session: "2025-01-02", end_session: "2026-01-05",
      metrics: {}, checksum,
    }],
    benchmarks: ["SPY", "investable_equal_weight"],
    strategy_version_id: "strategy-1", backtest_id: "backtest-1", backtest_trial_id: "trial-1",
  } as const;
}

it("shows a registry and places selected detail immediately after its row", async () => {
  const user = userEvent.setup();
  const factors = [factor("factor-1", "价格动量"), factor("factor-2", "质量稳定性")];
  const evaluation = {
    id: "evaluation-2",
    factor_version_id: "factor-2",
    context_snapshot_id: "context-1",
    data_manifest_checksum: checksum,
    judge_policy_version: "factor-promotion-v1",
    metrics,
    gates: gateCodes.map((code) => ({
      code,
      state: code === "optional_source_coverage" ? "not_applicable" : "passed",
      actual: metrics[code as keyof typeof metrics],
      threshold: code === "optional_source_coverage" ? null : 0,
      hard: code !== "optional_source_coverage",
      reason: code === "minimum_sec_quarters" ? "该因子不依赖 SEC，指标不适用。" : `${code} 已检查。`,
    })),
    verdict: "qualified",
    checksum,
    created_at: "2026-08-19T11:00:00Z",
  };
  const client = {
    factorVersions: vi.fn(async () => ({ items: factors, next_cursor: null })),
    factorEvidence: vi.fn(async (id: string) => factorEvidence(id)),
    factorVersion: vi.fn(async (id: string) => ({
      version: { ...factors.find((item) => item.id === id)!, latest_evaluation: evaluation },
      expression: { operator: "column", name: "momentum_20d" },
      observation_policy: { as_of: "session_close", lag_sessions: 1, missing: null },
      evaluations: [evaluation],
    })),
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><FactorLibrary /></ApiProvider>);

  await user.click(await screen.findByRole("button", { name: /质量稳定性/ }));
  const selected = screen.getByRole("button", { name: /质量稳定性/ });
  const detail = await screen.findByRole("region", { name: "质量稳定性详情" });
  expect(selected.compareDocumentPosition(detail) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  expect(detail).toHaveTextContent("因子详情");
  expect(detail).toHaveTextContent("—");
  expect(detail).toHaveTextContent("该因子不依赖 SEC，指标不适用。");
  expect(detail).toHaveTextContent("0.000");
  expect(detail).toHaveTextContent("同期可投资股票池等权");
  expect(client.factorVersion).toHaveBeenLastCalledWith("factor-2", expect.any(AbortSignal));
});

it("shows the first hard failure and keeps rejected factors inspectable", async () => {
  const rejected = factor("factor-rejected", "高换手动量");
  const client = {
    factorVersions: vi.fn(async () => ({ items: [rejected], next_cursor: null })),
    factorEvidence: vi.fn(async () => factorEvidence(rejected.id, "rejected")),
    factorVersion: vi.fn(async () => ({
      version: rejected,
      expression: { operator: "column", name: "momentum_20d" },
      observation_policy: { as_of: "session_close", lag_sessions: 1, missing: null },
      evaluations: [],
    })),
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><FactorLibrary /></ApiProvider>);
  expect(await screen.findByText("成本后失效")).toBeInTheDocument();
  expect(screen.getByText("候选净值")).toBeInTheDocument();
  expect(screen.getByText("SPY")).toBeInTheDocument();
});

it("renders loading, empty, and bounded error states", async () => {
  let resolveList: ((value: { items: never[]; next_cursor: null }) => void) | undefined;
  const client = {
    factorVersions: vi.fn(() => new Promise((resolve) => { resolveList = resolve; })),
  } as unknown as ApiClient;
  const view = render(<ApiProvider client={client}><FactorLibrary /></ApiProvider>);
  expect(screen.getByText("正在读取正式因子版本")).toBeInTheDocument();
  resolveList?.({ items: [], next_cursor: null });
  expect(await screen.findByText("还没有正式因子版本")).toBeInTheDocument();

  view.unmount();
  const failed = {
    factorVersions: vi.fn(async () => { throw new Error("raw provider api_key=unsafe"); }),
  } as unknown as ApiClient;
  render(<ApiProvider client={failed}><FactorLibrary /></ApiProvider>);
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("因子库暂时不可用"));
  expect(document.body.textContent).not.toMatch(/api_key|raw provider/i);
});
