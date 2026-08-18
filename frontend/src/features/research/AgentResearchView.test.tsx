import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  BacktestSummary,
  QuantResearchRun,
  QuantResearchTimelineItem,
  StrategyEvidence,
} from "../../api/contracts";
import { AgentResearchView } from "./AgentResearchView";
import { buildAgentResearchModel } from "./agentResearchModel";

const evidence: StrategyEvidence = {
  strategy: "price-baseline-v2",
  mode: "live",
  status: "research_only",
  backtest_id: "backtest-current",
  snapshot_id: "live-snapshot-current",
  checks: [
    { code: "future_leakage", state: "passed", message: "月末信号未使用未来数据。" },
    { code: "cost_sensitivity", state: "passed", message: "15、30、50 bps 均已计算。" },
    { code: "holdout", state: "passed", message: "开发区间与留出区间均已生成。" },
    { code: "universe_coverage", state: "limited", message: "661 只历史证券缺少价格。" },
  ],
  limitations: ["661 只历史证券缺少价格。"],
  created_at: "2026-08-13T09:29:01Z",
};

const backtest: BacktestSummary = {
  id: "backtest-current",
  snapshot_id: "live-snapshot-current",
  mode: "live",
  strategy: "price-baseline-v2",
  parameters: { cost_bps: 15, target_size: 20 },
  metrics: {
    full: {
      cagr: 0.156866887,
      annualized_volatility: 0.174067151,
      sharpe: 0.926634847,
      maximum_drawdown: 0.276035468,
      turnover: 27.741813918,
      costs: 8739.3358,
    },
    holdout: {
      cagr: 0.155188461,
      annualized_volatility: 0.155961651,
      sharpe: 1.007585059,
      maximum_drawdown: 0.176426847,
      turnover: 27.741813918,
      costs: 8739.3358,
    },
    benchmarks: { spy: { cagr: 0.152794181, sharpe: 0.883717621, maximum_drawdown: 0.337172677 } },
  },
  checksum: "checksum-current",
  created_at: "2026-08-13T09:29:01Z",
};

const model = buildAgentResearchModel({
  evidence,
  backtests: [backtest],
  factors: [],
  equity: [
    { session: "2020-01-02", nav: 1, benchmark_nav: 1, drawdown: 0 },
    { session: "2026-08-12", nav: 2.52, benchmark_nav: 2.41, drawdown: -0.04 },
  ],
});

const awaitingRun: QuantResearchRun = {
  id: "quant-run-1",
  mode: "live",
  question: "Improve holdout quality without increasing drawdown.",
  max_rounds: 8,
  include_trading_reports: true,
  state: "awaiting_approval",
  current_node: "approval",
  completed_rounds: 0,
  campaign_id: null,
  stop_reason: null,
  context: {
    id: "context-1",
    checksum: "context-checksum",
    mode: "live",
    snapshot_id: "live-snapshot-current",
    strategy_id: "price-baseline-v2",
    latest_session: "2026-08-13",
  },
  error: null,
  report: null,
  formal_factor_version_ids: [],
  formal_evaluation_ids: [],
  formal_strategy_version_id: null,
  created_at: "2026-08-14T01:00:00Z",
  updated_at: "2026-08-14T01:01:00Z",
};

const timeline: QuantResearchTimelineItem[] = [{
  id: "timeline-1",
  sequence: 1,
  node: "freeze_context",
  state: "running",
  title: "LIVE research context frozen",
  detail: "The run is bound to one immutable market snapshot.",
  evidence: {},
  occurred_at: "2026-08-14T01:00:30Z",
}];

function viewProps() {
  return {
    model,
    question: "Improve holdout quality without increasing drawdown.",
    maxRounds: 8,
    includeTradingReports: true,
    working: null,
    error: null,
    activeRun: null,
    timeline: [],
    history: [],
    nextCursor: null,
    onQuestionChange: vi.fn(),
    onMaxRoundsChange: vi.fn(),
    onIncludeTradingReportsChange: vi.fn(),
    onStart: vi.fn(),
    onApprove: vi.fn(),
    onReject: vi.fn(),
    onResume: vi.fn(),
    onCancel: vi.fn(),
    onSelectRun: vi.fn(),
    onLoadMore: vi.fn(),
  };
}

describe("AgentResearchView", () => {
  it("shows real formal metrics and an honest missing-shadow state", () => {
    render(
      <AgentResearchView
        {...viewProps()}
      />,
    );

    expect(screen.getByRole("heading", { name: "先在影子里证明，再进入真实决策。" })).toBeInTheDocument();
    expect(screen.getByText("price-baseline-v2")).toBeInTheDocument();
    expect(screen.getByText("15.69%")).toBeInTheDocument();
    expect(screen.getByText("0.93")).toBeInTheDocument();
    expect(screen.getByText("尚无正式候选")).toBeInTheDocument();
    expect(screen.getByText("真实证据已落盘，尚未激活")).toBeInTheDocument();
    expect(screen.queryByText("supply-chain-revision-v1")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "进入晋级评审" })).toBeDisabled();
  });

  it("renders every gate without upgrading unavailable evidence", () => {
    render(
      <AgentResearchView
        {...viewProps()}
      />,
    );

    expect(screen.getByText("时间切分无泄漏")).toBeInTheDocument();
    expect(screen.getByText("行业暴露约束").closest("li")).toHaveTextContent("未提供");
    expect(screen.getByText("多重试验惩罚").closest("li")).toHaveTextContent("未提供");
    expect(screen.getByText("当前持仓冲击").closest("li")).toHaveTextContent("未提供");
    expect(screen.getAllByText("已通过")).toHaveLength(3);
  });

  it("starts a real Agent run with the bounded question and round cap", async () => {
    const user = userEvent.setup();
    const props = viewProps();
    render(
      <AgentResearchView
        {...props}
      />,
    );

    await user.selectOptions(screen.getByLabelText("最大研究轮数"), "12");
    expect(props.onMaxRoundsChange).toHaveBeenCalledWith(12);
    await user.click(screen.getByRole("button", { name: "开始真实 Agent 研究" }));
    expect(props.onStart).toHaveBeenCalledTimes(1);
  });

  it("shows the durable approval state, frozen LIVE context, and real timeline", async () => {
    const user = userEvent.setup();
    const props = viewProps();
    render(<AgentResearchView {...props} activeRun={awaitingRun} timeline={timeline} />);

    expect(screen.getByText("等待人工批准")).toBeInTheDocument();
    expect(screen.getAllByText("live-snapshot-current")).not.toHaveLength(0);
    expect(screen.getByText("LIVE research context frozen")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "批准进入 AutoQuant 实验" }));
    expect(props.onApprove).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "拒绝本次研究" }));
    expect(props.onReject).toHaveBeenCalledTimes(1);
  });

  it("shows working and safe failure states without inventing progress", () => {
    const props = viewProps();
    const { rerender } = render(
      <AgentResearchView
        {...props}
        working="create"
      />,
    );
    expect(screen.getByRole("button", { name: "正在冻结 LIVE 数据…" })).toBeDisabled();
    expect(screen.queryByText(/% 完成/)).not.toBeInTheDocument();

    rerender(
      <AgentResearchView
        {...props}
        error="真实 Agent 研究启动失败，请检查 LIVE 数据。"
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("真实 Agent 研究启动失败，请检查 LIVE 数据。");
  });

  it("renders recent durable runs and exposes load more without fake records", async () => {
    const user = userEvent.setup();
    const props = viewProps();
    render(
      <AgentResearchView
        {...props}
        activeRun={awaitingRun}
        history={[awaitingRun]}
        nextCursor="next-page"
      />,
    );

    expect(screen.getByRole("heading", { name: "投研历史" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Improve holdout quality/ }));
    expect(props.onSelectRun).toHaveBeenCalledWith("quant-run-1");
    await user.click(screen.getByRole("button", { name: "加载更多" }));
    expect(props.onLoadMore).toHaveBeenCalledTimes(1);
  });
});
