import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, vi } from "vitest";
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

beforeEach(() => {
  window.history.replaceState({}, "", "/research?view=factors");
});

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

function factorEvidence(
  id: string,
  state: "active" | "rejected" | "blocked" | "failed" = "active",
) {
  return {
    factor_version_id: id,
    lifecycle_state: state,
    semantic_trial_count: 3,
    first_hard_failure: state === "rejected"
      ? "cost_rejected"
      : state === "blocked"
        ? "coverage_insufficient"
        : state === "failed"
          ? "execution_failed"
          : null,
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

it.each([
  ["qualified", "已通过 Judge"],
  ["failed", "统计检验未通过"],
])("shows a registry with the correct %s Judge conclusion", async (verdict, label) => {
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
    verdict,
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
  expect(detail).toHaveTextContent(label);
  expect(detail).not.toHaveTextContent("评估失败");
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

it("keeps blocked and failed evidence as distinct lifecycle outcomes", async () => {
  const user = userEvent.setup();
  const blocked = factor("factor-blocked", "覆盖不足因子");
  const failed = factor("factor-failed", "执行失败因子");
  const factors = [blocked, failed];
  const client = {
    factorVersions: vi.fn(async () => ({ items: factors, next_cursor: null })),
    factorEvidence: vi.fn(async (id: string) => factorEvidence(
      id,
      id === blocked.id ? "blocked" : "failed",
    )),
    factorVersion: vi.fn(async (id: string) => ({
      version: factors.find((item) => item.id === id)!,
      expression: { operator: "column", name: "momentum_20d" },
      observation_policy: { as_of: "session_close", lag_sessions: 1, missing: null },
      evaluations: [],
    })),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><FactorLibrary /></ApiProvider>);

  const blockedRow = await screen.findByRole("button", { name: /覆盖不足因子/ });
  const failedRow = await screen.findByRole("button", { name: /执行失败因子/ });
  await waitFor(() => {
    expect(blockedRow).toHaveTextContent("blocked");
    expect(failedRow).toHaveTextContent("failed");
  });

  await user.click(screen.getByRole("button", { name: "数据阻断" }));
  expect(screen.getByRole("button", { name: /覆盖不足因子/ })).toBeVisible();
  expect(screen.queryByRole("button", { name: /执行失败因子/ })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "执行失败" }));
  expect(screen.queryByRole("button", { name: /覆盖不足因子/ })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /执行失败因子/ })).toBeVisible();
});

it("shows evidence request failures without presenting them as a Judge conclusion", async () => {
  const user = userEvent.setup();
  const unavailable = factor("factor-unavailable", "证据接口异常因子");
  const client = {
    factorVersions: vi.fn(async () => ({ items: [unavailable], next_cursor: null })),
    factorEvidence: vi.fn(async () => { throw new Error("backend 500"); }),
    factorVersion: vi.fn(async () => ({
      version: unavailable,
      expression: { operator: "column", name: "momentum_20d" },
      observation_policy: { as_of: "session_close", lag_sessions: 1, missing: null },
      evaluations: [],
    })),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><FactorLibrary /></ApiProvider>);

  const row = await screen.findByRole("button", { name: /证据接口异常因子/ });
  expect(await screen.findByRole("alert")).toHaveTextContent("证据读取失败，请重试");
  expect(row).toHaveTextContent("证据读取失败");
  expect(row).not.toHaveTextContent("inconclusive");

  await user.click(screen.getByRole("button", { name: "证据不足" }));
  expect(row).not.toBeVisible();
});

it("opens the factor selected by the discovery batch deep link", async () => {
  const factors = [factor("factor-1", "价格动量"), factor("factor-2", "质量稳定性")];
  const client = {
    factorVersions: vi.fn(async () => ({ items: factors, next_cursor: null })),
    factorEvidence: vi.fn(async (id: string) => factorEvidence(id)),
    factorVersion: vi.fn(async (id: string) => ({
      version: factors.find((item) => item.id === id)!,
      expression: { operator: "column", name: "momentum_20d" },
      observation_policy: { as_of: "session_close", lag_sessions: 1, missing: null },
      evaluations: [],
    })),
  } as unknown as ApiClient;
  window.history.replaceState({}, "", "/research?view=factors&factor=factor-2");

  render(<ApiProvider client={client}><FactorLibrary /></ApiProvider>);

  expect(await screen.findByRole("button", { name: /质量稳定性/ })).toHaveAttribute(
    "aria-current",
    "true",
  );
  expect(await screen.findByRole("region", { name: "质量稳定性详情" })).toBeVisible();
  expect(client.factorVersion).toHaveBeenCalledWith("factor-2", expect.any(AbortSignal));
});

it("labels seeded unevaluated factors as references rather than formal evidence", async () => {
  const reference = {
    ...factor("factor-reference", "价格动量参考"),
    created_by_run_id: null,
  };
  const client = {
    factorVersions: vi.fn(async () => ({ items: [reference], next_cursor: null })),
    factorEvidence: vi.fn(async () => factorEvidence(reference.id)),
    factorVersion: vi.fn(async () => ({
      version: reference,
      expression: { operator: "column", name: "momentum_20d" },
      observation_policy: { as_of: "session_close", lag_sessions: 1, missing: null },
      evaluations: [],
    })),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><FactorLibrary /></ApiProvider>);

  expect(await screen.findByRole("button", { name: /价格动量参考/ })).toHaveTextContent("reference");
  const detail = await screen.findByRole("region", { name: "价格动量参考详情" });
  expect(detail).toHaveTextContent("参考因子");
  expect(detail).toHaveTextContent("生命周期reference");
  expect(detail).not.toHaveTextContent("生命周期active");
  expect(screen.getByText(/只能用于研究比较/)).toBeVisible();
});

it("renders loading, empty, and bounded error states", async () => {
  let resolveList: ((value: { items: never[]; next_cursor: null }) => void) | undefined;
  const client = {
    factorVersions: vi.fn(() => new Promise((resolve) => { resolveList = resolve; })),
  } as unknown as ApiClient;
  const view = render(<ApiProvider client={client}><FactorLibrary /></ApiProvider>);
  expect(screen.getByText("正在读取因子版本")).toBeInTheDocument();
  resolveList?.({ items: [], next_cursor: null });
  expect(await screen.findByText("还没有因子版本")).toBeInTheDocument();

  view.unmount();
  const failed = {
    factorVersions: vi.fn(async () => { throw new Error("raw provider api_key=unsafe"); }),
  } as unknown as ApiClient;
  render(<ApiProvider client={failed}><FactorLibrary /></ApiProvider>);
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("因子库暂时不可用"));
  expect(document.body.textContent).not.toMatch(/api_key|raw provider/i);
});
