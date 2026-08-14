import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { BacktestSummary, StrategyEvidence } from "../../api/contracts";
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

describe("AgentResearchView", () => {
  it("shows real formal metrics and an honest missing-shadow state", () => {
    render(
      <AgentResearchView
        model={model}
        maxRounds={8}
        working={false}
        preflightError={null}
        onMaxRoundsChange={vi.fn()}
        onRunPreflight={vi.fn()}
      />,
    );

    expect(screen.getByRole("heading", { name: "先在影子里证明，再进入真实决策。" })).toBeInTheDocument();
    expect(screen.getByText("price-baseline-v2")).toBeInTheDocument();
    expect(screen.getByText("15.69%")).toBeInTheDocument();
    expect(screen.getByText("0.93")).toBeInTheDocument();
    expect(screen.getByText("尚无影子候选")).toBeInTheDocument();
    expect(screen.getByText("不影响今日决策")).toBeInTheDocument();
    expect(screen.queryByText("supply-chain-revision-v1")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "进入晋级评审" })).toBeDisabled();
  });

  it("renders every gate without upgrading unavailable evidence", () => {
    render(
      <AgentResearchView
        model={model}
        maxRounds={8}
        working={false}
        preflightError={null}
        onMaxRoundsChange={vi.fn()}
        onRunPreflight={vi.fn()}
      />,
    );

    expect(screen.getByText("时间切分无泄漏")).toBeInTheDocument();
    expect(screen.getByText("行业暴露约束").closest("li")).toHaveTextContent("未提供");
    expect(screen.getByText("多重试验惩罚").closest("li")).toHaveTextContent("未提供");
    expect(screen.getByText("当前持仓冲击").closest("li")).toHaveTextContent("未提供");
    expect(screen.getAllByText("已通过")).toHaveLength(3);
  });

  it("lets the user choose the research-round cap and run the real preflight", async () => {
    const user = userEvent.setup();
    const onMaxRoundsChange = vi.fn();
    const onRunPreflight = vi.fn(async () => undefined);
    render(
      <AgentResearchView
        model={model}
        maxRounds={8}
        working={false}
        preflightError={null}
        onMaxRoundsChange={onMaxRoundsChange}
        onRunPreflight={onRunPreflight}
      />,
    );

    await user.selectOptions(screen.getByLabelText("最大研究轮数"), "12");
    expect(onMaxRoundsChange).toHaveBeenCalledWith(12);
    await user.click(screen.getByRole("button", { name: "运行研究前置检查" }));
    expect(onRunPreflight).toHaveBeenCalledTimes(1);
  });

  it("shows working and safe failure states without inventing progress", () => {
    const { rerender } = render(
      <AgentResearchView
        model={model}
        maxRounds={8}
        working
        preflightError={null}
        onMaxRoundsChange={vi.fn()}
        onRunPreflight={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "检查中…" })).toBeDisabled();
    expect(screen.queryByText(/% 完成/)).not.toBeInTheDocument();

    rerender(
      <AgentResearchView
        model={model}
        maxRounds={8}
        working={false}
        preflightError="真实研究前置检查失败，请重试。"
        onMaxRoundsChange={vi.fn()}
        onRunPreflight={vi.fn()}
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("真实研究前置检查失败，请重试。");
  });
});
