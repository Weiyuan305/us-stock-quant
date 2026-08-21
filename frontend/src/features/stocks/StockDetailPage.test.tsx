import { render, screen } from "@testing-library/react";
import { ApiProvider } from "../../app/ApiProvider";
import { ApiClient, ApiError } from "../../api/client";
import type { CompanyDecision } from "../../api/contracts";
import { StockDetailPage } from "./StockDetailPage";

const bars = Array.from({ length: 65 }, (_, index) => ({
  session: `2026-01-${String((index % 28) + 1).padStart(2, "0")}`,
  open: 100 + index, high: 103 + index, low: 99 + index, close: 102 + index,
  adjusted_close: 102 + index, volume: 1000 + index,
}));
const factor = {
  ticker: "AAPL", sector: "Technology", eligible: true, rank: 1, status: "candidate",
  total_score: 92, momentum_score: 95, quality_score: null, value_score: 72,
  risk_score: 88, factor_coverage: 0.75, positive_drivers: ["动量 95", "风险 88"],
  risk_driver: "估值 72", exclusion_reasons: [],
};
const companyDecision = {
  authority: {
    decision_id: "decision-live-1", schema_version: 2, snapshot_id: "live-1",
    strategy_version_id: "strategy-1", portfolio_id: "portfolio-1",
    portfolio_checksum: "a".repeat(64), capital_evidence_checksum: "c".repeat(64),
    mode: "live", session: "2026-08-20", generated_at: "2026-08-21T00:30:00Z",
    checksum: "d".repeat(64),
  },
  company: { ticker: "AAPL", name: "Apple", sector: "Technology", current_holding: true },
  official_decision: {
    ticker: "AAPL", company_name: "Apple", action: "reduce", side: "sell",
    reason_code: "target_rebalance", reason: "集中度超过正式策略目标，降低仓位。",
    rank: 1, score: 92, coverage: 0.75, current_holding: true, sector: "Technology",
    current_shares: 10, target_shares: 8, share_delta: -2, current_price: 220,
    current_value: 2_200, target_value: 1_760, dollar_delta: -440,
    current_weight: 0.14, target_weight: 0.1, weight_delta: -0.04, cost_basis: 180,
    unrealized_return: 0.222, risk_share: 0.17, price_session: "2026-08-20",
    price_source: "latest_adjusted_close", positive_drivers: ["盈利质量", "价格动量"],
    risk_driver: "持仓集中度偏高", overlay_state: "base",
    evidence: {
      snapshot_id: "live-1", strategy_version_id: "strategy-1",
      capital_evidence_checksum: "c".repeat(64), news_state: "partial", ai_state: "available",
    },
  },
  portfolio_impact: {
    portfolio_summary: {
      portfolio_id: "portfolio-1", position_count: 6, cash_balance_usd: 4_200,
      holdings_value: 18_000, account_value: 22_200, cash_weight: 0.189,
      volatility: 0.19, beta: 1.07, maximum_drawdown: 0.12,
      position_concentration: 0.14, turnover: 0.08,
    },
    rebalance: {
      price_session: "2026-08-20", price_basis: "latest_adjusted_close",
      fractional_shares: false, weight_tolerance: 0.005, target_position_count: 20,
      target_position_weight: 0.05, sector_position_limit: 5,
      recommended_buy_value: 600, recommended_sell_value: 440, target_cash_value: 4_360,
      projected_cash_after: 4_360, balance_basis: "provided_cash",
    },
    current_value: 2_200, target_value: 1_760, dollar_delta: -440,
    current_weight: 0.14, target_weight: 0.1,
  },
  price_and_factors: {
    session: "2026-08-20", source: "latest_adjusted_close", price: 220, rank: 1,
    score: 92, coverage: 0.75, positive_drivers: ["盈利质量", "价格动量"],
    risk_driver: "持仓集中度偏高",
  },
  strategy_evidence: {
    strategy_version_id: "strategy-1", capital_evidence_checksum: "c".repeat(64),
    capital_evidence_state: "capital_reference_ready", state: "bound",
  },
  news_evidence: { state: "partial" },
  ai_research_evidence: { state: "available" },
  history: [
    {
      decision_id: "decision-live-1", schema_version: 2, session: "2026-08-20",
      generated_at: "2026-08-21T00:30:00Z", action: "reduce",
      reason_code: "target_rebalance", target_weight: 0.1, target_shares: 8,
      dollar_delta: -440, portfolio_id: "portfolio-1",
    },
    {
      decision_id: "decision-live-0", schema_version: 2, session: "2026-08-13",
      generated_at: "2026-08-14T00:30:00Z", action: "hold",
      reason_code: "target_rebalance", target_weight: 0.14, target_shares: 10,
      dollar_delta: 0, portfolio_id: "portfolio-1",
    },
  ],
  data_health: { state: "partial", limitations: ["news_evidence_unavailable"] },
} as CompanyDecision;

function makeClient(decision: CompanyDecision = companyDecision): ApiClient {
  return {
    stock: async () => ({
      ticker: "AAPL", name: "Apple", sector: "Technology", session: "2026-08-20",
      price: 220, change: 0.012, screening: factor,
    }),
    stockBars: async () => ({ ticker: "AAPL", range: "1y", bars }),
    stockFactors: async () => factor,
    companyDecision: async () => decision,
    currentCompanyDecision: async () => decision,
    providerStatus: async () => ({
      usage_tier: "personal_research", generated_at: "now",
      providers: [{ provider: "alpaca", role: "realtime_quotes", configured: false,
        state: "unconfigured", last_success_at: null, message: null, usage: {} }],
    }),
    quotes: async () => ({ quotes: [], generated_at: "now" }),
    alerts: async () => ({ alerts: [] }),
  } as unknown as ApiClient;
}

it("shows the exact persisted official action before supporting market evidence", async () => {
  render(
    <ApiProvider client={makeClient()}>
      <StockDetailPage ticker="AAPL" decisionId="decision-live-1" />
    </ApiProvider>,
  );

  expect(await screen.findByRole("heading", { name: /Apple/ })).toBeInTheDocument();
  expect(screen.getByText("唯一正式动作 · 降低仓位")).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 2, name: "卖出 2 股 · 约 $440.00" })).toBeInTheDocument();
  expect(screen.getByText("现有 10 股 → 目标 8 股")).toBeInTheDocument();
  expect(screen.getByText("总览与详情共享决策 decision-live-1")).toBeInTheDocument();
  expect(screen.getByText("组合影响")).toBeInTheDocument();
  expect(screen.getByText("AI 仅解释，不参与股数计算")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "决策历史" })).toBeInTheDocument();
  const content = document.body.textContent ?? "";
  expect(content.indexOf("唯一正式动作")).toBeLessThan(content.indexOf("K 线与成交量"));
});

it("keeps the existing price, factor, and data-integrity evidence below the decision", async () => {
  render(<ApiProvider client={makeClient()}><StockDetailPage ticker="AAPL" /></ApiProvider>);

  expect(await screen.findByText("K 线与成交量")).toBeInTheDocument();
  expect(screen.getByText("MA20")).toBeInTheDocument();
  expect(screen.getByText("MA60")).toBeInTheDocument();
  expect(screen.getByText("因子画像")).toBeInTheDocument();
  expect(screen.getByText("质量").parentElement).toHaveTextContent("—");
  expect(screen.getByText("数据质量")).toBeInTheDocument();
});

it("strictly decodes and renders review history with no fabricated target", async () => {
  const payload: CompanyDecision = {
    ...companyDecision,
    history: [{
      ...companyDecision.history[0],
      action: "review",
      reason_code: "holding_review",
      target_weight: null,
      target_shares: null,
      dollar_delta: null,
    }],
  };
  const fetcher = async () => new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
  const client = new ApiClient("", fetcher);

  await expect(client.companyDecision("decision-live-1", "AAPL")).resolves.toMatchObject({
    history: [{ action: "review", target_weight: null, target_shares: null }],
  });

  render(<ApiProvider client={makeClient(payload)}><StockDetailPage ticker="AAPL" decisionId="decision-live-1" /></ApiProvider>);
  expect(await screen.findByText("目标权重 待定")).toBeInTheDocument();
});

it("keeps a portfolio-only company decision usable outside the screening universe", async () => {
  const holdingDecision: CompanyDecision = {
    ...companyDecision,
    company: { ticker: "INTC", name: "Intel", sector: "Technology", current_holding: true },
    official_decision: {
      ...companyDecision.official_decision!,
      ticker: "INTC",
      company_name: "Intel",
      action: "review",
      side: "hold",
      reason_code: "holding_review",
      target_shares: null,
      share_delta: null,
      target_value: null,
      dollar_delta: null,
      target_weight: null,
      weight_delta: null,
    },
    price_and_factors: {
      ...companyDecision.price_and_factors,
      price: 35.66,
      rank: 29,
      score: 52.88,
      coverage: 1,
    },
  };
  const client = {
    ...makeClient(holdingDecision),
    stock: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockBars: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockFactors: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><StockDetailPage ticker="INTC" decisionId="decision-live-1" /></ApiProvider>);

  expect(await screen.findByRole("heading", { name: /Intel/ })).toBeInTheDocument();
  expect(screen.getByText("唯一正式动作 · 专项复核")).toBeInTheDocument();
  expect(screen.getByText("价格历史暂不可用")).toBeInTheDocument();
  expect(screen.getByText("因子明细暂不可用")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "暂时无法完成" })).not.toBeInTheDocument();
});

it("does not relabel an eligible portfolio-only action as pending review", async () => {
  const holdingDecision: CompanyDecision = {
    ...companyDecision,
    company: { ticker: "INTC", name: "Intel", sector: "Technology", current_holding: true },
    official_decision: {
      ...companyDecision.official_decision!,
      ticker: "INTC",
      company_name: "Intel",
      action: "reduce",
      side: "sell",
      reason_code: "target_rebalance",
      current_shares: 10,
      target_shares: 2,
      share_delta: -8,
      current_value: 400,
      target_value: 80,
      dollar_delta: -320,
      current_weight: 0.25,
      target_weight: 0.05,
      weight_delta: -0.2,
      risk_driver: null,
    },
    price_and_factors: {
      ...companyDecision.price_and_factors,
      price: 40,
      rank: 29,
      score: 52.88,
      coverage: 1,
      risk_driver: null,
    },
  };
  const client = {
    ...makeClient(holdingDecision),
    stock: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockBars: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockFactors: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><StockDetailPage ticker="INTC" decisionId="decision-live-1" /></ApiProvider>);

  expect(await screen.findByText("唯一正式动作 · 降低仓位")).toBeInTheDocument();
  expect(screen.getByText("持仓扩展通过")).toBeInTheDocument();
  expect(screen.getByText("当前无额外风险项，不改变上方正式动作。")).toBeInTheDocument();
  expect(screen.queryByText("持仓专项复核")).not.toBeInTheDocument();
  expect(screen.queryByText("保持专项复核，不补写风险结论。")).not.toBeInTheDocument();
});

it("does not disguise a supplemental server failure as an outside-universe boundary", async () => {
  const client = {
    ...makeClient(),
    stock: async () => { throw new ApiError(503, "service_unavailable", "price service failed"); },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><StockDetailPage ticker="AAPL" decisionId="decision-live-1" /></ApiProvider>);

  expect(await screen.findByRole("heading", { name: "暂时无法完成" })).toBeInTheDocument();
  expect(screen.getByText("price service failed")).toBeInTheDocument();
  expect(screen.queryByText("价格历史暂不可用")).not.toBeInTheDocument();
});

it("shows a truthful no-action state when no current personalized decision is valid", async () => {
  const unavailable: CompanyDecision = {
    ...companyDecision,
    authority: null,
    official_decision: null,
    portfolio_impact: null,
    strategy_evidence: {
      strategy_version_id: null, capital_evidence_checksum: null,
      capital_evidence_state: "unavailable", state: "unavailable",
    },
    history: [],
    data_health: { state: "decision_unavailable", limitations: ["current_personalized_decision_unavailable"] },
  };
  render(<ApiProvider client={makeClient(unavailable)}><StockDetailPage ticker="AAPL" /></ApiProvider>);

  expect(await screen.findByText("当前没有有效的个人正式动作")).toBeInTheDocument();
  expect(screen.queryByText(/买入 \d+ 股|卖出 \d+ 股/)).not.toBeInTheDocument();
});
