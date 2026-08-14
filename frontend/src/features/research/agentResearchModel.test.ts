import { describe, expect, it } from "vitest";
import type {
  BacktestSummary,
  EquityPoint,
  FactorStudy,
  StrategyEvidence,
} from "../../api/contracts";
import { buildAgentResearchModel } from "./agentResearchModel";

const evidence: StrategyEvidence = {
  strategy: "price-baseline-v2",
  mode: "live",
  status: "research_only",
  backtest_id: "backtest-current",
  snapshot_id: "live-snapshot-current",
  checks: [
    { code: "future_leakage", state: "passed", message: "未发现未来数据。" },
    { code: "cost_sensitivity", state: "passed", message: "成本敏感性完整。" },
    { code: "holdout", state: "passed", message: "留出区间完整。" },
    { code: "universe_coverage", state: "limited", message: "661 只历史证券缺少价格。" },
  ],
  limitations: ["661 只历史证券缺少价格。"],
  created_at: "2026-08-13T09:29:01Z",
};

const matchingBacktest: BacktestSummary = {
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
    benchmarks: {
      spy: { cagr: 0.152794181, sharpe: 0.883717621, maximum_drawdown: 0.337172677 },
    },
  },
  checksum: "checksum-current",
  created_at: "2026-08-13T09:29:01Z",
};

const staleBacktest: BacktestSummary = {
  ...matchingBacktest,
  id: "backtest-stale",
  snapshot_id: "live-snapshot-stale",
  metrics: { full: { cagr: 0.99, sharpe: 9.9, maximum_drawdown: 0.01 } },
  checksum: "checksum-stale",
  created_at: "2026-08-12T09:29:01Z",
};

const equity: EquityPoint[] = [
  { session: "2020-01-02", nav: 1, benchmark_nav: 1, drawdown: 0 },
  { session: "2026-08-12", nav: 2.52, benchmark_nav: 2.41, drawdown: -0.04 },
];

const currentFactor: FactorStudy = {
  id: "factor-current",
  snapshot_id: "live-snapshot-current",
  mode: "live",
  factor: "momentum",
  metrics: { coverage: 1, rank_ic: { 20: -0.02 } },
  checksum: "factor-current-checksum",
  created_at: "2026-08-13T10:00:00Z",
};

describe("buildAgentResearchModel", () => {
  it("projects only the evidence-matching LIVE backtest into the formal strategy", () => {
    const model = buildAgentResearchModel({
      evidence,
      backtests: [staleBacktest, matchingBacktest],
      factors: [currentFactor],
      equity,
    });

    expect(model.formal.backtestId).toBe("backtest-current");
    expect(model.formal.snapshotId).toBe("live-snapshot-current");
    expect(model.formal.full.cagr).toBeCloseTo(0.156866887);
    expect(model.formal.holdout.sharpe).toBeCloseTo(1.007585059);
    expect(model.formal.benchmark.cagr).toBeCloseTo(0.152794181);
    expect(model.equity).toEqual(equity);
    expect(model.shadow).toBeNull();
  });

  it("maps absent evidence to unavailable rather than presenting it as passed", () => {
    const model = buildAgentResearchModel({
      evidence,
      backtests: [matchingBacktest],
      factors: [],
      equity,
    });

    expect(model.gates).toEqual([
      expect.objectContaining({ code: "time_split", state: "passed" }),
      expect.objectContaining({ code: "trading_costs", state: "passed" }),
      expect.objectContaining({ code: "industry_exposure", state: "unavailable" }),
      expect.objectContaining({ code: "final_holdout", state: "passed" }),
      expect.objectContaining({ code: "multiple_testing", state: "unavailable" }),
      expect.objectContaining({ code: "holding_impact", state: "unavailable" }),
    ]);
  });

  it("does not attach stale-snapshot factor evidence to the current strategy", () => {
    const staleFactor = { ...currentFactor, snapshot_id: "live-snapshot-stale" };
    const model = buildAgentResearchModel({
      evidence,
      backtests: [matchingBacktest],
      factors: [staleFactor],
      equity,
    });

    expect(model.timeline).not.toEqual([
      expect.objectContaining({ referenceId: "factor-current" }),
    ]);
    expect(model.currentFactors).toEqual([]);
  });

  it("fails closed on malformed or non-finite metric values", () => {
    const malformed: BacktestSummary = {
      ...matchingBacktest,
      metrics: {
        full: {
          cagr: "15%",
          sharpe: Number.POSITIVE_INFINITY,
          maximum_drawdown: null,
          turnover: Number.NaN,
        },
      },
    };

    const model = buildAgentResearchModel({
      evidence,
      backtests: [malformed],
      factors: [],
      equity,
    });

    expect(model.formal.full).toEqual({
      cagr: null,
      annualizedVolatility: null,
      sharpe: null,
      maximumDrawdown: null,
      turnover: null,
      costs: null,
    });
    expect(model.formal.holdout.sharpe).toBeNull();
    expect(model.formal.benchmark.cagr).toBeNull();
  });

  it("keeps the formal strategy visible when its matching backtest is not available", () => {
    const model = buildAgentResearchModel({
      evidence: { ...evidence, backtest_id: null, status: "unvalidated" },
      backtests: [staleBacktest],
      factors: [],
      equity,
    });

    expect(model.formal.id).toBe("price-baseline-v2");
    expect(model.formal.backtestId).toBeNull();
    expect(model.equity).toEqual([]);
    expect(model.promotionReady).toBe(false);
  });
});
