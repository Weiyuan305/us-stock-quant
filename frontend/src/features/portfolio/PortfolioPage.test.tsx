import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ApiProvider } from "../../app/ApiProvider";
import type { ApiClient } from "../../api/client";
import type { RealtimeQuote } from "../../api/contracts";
import { deriveRealtimePortfolio, PortfolioPage } from "./PortfolioPage";

const analysis = {
  portfolio_id: "portfolio-1",
  cash_balance_usd: 1000,
  session: "2026-08-05",
  positions: [
    { ticker: "AAPL", shares: 12, cost_basis: 188.5, reference_price: 220 },
    { ticker: "MSFT", shares: 5, cost_basis: 300, reference_price: 410 },
  ],
  weights: { AAPL: 0.62, MSFT: 0.38 },
  volatility: 0.21,
  beta: 1.08,
  maximum_drawdown: 0.18,
  position_concentration: 0.62,
  sector_weights: { Technology: 1 },
  correlation: { AAPL: { AAPL: 1, MSFT: 0.71 }, MSFT: { AAPL: 0.71, MSFT: 1 } },
  risk_contributions: { AAPL: 0.67, MSFT: 0.33 },
  turnover: 0.44,
  actions: [
    { ticker: "AAPL", action: "retain", reason: "仍在保留区间" },
    { ticker: "NVDA", action: "add", reason: "进入目标组合" },
  ],
  target_positions: [{ ticker: "NVDA", sector: "Technology", weight: 0.05, action: "add", rank: 1, score: 92 }],
  cash_weight: 0.1,
};

it("imports editable positions and explains portfolio risk without trading controls", async () => {
  const user = userEvent.setup();
  let imported: unknown;
  const client = {
    defaultPortfolio: async () => ({ portfolio: null }),
    importPortfolio: async (input: unknown) => {
      imported = input;
      return { id: "portfolio-1", name: "我的组合", mode: "demo", invalid_tickers: [] };
    },
    portfolioAnalysis: async () => analysis,
    providerStatus: async () => ({ usage_tier: "personal_research", generated_at: "now", providers: [{ provider: "alpaca", role: "realtime_quotes", configured: false, state: "unconfigured", last_success_at: null, message: null, usage: {} }] }),
    quotes: async () => ({ quotes: [], generated_at: "now" }),
    alerts: async () => ({ alerts: [] }),
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><PortfolioPage /></ApiProvider>);

  await user.type(await screen.findByLabelText("第 1 行股票代码"), "AAPL");
  await user.type(screen.getByLabelText("第 1 行持有数量"), "12");
  await user.type(screen.getByLabelText("第 1 行平均成本"), "188.5");
  await user.click(screen.getByRole("button", { name: "保存并分析" }));

  expect(await screen.findByText("风险总览")).toBeInTheDocument();
  expect(imported).toEqual({
    name: "我的组合",
    cash_balance_usd: null,
    positions: [{ ticker: "AAPL", shares: 12, cost_basis: 188.5 }],
  });
  for (const label of ["风险总览", "盘中估值", "持仓与行业暴露", "相关性矩阵", "风险贡献", "建议动作", "预计换手"]) {
    expect(screen.getByText(label)).toBeInTheDocument();
  }
  expect(screen.getByText(/集中度偏高/)).toBeInTheDocument();
  expect(screen.getByText("持仓市值")).toBeInTheDocument();
  expect(screen.getByText("可用现金")).toBeInTheDocument();
  expect(screen.getByText("账户总资产")).toBeInTheDocument();
  expect(screen.getByText("$4,690.00")).toBeInTheDocument();
  expect(screen.getByText("$1,000.00")).toBeInTheDocument();
  expect(screen.getByText("$5,690.00")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /交易|下单|买入|卖出/ })).not.toBeInTheDocument();
});

it("saves an external holding, shows its real sync stage, and unlocks editing", async () => {
  const user = userEvent.setup();
  let analysisCalls = 0;
  const client = {
    defaultPortfolio: async () => ({ portfolio: null }),
    importPortfolio: async () => ({
      id: "portfolio-intc",
      name: "我的组合",
      mode: "live",
      cash_balance_usd: null,
      invalid_tickers: [],
      sync_run_id: "run-intc",
      sync_state: "queued",
      position_statuses: [
        { ticker: "INTC", sync_state: "queued", analysis_origin: "holding_overlay" },
      ],
    }),
    holdingSync: async () => ({
      portfolio_id: "portfolio-intc",
      run_id: "run-intc",
      state: "running",
      items: [
        {
          ticker: "INTC",
          stage: "validating",
          state: "running",
          sources: {},
          data_as_of: null,
          last_success_at: null,
          error: null,
        },
      ],
    }),
    retryHoldingSync: async () => ({ run_id: "run-intc", state: "queued" }),
    portfolioAnalysis: async () => {
      analysisCalls += 1;
      return new Promise(() => undefined);
    },
    providerStatus: async () => ({ usage_tier: "personal_research", generated_at: "now", providers: [] }),
    quotes: async () => ({ quotes: [], generated_at: "now" }),
    alerts: async () => ({ alerts: [] }),
  } as unknown as ApiClient;
  render(<ApiProvider client={client}><PortfolioPage /></ApiProvider>);

  await user.type(await screen.findByLabelText("第 1 行股票代码"), "INTC");
  await user.type(screen.getByLabelText("第 1 行持有数量"), "10");
  await user.click(screen.getByRole("button", { name: "保存并分析" }));

  expect(await screen.findByText("验证代码")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "保存并分析" })).toBeEnabled();
  expect(analysisCalls).toBe(0);
});

it("labels an ineligible external holding for review without a zero-dollar exit", async () => {
  const reviewAnalysis = {
    ...analysis,
    positions: [
      {
        ticker: "INTC",
        shares: 10,
        cost_basis: 22,
        reference_price: 24,
        sector: "Technology",
        analysis_origin: "holding_overlay",
        sync_state: "partial",
        factor_evidence: { factor_coverage: 0.5, shadow_rank: null },
        data_coverage: {
          sessions: 253,
          first_session: "2025-08-13",
          last_session: "2026-08-13",
        },
      },
    ],
    weights: { INTC: 1 },
    actions: [{ ticker: "INTC", action: "review", reason: "factor coverage is limited" }],
    unavailable_positions: [],
  };
  const client = {
    defaultPortfolio: async () => ({
      portfolio: {
        id: "portfolio-intc",
        name: "我的组合",
        mode: "live",
        cash_balance_usd: null,
        positions: [{ ticker: "INTC", shares: 10, cost_basis: 22 }],
      },
    }),
    portfolioAnalysis: async () => reviewAnalysis,
    holdingSync: async () => ({
      portfolio_id: "portfolio-intc",
      run_id: "run-intc",
      state: "partial",
      items: [],
    }),
    providerStatus: async () => ({ usage_tier: "personal_research", generated_at: "now", providers: [] }),
    quotes: async () => ({ quotes: [], generated_at: "now" }),
    alerts: async () => ({ alerts: [] }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><PortfolioPage /></ApiProvider>);

  expect(await screen.findByText("专项复核")).toBeInTheDocument();
  expect(screen.getByText("持仓专项分析")).toBeInTheDocument();
  expect(screen.queryByText(/目标 \$0|建议清仓/)).not.toBeInTheDocument();
});

const closedQuote: RealtimeQuote = {
  ticker: "AAPL",
  price: 308.26,
  bid: null,
  ask: null,
  last_size: null,
  market_timestamp: "2026-08-10T20:00:00Z",
  received_at: "2026-08-11T03:37:42Z",
  provider: "twelve-data",
  feed: "rest-quote",
  latency_state: "stale",
  market_session: "closed",
};

it("uses a newer closed-session quote instead of an older daily reference", () => {
  const result = deriveRealtimePortfolio(
    [{ ticker: "AAPL", shares: 1, cost_basis: 333.37, reference_price: 313.33 }],
    { AAPL: closedQuote },
    { AAPL: 1 },
    "2026-08-07",
  );

  expect(result.rows[0]).toMatchObject({
    price: 308.26,
    marketValue: 308.26,
    source: "latest-close",
  });
});

it("shows the latest closed quote and its real provider on the portfolio page", async () => {
  const liveAnalysis = {
    ...analysis,
    session: "2026-08-07",
    positions: [
      { ticker: "AAPL", shares: 1, cost_basis: 333.37, reference_price: 313.33 },
    ],
    weights: { AAPL: 1 },
  };
  const client = {
    defaultPortfolio: async () => ({
      portfolio: {
        id: "portfolio-1",
        name: "我的组合",
        mode: "demo",
        cash_balance_usd: 250.25,
        positions: [{ ticker: "AAPL", shares: 1, cost_basis: 333.37 }],
      },
    }),
    portfolioAnalysis: async () => liveAnalysis,
    providerStatus: async () => ({
      usage_tier: "personal_research",
      generated_at: "now",
      providers: [{
        provider: "alpaca",
        role: "realtime_quotes",
        configured: false,
        state: "unconfigured",
        last_success_at: null,
        message: null,
        usage: {},
      }],
    }),
    quotes: async () => ({ quotes: [closedQuote], generated_at: "now" }),
    alerts: async () => ({ alerts: [] }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><PortfolioPage /></ApiProvider>);

  expect((await screen.findAllByText("$308.26"))).toHaveLength(2);
  expect(screen.getByLabelText("可用美元现金（USD）")).toHaveValue("250.25");
  expect(screen.getByText("最新收盘 · Twelve Data")).toBeInTheDocument();
  expect(screen.getByText(/估值来源：最新收盘 1\/1/)).toBeInTheDocument();
  expect(screen.queryByText(/报价缺失或已过期/)).not.toBeInTheDocument();
});
