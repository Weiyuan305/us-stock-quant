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
  decision_readiness: {
    policy_version: "decision-readiness-v1", state: "manual_actionable",
    capital_state: "capital_reference_ready", reason_codes: [], missing_factor_groups: [],
    checksum: "e".repeat(64), authority: {}, created_at: "2026-08-21T00:31:00Z",
  },
  execution_plan: {
    id: "execution-plan-1", checksum: "f".repeat(64), account_id: "account-1",
    account_snapshot_id: "account-snapshot-1", execution_profile_id: "profile-1",
    price_snapshot_id: "live-1", created_at: "2026-08-21T00:31:00Z",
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
    factor_details: {
      group_scores: { momentum: 95, quality: 91, value: 72, risk: 88 },
      reason_codes: [],
    },
    evidence: {
      snapshot_id: "live-1", strategy_version_id: "strategy-1",
      capital_evidence_checksum: "c".repeat(64), news_state: "partial", ai_state: "available",
    },
    research_target_shares: 8, research_target_notional: 1_760,
    factor_availability: { momentum: true, quality: true, value: true, risk: true },
    executable_shares: 2, executable_notional: 440, executable_side: "sell",
    execution_reason_codes: [],
    risk_exit: 205, planned_max_loss: 30, risk_budget: 444, kelly_cap: 0.25,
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
    factor_details: {
      group_scores: { momentum: 95, quality: 91, value: 72, risk: 88 },
      reason_codes: [],
    },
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
  expect(screen.getByText("唯一手动执行建议 · 降低仓位")).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 2, name: "卖出 2 股 · 约 $440.00" })).toBeInTheDocument();
  expect(screen.getByText("现有 10 股 → 研究目标 8 股")).toBeInTheDocument();
  expect(screen.getByText("总览与详情共享决策 decision-live-1")).toBeInTheDocument();
  expect(screen.getByText("组合影响")).toBeInTheDocument();
  expect(screen.getByText("AI 仅解释，不参与股数计算")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "决策历史" })).toBeInTheDocument();
  const content = document.body.textContent ?? "";
  expect(content.indexOf("唯一手动执行建议")).toBeLessThan(content.indexOf("K 线与成交量"));
});

it("distinguishes unused factor families and absent optional evidence from broken data", async () => {
  const baseline = {
    ...companyDecision,
    decision_readiness: {
      ...companyDecision.decision_readiness!,
      authority: {
        ...companyDecision.decision_readiness!.authority,
        required_factor_groups: ["momentum", "risk"],
      },
    },
    price_and_factors: {
      ...companyDecision.price_and_factors,
      coverage: 1,
      factor_details: {
        group_scores: { momentum: 95, quality: null, value: null, risk: 88 },
        reason_codes: [],
      },
    },
    strategy_evidence: {
      ...companyDecision.strategy_evidence,
      capital_evidence_state: "unavailable",
    },
    ai_research_evidence: { state: "unavailable" },
  } as CompanyDecision;

  render(
    <ApiProvider client={makeClient(baseline)}>
      <StockDetailPage ticker="AAPL" decisionId="decision-live-1" />
    </ApiProvider>,
  );

  const evidence = await screen.findByRole("region", { name: "证据状态" });
  expect(evidence).toHaveTextContent("资本证据尚未建立");
  expect(evidence).toHaveTextContent("AI 投研暂无对应报告");
  expect(screen.getByText("质量").parentElement).toHaveTextContent("当前策略未启用");
  expect(screen.getByText("估值").parentElement).toHaveTextContent("当前策略未启用");
  expect(screen.getByText("动量").parentElement).toHaveTextContent("正式策略因子");
  expect(screen.getByText("风险").parentElement).toHaveTextContent("正式策略因子");
  expect(screen.getByText("所需因子覆盖")).toBeInTheDocument();
});

it("labels a reference baseline consistently instead of claiming formal strategy authority", async () => {
  const reference = {
    ...companyDecision,
    decision_readiness: {
      ...companyDecision.decision_readiness!,
      state: "research_only",
      reason_codes: ["reference_strategy_only"],
      authority: {
        ...companyDecision.decision_readiness!.authority,
        required_factor_groups: ["momentum", "risk"],
      },
    },
    execution_plan: null,
    official_decision: {
      ...companyDecision.official_decision!,
      executable_shares: null,
      executable_notional: null,
      executable_side: null,
    },
  } as CompanyDecision;

  render(
    <ApiProvider client={makeClient(reference)}>
      <StockDetailPage ticker="AAPL" decisionId="decision-live-1" />
    </ApiProvider>,
  );

  expect(await screen.findByRole("heading", { name: /Apple/ })).toBeInTheDocument();
  expect(screen.getAllByText("参考基线").length).toBeGreaterThan(0);
  expect(screen.getByText("动量").parentElement).toHaveTextContent("参考基线因子");
  expect(screen.getByText("风险").parentElement).toHaveTextContent("参考基线因子");
  expect(screen.getByText("参考基线已绑定，仅用于研究比较")).toBeInTheDocument();
  expect(document.body).not.toHaveTextContent("正式策略 已绑定");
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

it("presents a same-session closed quote without calling it expired", async () => {
  const client = {
    ...makeClient(),
    quotes: async () => ({
      generated_at: "2026-08-21T01:00:00Z",
      quotes: [{
        ticker: "AAPL", price: 219, bid: null, ask: null, last_size: null,
        market_timestamp: "2026-08-20T21:30:00Z",
        received_at: "2026-08-20T21:30:01Z", provider: "twelve-data", feed: null,
        latency_state: "stale", market_session: "closed",
      }],
    }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><StockDetailPage ticker="AAPL" /></ApiProvider>);

  expect(await screen.findByText("最近收盘")).toBeInTheDocument();
  expect(screen.getByText("Twelve Data")).toBeInTheDocument();
  expect(screen.queryByText("已过期")).not.toBeInTheDocument();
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
      rank: null,
      score: null,
      positive_drivers: ["风险 71", "动量 62"],
      risk_driver: "估值 48",
      overlay_state: "holding_overlay",
      factor_details: {
        group_scores: { momentum: 62, quality: null, value: 48, risk: 71 },
        reason_codes: ["low_factor_coverage"],
      },
      research_target_shares: null,
      research_target_notional: null,
      factor_availability: { momentum: true, quality: false, value: true, risk: true },
      executable_shares: null,
      executable_notional: null,
      executable_side: null,
      execution_reason_codes: ["factor_groups_incomplete"],
    },
    price_and_factors: {
      ...companyDecision.price_and_factors,
      price: 35.66,
      rank: null,
      score: null,
      coverage: 1,
      positive_drivers: ["风险 71", "动量 62"],
      risk_driver: "估值 48",
      factor_details: {
        group_scores: { momentum: 62, quality: null, value: 48, risk: 71 },
        reason_codes: ["low_factor_coverage"],
      },
    },
  };
  const client = {
    ...makeClient(holdingDecision),
    stock: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockBars: async () => ({ ticker: "INTC", range: "1y", bars }),
    stockFactors: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><StockDetailPage ticker="INTC" decisionId="decision-live-1" /></ApiProvider>);

  expect(await screen.findByRole("heading", { name: /Intel/ })).toBeInTheDocument();
  expect(screen.getByText("唯一研究结论 · 专项复核")).toBeInTheDocument();
  expect(screen.getByText("K 线与成交量")).toBeInTheDocument();
  expect(screen.getByText("MA20")).toBeInTheDocument();
  expect(screen.getByText("持仓扩展因子画像")).toBeInTheDocument();
  expect(screen.getAllByText(/持仓扩展相对排名.*—/).length).toBeGreaterThan(0);
  expect(screen.getAllByText("因子覆盖不足").length).toBeGreaterThan(0);
  expect(screen.getByText("质量").parentElement).toHaveTextContent("—");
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
      rank: 29,
      positive_drivers: ["质量 82", "风险 70"],
      risk_driver: "估值 45",
      overlay_state: "holding_overlay",
      factor_details: {
        group_scores: { momentum: 61.2, quality: 82.4, value: 45.1, risk: 70 },
        reason_codes: [],
      },
      research_target_shares: 2,
      research_target_notional: 80,
      factor_availability: { momentum: true, quality: true, value: true, risk: true },
      executable_shares: 8,
      executable_notional: 320,
      executable_side: "sell",
      execution_reason_codes: [],
    },
    price_and_factors: {
      ...companyDecision.price_and_factors,
      price: 40,
      rank: 29,
      score: 52.88,
      coverage: 1,
      positive_drivers: ["质量 82", "风险 70"],
      risk_driver: "估值 45",
      factor_details: {
        group_scores: { momentum: 61.2, quality: 82.4, value: 45.1, risk: 70 },
        reason_codes: [],
      },
    },
  };
  const client = {
    ...makeClient(holdingDecision),
    stock: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockBars: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockFactors: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><StockDetailPage ticker="INTC" decisionId="decision-live-1" /></ApiProvider>);

  expect(await screen.findByText("唯一手动执行建议 · 降低仓位")).toBeInTheDocument();
  expect(screen.getByText("持仓扩展通过")).toBeInTheDocument();
  expect(screen.getByText("持仓扩展相对排名 #29")).toBeInTheDocument();
  expect(screen.getByText("质量 82 · 风险 70")).toBeInTheDocument();
  expect(screen.getAllByText("估值 45").length).toBeGreaterThan(0);
  expect(screen.queryByText("持仓专项复核")).not.toBeInTheDocument();
  expect(screen.queryByText("保持专项复核，不补写风险结论。")).not.toBeInTheDocument();
});

it("labels a base-universe decision as a formal rank", async () => {
  render(<ApiProvider client={makeClient()}><StockDetailPage ticker="AAPL" decisionId="decision-live-1" /></ApiProvider>);

  expect(await screen.findByText("正式排名 #1")).toBeInTheDocument();
  expect(screen.queryByText(/持仓扩展相对排名/)).not.toBeInTheDocument();
});

it("states the immutable historical evidence boundary instead of inventing empty factors", async () => {
  const oldDecision: CompanyDecision = {
    ...companyDecision,
    official_decision: {
      ...companyDecision.official_decision!, factor_details: null,
      positive_drivers: [], risk_driver: null,
    },
    price_and_factors: {
      ...companyDecision.price_and_factors, factor_details: null,
      positive_drivers: [], risk_driver: null,
    },
  };
  const client = {
    ...makeClient(oldDecision),
    stock: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockBars: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
    stockFactors: async () => { throw new ApiError(404, "not_found", "outside screening universe"); },
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><StockDetailPage ticker="AAPL" decisionId="decision-live-1" /></ApiProvider>);

  expect((await screen.findAllByText("该历史决策未保存因子分项")).length).toBeGreaterThan(0);
  expect(screen.getByText("该记录生成时未保存因子分项；下一次实时数据快照会生成含完整证据的新决策，这里不会用新数据回填旧记录。")).toBeInTheDocument();
  expect(screen.queryByText("暂无可用正向因子")).not.toBeInTheDocument();
  expect(screen.queryByText("当前未记录单项风险驱动")).not.toBeInTheDocument();
});

it("keeps persisted decision evidence authoritative when current stock data has changed", async () => {
  const futureBar = {
    session: "2026-08-21", open: 998, high: 1_001, low: 997, close: 999,
    adjusted_close: 999, volume: 9_999,
  };
  const client = {
    ...makeClient(),
    stock: async () => ({
      ticker: "AAPL", name: "Changed current name", sector: "Changed sector",
      session: "2026-08-21", price: 999, change: 0.5, screening: factor,
    }),
    stockBars: async () => ({ ticker: "AAPL", range: "1y", bars: [...bars, futureBar] }),
    stockFactors: async () => ({ ...factor, factor_coverage: 0.1, total_score: 5, rank: 60 }),
  } as unknown as ApiClient;

  render(<ApiProvider client={client}><StockDetailPage ticker="AAPL" decisionId="decision-live-1" /></ApiProvider>);

  expect(await screen.findByRole("heading", { name: /Apple/ })).toBeInTheDocument();
  expect(screen.queryByText("Changed current name")).not.toBeInTheDocument();
  expect(screen.getByText("证据截至 2026-08-20 收盘 · 数据覆盖 75%")).toBeInTheDocument();
  expect(screen.getAllByText("$220.00").length).toBeGreaterThan(0);
  expect(screen.queryByText("$999.00")).not.toBeInTheDocument();
  expect(screen.getAllByTestId("candle")).toHaveLength(
    new Set(bars.map((bar) => bar.session)).size,
  );
  expect(screen.queryByText("2026-08-21")).not.toBeInTheDocument();
});

it("marks an old decision as historical and links the latest immutable record", async () => {
  const oldDecision: CompanyDecision = {
    ...companyDecision,
    authority: { ...companyDecision.authority!, decision_id: "decision-live-old" },
    history: [
      {
        ...companyDecision.history[0],
        decision_id: "decision-live-new",
        session: "2026-08-21",
        generated_at: "2026-08-22T00:30:00Z",
      },
      {
        ...companyDecision.history[1],
        decision_id: "decision-live-old",
        session: "2026-08-20",
      },
    ],
  };

  render(<ApiProvider client={makeClient(oldDecision)}><StockDetailPage ticker="AAPL" decisionId="decision-live-old" /></ApiProvider>);

  const latest = await screen.findByRole("link", { name: "查看 2026-08-21 最新决策" });
  expect(latest).toHaveAttribute("href", "/stocks/AAPL?decision=decision-live-new");
  expect(screen.getByText("你正在查看历史决策")).toBeInTheDocument();
  expect(screen.getByText("本次")).toBeInTheDocument();
  expect(screen.getByText("最新")).toBeInTheDocument();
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
