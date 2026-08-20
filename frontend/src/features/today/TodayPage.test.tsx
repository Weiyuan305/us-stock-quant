import { fireEvent, render, screen } from "@testing-library/react";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import type { TodayDecision } from "../../api/contracts";
import { TodayPage } from "./TodayPage";

const screening = {
  id: "s1",
  snapshot_id: "live-1",
  mode: "live" as const,
  session: "2026-08-12",
  strategy: "current-multifactor-v1",
  eligible_count: 59,
  excluded_count: 1,
  created_at: "2026-08-13T00:00:00Z",
  rows: [
    {
      ticker: "JNJ",
      sector: "Healthcare",
      reference_price: 150,
      eligible: true,
      rank: 1,
      status: "candidate" as const,
      total_score: 75,
      momentum_score: 68,
      quality_score: 74,
      value_score: 77,
      risk_score: 82,
      factor_coverage: 1,
      positive_drivers: ["风险 82", "估值 77"],
      risk_driver: "动量 68",
      exclusion_reasons: [],
    },
  ],
};

const decision: TodayDecision = {
  snapshot_id: "live-1",
  strategy_version_id: "strategy-1",
  mode: "live" as const,
  session: "2026-08-12",
  generated_at: "2026-08-13T00:00:00Z",
  status: {
    snapshot_id: "live-1",
    mode: "live" as const,
    state: "fresh" as const,
    latest_session: "2026-08-12",
    created_at: "2026-08-13T00:00:00Z",
    provider: "multi-source-free",
    symbol_count: 60,
    partial_count: 0,
    exclusions: [],
    can_generate: true,
  },
  market: {
    snapshot_id: "live-1",
    session: "2026-08-12",
    regime: {
      score: 76,
      label: "risk_on" as const,
      components: {},
      explanations: {},
      ten_year_yield: 4.1,
    },
    indices: { SPY: 632, QQQ: 571, VIX: 16.2, TNX: 4.1 },
    breadth: 0.68,
  },
  screening,
  portfolio: {
    id: "portfolio-1",
    name: "我的组合",
    mode: "live" as const,
    cash_balance_usd: null,
    positions: [
      { ticker: "AAPL", shares: 1, cost_basis: 333.37 },
      { ticker: "AMZN", shares: 1, cost_basis: 247.54 },
    ],
  },
  portfolio_summary: {
    position_count: 2,
    volatility: 0.18,
    beta: 1.12,
    maximum_drawdown: 0.13,
    position_concentration: 0.55,
    turnover: 0.4,
    cash_weight: 0,
  },
  rebalance: {
    portfolio_value: 569.53,
    holdings_value: 569.53,
    cash_balance_usd: null,
    cash_used_for_planning: 0,
    account_value: 569.53,
    target_cash_value: 512.577,
    projected_cash_after: 512.57,
    balance_basis: "holdings_only" as const,
    price_session: "2026-08-12",
    price_basis: "latest_adjusted_close" as const,
    fractional_shares: true,
    weight_tolerance: 0.005,
    target_position_count: 20,
    target_position_weight: 0.05,
    sector_position_limit: 5,
    recommended_buy_value: 28.48,
    recommended_sell_value: 541.05,
  },
  actions: [
    {
      ticker: "AMZN",
      action: "exit" as const,
      side: "sell" as const,
      reason: "未进入目标组合，复核退出。",
      rank: 41,
      score: 48.3,
      current_holding: true,
      sector: "Consumer Discretionary",
      current_shares: 1,
      target_shares: 0,
      share_delta: -1,
      current_price: 267.28,
      current_value: 267.28,
      target_value: 0,
      dollar_delta: -267.28,
      current_weight: 0.4693,
      target_weight: 0,
      weight_delta: -0.4693,
      cost_basis: 247.54,
      unrealized_return: 0.0797,
      risk_share: 0.3889,
      positive_drivers: ["动量 59", "估值 51"],
      risk_driver: "风险 24",
    },
    {
      ticker: "AAPL",
      action: "reduce" as const,
      side: "sell" as const,
      reason: "当前权重高于模型目标，研究降低仓位。",
      rank: 2,
      score: 71.2,
      current_holding: true,
      sector: "Information Technology",
      current_shares: 1,
      target_shares: 0.0942,
      share_delta: -0.9058,
      current_price: 302.25,
      current_value: 302.25,
      target_value: 28.48,
      dollar_delta: -273.77,
      current_weight: 0.5307,
      target_weight: 0.05,
      weight_delta: -0.4807,
      cost_basis: 333.37,
      unrealized_return: -0.0934,
      risk_share: 0.6111,
      positive_drivers: ["动量 79", "质量 78"],
      risk_driver: "风险 58",
    },
    {
      ticker: "JNJ",
      action: "initiate" as const,
      side: "buy" as const,
      reason: "进入目标组合，研究建立仓位。",
      rank: 1,
      score: 75,
      current_holding: false,
      sector: "Healthcare",
      current_shares: 0,
      target_shares: 0.1899,
      share_delta: 0.1899,
      current_price: 150,
      current_value: 0,
      target_value: 28.48,
      dollar_delta: 28.48,
      current_weight: 0,
      target_weight: 0.05,
      weight_delta: 0.05,
      cost_basis: null,
      unrealized_return: null,
      risk_share: null,
      positive_drivers: ["风险 82", "估值 77"],
      risk_driver: "动量 68",
    },
  ],
};

function makeClient(payload: TodayDecision = decision): ApiClient {
  return {
    todayDecision: async () => payload,
    capitalReadiness: async () => null,
    providerStatus: async () => ({
      usage_tier: "personal_research",
      generated_at: "now",
      providers: [
        {
          provider: "alpaca",
          role: "realtime_quotes",
          configured: false,
          state: "unconfigured",
          last_success_at: null,
          message: null,
          usage: {},
        },
      ],
    }),
    quotes: async () => ({ quotes: [], generated_at: "now" }),
    alerts: async () => ({ alerts: [] }),
  } as unknown as ApiClient;
}

it("renders real personalized actions in decision priority order", async () => {
  render(<ApiProvider client={makeClient()}><TodayPage /></ApiProvider>);

  await screen.findByText("市场环境");
  expect(await screen.findByRole("region", { name: "资本参考边界" })).toHaveTextContent(
    "尚未达到资本参考就绪",
  );
  const content = document.body.textContent ?? "";
  const labels = [
    "数据已就绪",
    "市场环境",
    "今日动作",
    "优先候选",
    "实时监控",
    "组合风险",
    "最近研究",
  ];
  for (const label of labels) expect(content).toContain(label);
  for (let index = 1; index < labels.length; index += 1) {
    expect(content.indexOf(labels[index - 1])).toBeLessThan(content.indexOf(labels[index]));
  }
  expect(screen.getByText("AMZN")).toBeInTheDocument();
  expect(screen.getByText("退出持仓")).toBeInTheDocument();
  expect(screen.getByText("降低仓位")).toBeInTheDocument();
  expect(screen.getByText("新建仓位")).toBeInTheDocument();
  expect(content.indexOf("AMZN")).toBeLessThan(content.indexOf("AAPL"));
  expect(screen.getByText("卖出 1 股")).toBeInTheDocument();
  expect(screen.getByText("卖出 0.9058 股")).toBeInTheDocument();
  expect(screen.getByText("买入 0.1899 股")).toBeInTheDocument();
  expect(screen.getByText("$267.28")).toBeInTheDocument();
  expect(screen.getByText("$273.77")).toBeInTheDocument();
  expect(screen.getAllByText("$28.48").length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText("53.1% → 5.0%")).toBeInTheDocument();
  expect(screen.getByText("浮亏 9.3%")).toBeInTheDocument();
  expect(screen.getByText("风险贡献 61.1%")).toBeInTheDocument();
  expect(screen.getByText(/20 只等权/)).toBeInTheDocument();
  expect(screen.getByText(/按碎股计算/)).toBeInTheDocument();
  expect(screen.getByText(/误差不超过 0.5 个百分点不调整/)).toBeInTheDocument();
  expect(screen.getByText(/基于 2026-08-12/)).toBeInTheDocument();
  expect(screen.getByLabelText("调仓计算摘要")).toHaveTextContent("账户总资产$569.53");
  expect(screen.getByLabelText("调仓计算摘要")).toHaveTextContent("持仓市值$569.53");
  expect(screen.getByLabelText("调仓计算摘要")).toHaveTextContent("可用现金未填写");
  expect(screen.getByLabelText("调仓计算摘要")).toHaveTextContent("调仓后预计现金$512.57");
  expect(screen.getByText(/现金未填写，当前按持仓市值计算/)).toBeInTheDocument();
  expect(screen.queryByText("关注前 20 名候选")).not.toBeInTheDocument();
  expect(screen.getByText(/集中度 55%/)).toBeInTheDocument();
  expect(screen.getByText(/Beta 1.12/)).toBeInTheDocument();
});

it("shows the provided cash and account-value funding basis", async () => {
  const withCash: TodayDecision = {
    ...decision,
    portfolio: { ...decision.portfolio!, cash_balance_usd: 430.47 },
    rebalance: {
      ...decision.rebalance!,
      cash_balance_usd: 430.47,
      cash_used_for_planning: 430.47,
      account_value: 1000,
      target_cash_value: 900,
      projected_cash_after: 900,
      balance_basis: "provided_cash",
      recommended_buy_value: 50,
      recommended_sell_value: 519.53,
    },
  };

  render(<ApiProvider client={makeClient(withCash)}><TodayPage /></ApiProvider>);

  const summary = await screen.findByLabelText("调仓计算摘要");
  expect(summary).toHaveTextContent("账户总资产$1,000.00");
  expect(summary).toHaveTextContent("持仓市值$569.53");
  expect(summary).toHaveTextContent("可用现金$430.47");
  expect(summary).toHaveTextContent("建议卖出$519.53");
  expect(summary).toHaveTextContent("建议买入$50.00");
  expect(summary).toHaveTextContent("调仓后预计现金$900.00");
  expect(screen.getByText(/已计入你填写的可用现金/)).toBeInTheDocument();
});

it("distinguishes an explicit zero cash balance from an omitted balance", async () => {
  const withZeroCash: TodayDecision = {
    ...decision,
    portfolio: { ...decision.portfolio!, cash_balance_usd: 0 },
    rebalance: {
      ...decision.rebalance!,
      cash_balance_usd: 0,
      balance_basis: "provided_cash",
    },
  };

  render(<ApiProvider client={makeClient(withZeroCash)}><TodayPage /></ApiProvider>);

  const summary = await screen.findByLabelText("调仓计算摘要");
  expect(summary).toHaveTextContent("可用现金$0.00");
  expect(summary).not.toHaveTextContent("可用现金未填写");
  expect(screen.getByText(/已计入你填写的可用现金/)).toBeInTheDocument();
});

it("shows an honest import state instead of fake actions without a portfolio", async () => {
  const withoutPortfolio = {
    ...decision,
    portfolio: null,
    portfolio_summary: null,
    actions: [],
  };

  render(<ApiProvider client={makeClient(withoutPortfolio)}><TodayPage /></ApiProvider>);

  expect(await screen.findByText("尚未导入真实持仓")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "导入我的持仓" })).toHaveAttribute(
    "href",
    "/portfolio",
  );
  expect(screen.queryByText("关注前 20 名候选")).not.toBeInTheDocument();
});

it("shows every current holding and lets the user expand the complete rebalance list", async () => {
  const initiate = decision.actions.find((item) => item.action === "initiate")!;
  const withMoreCandidates: TodayDecision = {
    ...decision,
    actions: [
      ...decision.actions,
      { ...initiate, ticker: "UNH", rank: 3 },
      { ...initiate, ticker: "CSCO", rank: 4 },
    ],
  };

  render(<ApiProvider client={makeClient(withMoreCandidates)}><TodayPage /></ApiProvider>);

  expect(await screen.findByText("AMZN")).toBeInTheDocument();
  expect(screen.getByText("AAPL")).toBeInTheDocument();
  expect(screen.getAllByText("JNJ").length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText("UNH")).toBeInTheDocument();
  expect(screen.queryByText("CSCO")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "查看完整调仓清单（另有 1 项）" }));

  expect(screen.getByText("CSCO")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "收起新增候选" })).toBeInTheDocument();
});

it("labels an eligible external holding and shows its exact target evidence", async () => {
  const overlay = {
    ...decision.actions[1],
    ticker: "INTC",
    action: "increase",
    side: "buy",
    analysis_origin: "holding_overlay",
    data_status: "ready",
    factor_coverage: 0.8,
    shadow_score: 68.4,
    shadow_rank: 24,
    reason_codes: [],
    reference_session: "2026-08-12",
    news_evidence: [],
    news_evidence_state: "available",
    target_weight: 0.05,
  } as const;
  const payload = {
    ...decision,
    actions: [overlay],
  } as unknown as TodayDecision;

  render(<ApiProvider client={makeClient(payload)}><TodayPage /></ApiProvider>);

  expect(await screen.findByText("持仓专项分析")).toBeInTheDocument();
  expect(screen.getByText("目标权重 5.0%")).toBeInTheDocument();
  expect(screen.getByText(/专项排名 #24/)).toBeInTheDocument();
  expect(screen.getByText(/数据截至 2026-08-12/)).toBeInTheDocument();
});

it("shows an external review without fabricating a sell amount or zero target", async () => {
  const review = {
    ...decision.actions[1],
    ticker: "INTC",
    action: "review",
    side: "hold",
    reason: "证据不足或未进入组合约束，保留当前仓位并建议专项复核。",
    analysis_origin: "holding_overlay",
    data_status: "partial",
    factor_coverage: 0.6,
    shadow_score: null,
    shadow_rank: null,
    reason_codes: ["low_factor_coverage"],
    reference_session: "2026-08-12",
    news_evidence: [],
    news_evidence_state: "unavailable",
    target_shares: null,
    share_delta: null,
    target_value: null,
    dollar_delta: null,
    target_weight: null,
    weight_delta: null,
  } as const;
  const payload = {
    ...decision,
    actions: [review],
  } as unknown as TodayDecision;

  render(<ApiProvider client={makeClient(payload)}><TodayPage /></ApiProvider>);

  expect(await screen.findByText("专项复核")).toBeInTheDocument();
  expect(screen.getByText("因子覆盖 60.0% · 专项排名待定")).toBeInTheDocument();
  expect(screen.getByText("新闻证据暂不可用")).toBeInTheDocument();
  expect(screen.queryByText(/卖出 \$/)).not.toBeInTheDocument();
  expect(screen.queryByText(/目标 \$0|目标 0\.0%/)).not.toBeInTheDocument();
});
