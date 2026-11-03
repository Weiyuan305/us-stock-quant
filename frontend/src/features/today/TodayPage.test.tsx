import { fireEvent, render, screen } from "@testing-library/react";
import { ApiProvider } from "../../app/ApiProvider";
import { ApiClient } from "../../api/client";
import type { TodayDecision } from "../../api/contracts";
import { TodayPage } from "./TodayPage";

const actionEvidence = {
  snapshot_id: "live-1",
  strategy_version_id: "strategy-1",
  capital_evidence_checksum: "c".repeat(64),
  news_state: "partial" as const,
  ai_state: "available" as const,
};

function action(
  ticker: string,
  kind: "exit" | "reduce" | "review" | "increase" | "initiate" | "hold",
  overrides: Record<string, unknown> = {},
) {
  const buy = kind === "increase" || kind === "initiate";
  const hold = kind === "review" || kind === "hold";
  return {
    ticker,
    company_name: ticker === "AAPL" ? "Apple" : ticker === "INTC" ? "Intel" : "Nvidia",
    action: kind,
    side: hold ? "hold" : buy ? "buy" : "sell",
    reason_code: kind === "review" ? "holding_review" : "target_rebalance",
    reason: kind === "review" ? "正式证据不足，保持当前仓位并复核。" : "正式策略与组合约束要求调整仓位。",
    rank: ticker === "NVDA" ? 3 : ticker === "AAPL" ? 12 : null,
    score: ticker === "NVDA" ? 82 : ticker === "AAPL" ? 68 : null,
    coverage: ticker === "INTC" ? 0.6 : 1,
    current_holding: kind !== "initiate",
    sector: "Technology",
    current_shares: kind === "initiate" ? 0 : 5,
    target_shares: hold ? null : buy ? 8 : 3,
    share_delta: hold ? null : buy ? 3 : -2,
    current_price: 200,
    current_value: kind === "initiate" ? 0 : 1_000,
    target_value: hold ? null : buy ? 1_600 : 600,
    dollar_delta: hold ? null : buy ? 600 : -400,
    current_weight: kind === "initiate" ? 0 : 0.1,
    target_weight: hold ? null : buy ? 0.16 : 0.06,
    weight_delta: hold ? null : buy ? 0.06 : -0.04,
    cost_basis: kind === "initiate" ? null : 180,
    unrealized_return: kind === "initiate" ? null : 0.111,
    risk_share: kind === "initiate" ? null : 0.12,
    price_session: "2026-08-20",
    price_source: "latest_adjusted_close" as const,
    positive_drivers: ["盈利质量", "价格动量"],
    risk_driver: "财报风险窗",
    overlay_state: kind === "review" ? "holding_overlay" : "base",
    evidence: actionEvidence,
    research_target_shares: hold ? (kind === "hold" ? 4 : null) : buy ? 8 : 3,
    research_target_notional: hold ? null : buy ? 1_600 : 600,
    factor_availability: { momentum: true, quality: true, value: true, risk: true },
    executable_shares: hold ? 0 : 2,
    executable_notional: hold ? 0 : buy ? 600 : 400,
    executable_side: hold ? "hold" : buy ? "buy" : "sell",
    execution_reason_codes: [],
    ...overrides,
  };
}

const decision = {
  decision_id: "decision-live-1",
  snapshot_id: "live-1",
  strategy_version_id: "strategy-1",
  portfolio_checksum: "a".repeat(64),
  capital_evidence: { state: "capital_reference_ready", checksum: "c".repeat(64), limitations: [] },
  execution_plan_id: "execution-plan-1",
  decision_readiness: {
    policy_version: "decision-readiness-v1", state: "manual_actionable",
    capital_state: "capital_reference_ready", reason_codes: [], missing_factor_groups: [],
    checksum: "e".repeat(64), authority: {},
  },
  account_authority: {
    account_id: "account-1", ledger_snapshot_id: "ledger-1",
    account_snapshot_id: "account-snapshot-1", execution_profile_id: "profile-1",
  },
  mode: "live",
  session: "2026-08-20",
  generated_at: "2026-08-21T00:30:00Z",
  status: {
    snapshot_id: "live-1", mode: "live", state: "fresh", latest_session: "2026-08-20",
    created_at: "2026-08-21T00:00:00Z", provider: "multi-source-free", symbol_count: 60,
    providers: { prices: "twelve-data", fundamentals: "sec-edgar" },
    crosscheck_status: "passed", fundamental_coverage: 1, macro_latest_date: "2026-08-20",
    partial_count: 0, exclusions: [], can_generate: true,
  },
  market: {
    snapshot_id: "live-1", session: "2026-08-20",
    regime: { score: 76, label: "risk_on", components: {}, explanations: {}, ten_year_yield: 4.1 },
    indices: { SPY: 632, QQQ: 571, SPY_RV20: 0.162, SPY_RV20_PERCENTILE: 0.42, TNX: 4.1 }, breadth: 0.68,
  },
  screening: {
    id: "screening-1", snapshot_id: "live-1", mode: "live", session: "2026-08-20",
    strategy: "current-multifactor-v1", strategy_version_id: "strategy-1",
    eligible_count: 59, excluded_count: 1,
    created_at: "2026-08-21T00:00:00Z",
    rows: [{
      ticker: "NVDA", sector: "Technology", reference_price: 200, eligible: true, rank: 3,
      status: "candidate", total_score: 82, momentum_score: 88, quality_score: 84,
      value_score: 71, risk_score: 79, factor_coverage: 1,
      positive_drivers: ["盈利质量", "价格动量"], risk_driver: "财报风险窗", exclusion_reasons: [],
    }],
  },
  portfolio: {
    id: "portfolio-1", name: "我的组合", mode: "live", cash_balance_usd: 4_200,
    positions: [{ ticker: "NVDA", shares: 5, cost_basis: 180 }],
  },
  portfolio_summary: {
    portfolio_id: "portfolio-1", position_count: 3, cash_balance_usd: 4_200,
    holdings_value: 6_000, account_value: 10_200, cash_weight: 0.4118,
    volatility: 0.18, beta: 1.05, maximum_drawdown: 0.12,
    position_concentration: 0.32, turnover: 0.06,
  },
  rebalance: {
    portfolio_value: 6_000, holdings_value: 6_000, cash_balance_usd: 4_200,
    cash_used_for_planning: 4_200, account_value: 10_200, target_cash_value: 4_000,
    projected_cash_after: 4_000, balance_basis: "provided_cash", price_session: "2026-08-20",
    price_basis: "latest_adjusted_close", fractional_shares: false, weight_tolerance: 0.005,
    target_position_count: 20, target_position_weight: 0.05, sector_position_limit: 5,
    recommended_buy_value: 600, recommended_sell_value: 400,
  },
  actions: [action("NVDA", "increase"), action("AAPL", "reduce"), action("INTC", "review")],
  holds: [action("MSFT", "hold", { target_shares: 4, target_weight: 0.08 })],
  unavailable_positions: [],
} as unknown as TodayDecision;

function makeClient(payload: TodayDecision = decision): ApiClient {
  return {
    todayDecision: async () => payload,
    dataAuthorityStatus: async () => ({
      state: "ready", active_snapshot_id: "live-1", as_of: "2026-08-21T00:00:00Z",
      latest_session: "2026-08-20", snapshot_age_seconds: 3600,
      progress: { completed: 12, total: 12, next_retry_at: null }, blockers: [], sources: [],
    }),
    capitalReadiness: async () => { throw new Error("Today must not recompute capital evidence"); },
    providerStatus: async () => ({
      usage_tier: "personal_research", generated_at: "now",
      providers: [{ provider: "alpaca", role: "realtime_quotes", configured: false,
        state: "unconfigured", last_success_at: null, message: null, usage: {} }],
    }),
    quotes: async () => ({ quotes: [], generated_at: "now" }),
    alerts: async () => ({ alerts: [] }),
  } as unknown as ApiClient;
}

it("strictly decodes the complete persisted data-health contract", async () => {
  const response = {
    ...decision,
    status: {
      ...decision.status,
      providers: {
        ...decision.status.providers,
        corporate_actions: ["alpaca_corporate_actions", "massive_corporate_actions"],
      },
    },
  };
  const fetcher = async () => new Response(JSON.stringify(response), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });

  await expect(new ApiClient("", fetcher).todayDecision()).resolves.toMatchObject({
    status: {
      providers: {
        prices: "twelve-data",
        fundamentals: "sec-edgar",
        corporate_actions: ["alpaca_corporate_actions", "massive_corporate_actions"],
      },
      crosscheck_status: "passed",
      fundamental_coverage: 1,
      macro_latest_date: "2026-08-20",
    },
  });
});

it("rejects malformed multi-source provider identities", async () => {
  const response = {
    ...decision,
    status: {
      ...decision.status,
      providers: { corporate_actions: ["alpaca_corporate_actions", { api_key: "secret" }] },
    },
  };
  const fetcher = async () => new Response(JSON.stringify(response), { status: 200 });
  await expect(new ApiClient("", fetcher).todayDecision()).rejects.toMatchObject({
    code: "invalid_response",
  });
});

it("puts every action and review company before market context and links the exact decision", async () => {
  render(<ApiProvider client={makeClient()}><TodayPage /></ApiProvider>);

  const actionsHeading = await screen.findByRole("heading", { name: "需要动作与复核" });
  const content = document.body.textContent ?? "";
  expect(content.indexOf(actionsHeading.textContent ?? "")).toBeLessThan(content.indexOf("市场环境"));
  expect(screen.getByText("增加仓位")).toBeInTheDocument();
  expect(screen.getByText("降低仓位")).toBeInTheDocument();
  expect(screen.getByText("专项复核")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "查看 NVDA 完整决策" })).toHaveAttribute(
    "href", "/stocks/NVDA?decision=decision-live-1&execution_plan=execution-plan-1",
  );
  expect(screen.getByRole("link", { name: "查看 INTC 完整决策" })).toHaveAttribute(
    "href", "/stocks/INTC?decision=decision-live-1&execution_plan=execution-plan-1",
  );
  expect(screen.queryByText("保留现金")).not.toBeInTheDocument();
});

it("uses persisted capital evidence and exact portfolio amounts", async () => {
  render(<ApiProvider client={makeClient()}><TodayPage /></ApiProvider>);

  expect(await screen.findByRole("region", { name: "资本参考边界" })).toHaveTextContent("资本验证完成");
  expect(screen.getByLabelText("调仓计算摘要")).toHaveTextContent("可执行买入$600.00");
  expect(screen.getByLabelText("调仓计算摘要")).toHaveTextContent("可执行卖出$400.00");
  expect(screen.getByText("买入 2 股 · 约 $600.00")).toBeInTheDocument();
});

it("keeps one manual recommendation while capital evidence is still maturing", async () => {
  const payload = {
    ...decision,
    capital_evidence: {
      state: "shadow_observing",
      checksum: "c".repeat(64),
      limitations: ["capital_reference_not_ready"],
    },
    rebalance: { ...decision.rebalance!, recommended_buy_value: 949.63, projected_cash_after: 50.37 },
  } as unknown as TodayDecision;
  render(<ApiProvider client={makeClient(payload)}><TodayPage /></ApiProvider>);

  expect(await screen.findByRole("region", { name: "资本参考边界" })).toHaveTextContent("影子观察中");
  const summary = await screen.findByRole("region", { name: "调仓计算摘要" });
  expect(summary).toHaveTextContent("可执行买入$600.00");
  expect(summary).toHaveTextContent("研究估算现金$50.37");
  expect(summary).toHaveTextContent("现金约束后的手动建议");
});

it("explains missing capital maturity evidence without presenting the product as broken", async () => {
  const payload = {
    ...decision,
    capital_evidence: {
      state: "unavailable",
      checksum: "c".repeat(64),
      limitations: ["capital_evidence_missing"],
    },
  } as unknown as TodayDecision;
  render(<ApiProvider client={makeClient(payload)}><TodayPage /></ApiProvider>);

  const capital = await screen.findByRole("region", { name: "资本参考边界" });
  expect(capital).toHaveTextContent("资本成熟度尚未建立");
  expect(capital).toHaveTextContent("尚未生成资本成熟度证据，请到策略研究运行固定 Judge");
  expect(capital).toHaveTextContent("这不会被冒充为已验证收益");
  expect(capital).not.toHaveTextContent("资本验证暂不可用");
});

it("keeps stable holdings collapsed until the user asks to inspect them", async () => {
  render(<ApiProvider client={makeClient()}><TodayPage /></ApiProvider>);

  expect(await screen.findByText("1 家公司今天无需调整")).toBeInTheDocument();
  expect(screen.queryByText("MSFT")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "展开继续持有公司" }));
  expect(screen.getByText("MSFT")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "查看 MSFT 完整决策" })).toHaveAttribute(
    "href", "/stocks/MSFT?decision=decision-live-1&execution_plan=execution-plan-1",
  );
});

it("does not fabricate personalized actions when no persisted decision exists", async () => {
  const payload = {
    ...decision, decision_id: null, portfolio: null, portfolio_summary: null, rebalance: null,
    actions: [], holds: [], capital_evidence: null, execution_plan_id: null,
    account_authority: null,
    decision_readiness: {
      ...decision.decision_readiness,
      state: "unavailable",
      reason_codes: ["data_snapshot_missing"],
    },
  } as unknown as TodayDecision;
  render(<ApiProvider client={makeClient(payload)}><TodayPage /></ApiProvider>);

  expect(await screen.findByText("尚未生成个人正式决策")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "导入我的持仓" })).toHaveAttribute("href", "/portfolio");
  expect(screen.queryByText(/买入 \d+ 股/)).not.toBeInTheDocument();
});

it("turns readiness reason codes into concrete repair guidance", async () => {
  const payload = {
    ...decision,
    execution_plan_id: null,
    account_authority: null,
    decision_readiness: {
      ...decision.decision_readiness,
      state: "research_only",
      reason_codes: [
        "formal_backtest_missing",
        "promotion_gates_incomplete",
        "account_snapshot_missing",
        "execution_profile_missing",
      ],
    },
  } as unknown as TodayDecision;

  render(<ApiProvider client={makeClient(payload)}><TodayPage /></ApiProvider>);

  const readiness = await screen.findByRole("region", { name: "决策可执行性" });
  expect(readiness).toHaveTextContent("当前快照还没有绑定正式回测");
  expect(readiness).toHaveTextContent("正式验证门槛尚未全部通过");
  expect(readiness).toHaveTextContent("账户账本尚未启用或估值不完整");
  expect(readiness).toHaveTextContent("尚未保存手动执行配置");
  expect(readiness).not.toHaveTextContent("formal_backtest_missing");
  expect(screen.getByRole("link", { name: "补齐账户与执行配置" })).toHaveAttribute("href", "/portfolio");
  expect(screen.getByRole("link", { name: "查看正式回测与验证" })).toHaveAttribute("href", "/research");
});

it("explains a reference baseline without claiming that a formal backtest failed", async () => {
  const payload = {
    ...decision,
    execution_plan_id: null,
    account_authority: null,
    decision_readiness: {
      ...decision.decision_readiness,
      state: "research_only",
      reason_codes: ["reference_strategy_only"],
    },
  } as unknown as TodayDecision;

  render(<ApiProvider client={makeClient(payload)}><TodayPage /></ApiProvider>);

  const readiness = await screen.findByRole("region", { name: "决策可执行性" });
  expect(readiness).toHaveTextContent("当前仅绑定参考基线");
  expect(readiness).not.toHaveTextContent("当前快照还没有绑定正式回测");
  expect(screen.getAllByText("参考基线 已绑定").length).toBeGreaterThan(0);
  expect(screen.queryByText("正式策略 已绑定")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: "查看正式回测与验证" })).toHaveAttribute("href", "/research");
});

it("strictly decodes the persisted Today envelope and rejects unknown nested data", async () => {
  const invalid = {
    ...decision,
    capital_evidence: {
      ...decision.capital_evidence!,
      raw_payload: { api_key: "must-not-survive" },
    },
  };
  const fetcher = async () => new Response(JSON.stringify(invalid), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });

  await expect(new ApiClient("", fetcher).todayDecision()).rejects.toMatchObject({
    code: "invalid_response",
  });
});
