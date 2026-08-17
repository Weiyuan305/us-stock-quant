import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { vi } from "vitest";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import type { StrategyEvidence } from "../../api/contracts";
import { ResearchPage } from "./ResearchPage";

const metrics = {
  full: { cagr: 0.18, annualized_volatility: 0.16, sharpe: 1.12, sortino: 1.5, maximum_drawdown: 0.22, turnover: 0.7, costs: 0.013 },
  benchmark: { cagr: 0.12, annualized_volatility: 0.18, sharpe: 0.78, maximum_drawdown: 0.31 },
  development: { cagr: 0.2, sharpe: 1.2, maximum_drawdown: 0.19 },
  holdout: { cagr: 0.14, sharpe: 0.95, maximum_drawdown: 0.22 },
  excess_return: 0.06,
};

const client = {
  getMode: () => "live",
  strategyEvidence: async () => ({
    strategy: "price-baseline-v2",
    mode: "live",
    status: "research_only",
    backtest_id: "backtest-1",
    snapshot_id: "live-snapshot-1",
    checks: [
      { code: "price_normalization", state: "passed", message: "价格口径通过。" },
      { code: "universe_coverage", state: "limited", message: "历史退市价格覆盖不足。" },
    ],
    limitations: ["历史退市价格覆盖不足。"],
    created_at: "2026-08-13T08:00:00Z",
  } satisfies StrategyEvidence),
  signals: async () => ({ batches: [{
    id: "signals-1", key: "batch-checksum", strategy: "price-baseline-v2", session: "2026-08-05",
    snapshot_id: "live-snapshot-1", mode: "live", parameters_checksum: "parameters-checksum", created_at: "2026-08-06T00:00:00Z",
    signals: [{ id: "signal-1", ticker: "AAPL", rank: 1, score: 92, action: "add", reasons: ["动量 95", "质量 91"], reference_price: 200, outcomes: [
      { horizon: 1, outcome_session: "2026-08-06", return_value: 0.01, reference_price: 200, benchmark_return: 0.005, snapshot_id: "live-snapshot-2" },
      { horizon: 5, outcome_session: "2026-08-12", return_value: 0.03, reference_price: 200, benchmark_return: 0.01, snapshot_id: "live-snapshot-3" },
      { horizon: 20, outcome_session: "2026-09-03", return_value: 0.08, reference_price: 200, benchmark_return: 0.04, snapshot_id: "live-snapshot-4" },
    ] }],
  }] }),
  experiments: async () => ({ items: [{ id: "experiment-1", name: "Price Baseline", git_commit: "abc1234", snapshot_id: "live-snapshot-1", mode: "live", parameters: { cost_bps: 15, target_size: 20 }, metrics, checksum: "experiment-checksum", created_at: "2026-08-06T00:00:00Z" }] }),
  factorStudies: async () => ({ items: [{ id: "factor-1", snapshot_id: "live-snapshot-1", mode: "live", factor: "momentum", metrics: { ic: { 1: 0.04, 5: 0.06, 20: 0.08 }, rank_ic: { 1: 0.05, 5: 0.07, 20: 0.09 }, icir: { 1: 0.6, 5: 0.8, 20: 1.1 }, quintile_returns: { 20: { 1: -0.01, 2: 0.01, 3: 0.02, 4: 0.04, 5: 0.07 } }, spread: { 20: 0.08 }, coverage: 0.96, turnover: 0.42, stability: 0.71 }, checksum: "factor-checksum", created_at: "2026-08-06T00:00:00Z" }] }),
  backtests: async () => ({ items: [{ id: "backtest-1", snapshot_id: "live-snapshot-1", mode: "live", strategy: "price-baseline-v2", parameters: { cost_bps: 15, target_size: 20 }, metrics, checksum: "backtest-checksum", created_at: "2026-08-06T00:00:00Z" }] }),
  backtestEquity: async () => ({ points: [
    { session: "2020-01-02", nav: 1, benchmark_nav: 1, drawdown: 0 },
    { session: "2026-08-05", nav: 2.4, benchmark_nav: 1.9, drawdown: -0.08 },
  ] }),
  experimentNotes: async () => ({ items: [{ id: "note-1", experiment_id: "experiment-1", content: "检查退场阈值", created_at: "2026-08-06T01:00:00Z" }] }),
  addExperimentNote: async (_id: string, content: string) => ({ id: "note-2", experiment_id: "experiment-1", content, created_at: "2026-08-06T02:00:00Z" }),
  quantResearchRuns: async () => ({ items: [], next_cursor: null }),
} as unknown as ApiClient;

it("shows validation evidence before immutable signals and performance", async () => {
  const user = userEvent.setup();
  render(<ApiProvider client={client}><ResearchPage /></ApiProvider>);

  await user.click(await screen.findByRole("tab", { name: "研究记录" }));
  await screen.findByText("信号日志");
  const content = document.body.textContent ?? "";
  const labels = ["策略可信度", "信号日志", "实验账本", "因子实验室"];
  for (let index = 1; index < labels.length; index += 1) {
    expect(content.indexOf(labels[index - 1])).toBeLessThan(content.indexOf(labels[index]));
  }
  expect(screen.getByRole("status", { name: "策略可信度" })).toHaveTextContent("仅研究");
  expect(screen.getByText("研究候选")).toBeInTheDocument();
  expect(screen.getByText("研究记录，不是交易指令")).toBeInTheDocument();
  expect(screen.getByText("较 SPY +4.00%")).toBeInTheDocument();
  expect(screen.queryByText("买入")).not.toBeInTheDocument();
  for (const label of ["AAPL", "2026-08-05", "live-snapshot-1", "1 日", "5 日", "20 日", "完整性校验", "Git 提交", "开发集", "样本外", "IC", "Rank IC", "ICIR", "基准", "累计交易成本", "退市历史缺失"]) {
    expect(screen.getAllByText(new RegExp(label))[0]).toBeInTheDocument();
  }
  expect(screen.getByText(/历史回测暂不使用当前基本面/)).toBeInTheDocument();
  expect(screen.getByText("检查退场阈值")).toBeInTheDocument();
  await user.type(screen.getByLabelText("实验备注"), "复核样本外回撤");
  await user.click(screen.getByRole("button", { name: "追加备注" }));
  expect(await screen.findByText("复核样本外回撤")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /编辑|删除/ })).not.toBeInTheDocument();
});

it("runs every research action through the current live client mode", async () => {
  const user = userEvent.setup();
  const actionClient = {
    ...client,
    createSignals: vi.fn(async () => undefined),
    createBacktest: vi.fn(async () => undefined),
    createFactorStudy: vi.fn(async () => undefined),
    createExperiment: vi.fn(async () => undefined),
  } as unknown as ApiClient;
  render(<ApiProvider client={actionClient}><ResearchPage /></ApiProvider>);
  await user.click(await screen.findByRole("tab", { name: "研究记录" }));
  await screen.findByText("信号日志");

  await user.click(screen.getByRole("button", { name: "检查月末价格信号" }));
  await waitFor(() => expect(actionClient.createSignals).toHaveBeenCalledWith());
  await user.click(screen.getByRole("button", { name: "运行价格策略 V2" }));
  await waitFor(() => expect(actionClient.createBacktest).toHaveBeenCalledWith());
  await user.click(screen.getByRole("button", { name: "研究动量因子" }));
  await waitFor(() => expect(actionClient.createFactorStudy).toHaveBeenCalledWith("momentum"));
  await user.click(screen.getByRole("button", { name: "锁定实验清单" }));
  await waitFor(() => expect(actionClient.createExperiment).toHaveBeenCalledWith("Price Baseline Review"));
});

it("disables the V2 backtest action when a hard evidence prerequisite is blocked", async () => {
  const blockedClient = {
    ...client,
    strategyEvidence: async () => ({
      ...(await client.strategyEvidence()),
      status: "blocked" as const,
      checks: [
        { code: "historical_universe", state: "failed" as const, message: "历史股票池不可用。" },
      ],
      limitations: ["历史股票池不可用。"],
    }),
  } as unknown as ApiClient;

  render(<ApiProvider client={blockedClient}><ResearchPage /></ApiProvider>);

  await userEvent.setup().click(await screen.findByRole("tab", { name: "研究记录" }));
  expect(await screen.findByRole("button", { name: "运行价格策略 V2" })).toBeDisabled();
});

it("does not display retained demo research records in the live product", async () => {
  const retainedDemoClient = {
    ...client,
    signals: async () => ({ batches: (await client.signals()).batches.map((item) => ({ ...item, snapshot_id: "demo-snapshot-1", mode: "demo" })) }),
    experiments: async () => ({ items: (await client.experiments()).items.map((item) => ({ ...item, snapshot_id: "demo-snapshot-1", mode: "demo" })) }),
    factorStudies: async () => ({ items: (await client.factorStudies()).items.map((item) => ({ ...item, snapshot_id: "demo-snapshot-1", mode: "demo" })) }),
    backtests: async () => ({ items: (await client.backtests()).items.map((item) => ({ ...item, snapshot_id: "demo-snapshot-1", mode: "demo" })) }),
  } as unknown as ApiClient;
  render(<ApiProvider client={retainedDemoClient}><ResearchPage /></ApiProvider>);

  await userEvent.setup().click(await screen.findByRole("tab", { name: "研究记录" }));
  await screen.findByText("信号日志");
  expect(screen.queryByText("demo-snapshot-1")).not.toBeInTheDocument();
});

it("opens Agent research by default and preserves the existing research record tab", async () => {
  const user = userEvent.setup();
  render(<ApiProvider client={client}><ResearchPage /></ApiProvider>);

  const agentTab = await screen.findByRole("tab", { name: "Agent 研究" });
  expect(agentTab).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("heading", { name: "先在影子里证明，再进入真实决策。" })).toBeInTheDocument();
  expect(screen.queryByText("信号日志")).not.toBeInTheDocument();

  await user.click(screen.getByRole("tab", { name: "研究记录" }));
  expect(await screen.findByText("信号日志")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "先在影子里证明，再进入真实决策。" })).not.toBeInTheDocument();
});

it("creates a durable LIVE Agent run and approves the frozen context", async () => {
  const user = userEvent.setup();
  const run = {
    id: "quant-run-1",
    mode: "live" as const,
    question: "Improve holdout quality without increasing drawdown.",
    max_rounds: 8,
    include_trading_reports: true,
    state: "awaiting_approval" as const,
    current_node: "approval",
    completed_rounds: 0,
    campaign_id: null,
    stop_reason: null,
    context: {
      id: "context-1",
      checksum: "context-checksum",
      mode: "live" as const,
      snapshot_id: "live-snapshot-1",
      strategy_id: "price-baseline-v2",
      latest_session: "2026-08-13",
    },
    error: null,
    report: null,
    created_at: "2026-08-14T01:00:00Z",
    updated_at: "2026-08-14T01:01:00Z",
  };
  const agentClient = {
    ...client,
    createQuantResearchRun: vi.fn(async () => ({ run_id: "quant-run-1", state: "running" as const })),
    quantResearchRun: vi.fn(async () => run),
    quantResearchTimeline: vi.fn(async () => ({ items: [] })),
    quantResearchRuns: vi.fn(async () => ({ items: [], next_cursor: null })),
    approveQuantResearchRun: vi.fn(async () => ({ run_id: "quant-run-1", state: "running" as const })),
  } as unknown as ApiClient;
  render(<ApiProvider client={agentClient}><ResearchPage /></ApiProvider>);

  await user.click(await screen.findByRole("button", { name: "开始真实 Agent 研究" }));
  await waitFor(() => expect(agentClient.createQuantResearchRun).toHaveBeenCalledWith({
    question: expect.stringContaining("样本外"),
    max_rounds: 8,
    include_trading_reports: true,
  }));
  await waitFor(() => expect(screen.getAllByText("等待人工批准")).not.toHaveLength(0));
  await user.click(screen.getByRole("button", { name: "批准进入 AutoQuant 实验" }));
  await waitFor(() => expect(agentClient.approveQuantResearchRun).toHaveBeenCalledWith(
    "quant-run-1",
    true,
    "Approved from the research observatory.",
  ));
});

it("uses only the evidence-matching backtest equity in the observatory", async () => {
  const mismatchedClient = {
    ...client,
    backtests: async () => ({
      items: [
        { ...(await client.backtests()).items[0], id: "backtest-stale", snapshot_id: "live-snapshot-stale", created_at: "2026-08-14T00:00:00Z" },
        ...(await client.backtests()).items,
      ],
    }),
    backtestEquity: vi.fn(async (id: string) => ({
      points: id === "backtest-1" ? (await client.backtestEquity(id)).points : [],
    })),
  } as unknown as ApiClient;
  render(<ApiProvider client={mismatchedClient}><ResearchPage /></ApiProvider>);

  await screen.findByText("price-baseline-v2");
  expect(mismatchedClient.backtestEquity).toHaveBeenCalledWith("backtest-1", expect.any(AbortSignal));
  expect(mismatchedClient.backtestEquity).not.toHaveBeenCalledWith("backtest-stale", expect.anything());
});
