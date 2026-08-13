import { render, screen } from "@testing-library/react";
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
  actions: [
    {
      ticker: "AMZN",
      action: "review" as const,
      reason: "outside target",
      rank: 41,
      score: 48.3,
      current_holding: true,
      target_weight: null,
    },
    {
      ticker: "AAPL",
      action: "retain" as const,
      reason: "rank retained",
      rank: 2,
      score: 71.2,
      current_holding: true,
      target_weight: 0.05,
    },
    {
      ticker: "JNJ",
      action: "add" as const,
      reason: "target candidate",
      rank: 1,
      score: 75,
      current_holding: false,
      target_weight: 0.05,
    },
  ],
};

function makeClient(payload: TodayDecision = decision): ApiClient {
  return {
    todayDecision: async () => payload,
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
  expect(screen.getByText("需要复核")).toBeInTheDocument();
  expect(screen.getByText("继续保留")).toBeInTheDocument();
  expect(screen.getByText("新增候选")).toBeInTheDocument();
  expect(content.indexOf("AMZN")).toBeLessThan(content.indexOf("AAPL"));
  expect(screen.queryByText("关注前 20 名候选")).not.toBeInTheDocument();
  expect(screen.getByText(/集中度 55%/)).toBeInTheDocument();
  expect(screen.getByText(/Beta 1.12/)).toBeInTheDocument();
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
