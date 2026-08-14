import type {
  BacktestSummary,
  EquityPoint,
  EvidenceCheckState,
  EvidenceStatus,
  FactorStudy,
  StrategyEvidence,
} from "../../api/contracts";

export type ObservatoryGateState = EvidenceCheckState | "unavailable";

export interface ObservatoryMetricSet {
  cagr: number | null;
  annualizedVolatility: number | null;
  sharpe: number | null;
  maximumDrawdown: number | null;
  turnover: number | null;
  costs: number | null;
}

export interface ObservatoryFormalStrategy {
  id: StrategyEvidence["strategy"];
  snapshotId: string;
  backtestId: string | null;
  status: EvidenceStatus;
  updatedAt: string | null;
  full: ObservatoryMetricSet;
  holdout: ObservatoryMetricSet;
  benchmark: ObservatoryMetricSet;
}

export interface ObservatoryGate {
  code:
    | "time_split"
    | "trading_costs"
    | "industry_exposure"
    | "final_holdout"
    | "multiple_testing"
    | "holding_impact";
  label: string;
  state: ObservatoryGateState;
  detail: string;
}

export interface ObservatoryTimelineEntry {
  id: string;
  occurredAt: string;
  title: string;
  detail: string;
  referenceId: string;
}

export interface AgentResearchModel {
  formal: ObservatoryFormalStrategy;
  shadow: null;
  gates: ObservatoryGate[];
  timeline: ObservatoryTimelineEntry[];
  currentFactors: FactorStudy[];
  equity: EquityPoint[];
  limitations: string[];
  promotionReady: false;
}

export interface AgentResearchInput {
  evidence: StrategyEvidence;
  backtests: BacktestSummary[];
  factors: FactorStudy[];
  equity: EquityPoint[];
}

const EMPTY_METRICS: ObservatoryMetricSet = {
  cagr: null,
  annualizedVolatility: null,
  sharpe: null,
  maximumDrawdown: null,
  turnover: null,
  costs: null,
};

function objectValue(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function finiteNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function metricSet(value: unknown): ObservatoryMetricSet {
  const record = objectValue(value);
  if (!record) return { ...EMPTY_METRICS };
  return {
    cagr: finiteNumber(record.cagr),
    annualizedVolatility: finiteNumber(record.annualized_volatility),
    sharpe: finiteNumber(record.sharpe),
    maximumDrawdown: finiteNumber(record.maximum_drawdown),
    turnover: finiteNumber(record.turnover),
    costs: finiteNumber(record.costs),
  };
}

function nestedValue(value: unknown, ...path: string[]): unknown {
  let current = value;
  for (const key of path) {
    const record = objectValue(current);
    if (!record) return undefined;
    current = record[key];
  }
  return current;
}

function gateFromEvidence(
  evidence: StrategyEvidence,
  code: ObservatoryGate["code"],
  label: string,
  evidenceCode: string | null,
  unavailableDetail: string,
): ObservatoryGate {
  const check = evidenceCode
    ? evidence.checks.find((item) => item.code === evidenceCode)
    : undefined;
  return {
    code,
    label,
    state: check?.state ?? "unavailable",
    detail: check?.message ?? unavailableDetail,
  };
}

function evidenceGates(evidence: StrategyEvidence): ObservatoryGate[] {
  return [
    gateFromEvidence(
      evidence,
      "time_split",
      "时间切分无泄漏",
      "future_leakage",
      "当前策略证据未提供未来数据检查。",
    ),
    gateFromEvidence(
      evidence,
      "trading_costs",
      "交易成本后仍有效",
      "cost_sensitivity",
      "当前策略证据未提供成本敏感性检查。",
    ),
    gateFromEvidence(
      evidence,
      "industry_exposure",
      "行业暴露约束",
      null,
      "尚无正式的行业暴露审计记录。",
    ),
    gateFromEvidence(
      evidence,
      "final_holdout",
      "最终留出集",
      "holdout",
      "当前策略证据未提供留出集检查。",
    ),
    gateFromEvidence(
      evidence,
      "multiple_testing",
      "多重试验惩罚",
      null,
      "尚无 Agent 实验账本，无法计算多重试验惩罚。",
    ),
    gateFromEvidence(
      evidence,
      "holding_impact",
      "当前持仓冲击",
      null,
      "尚无影子候选，无法计算持仓和现金差异。",
    ),
  ];
}

function evidenceTimeline(
  evidence: StrategyEvidence,
  backtest: BacktestSummary | null,
  factors: FactorStudy[],
): ObservatoryTimelineEntry[] {
  const entries: ObservatoryTimelineEntry[] = [];
  if (backtest) {
    entries.push({
      id: `backtest:${backtest.id}`,
      occurredAt: backtest.created_at,
      title: "正式策略证据已更新",
      detail: `锁定快照 ${backtest.snapshot_id} 与回测 ${backtest.id}。`,
      referenceId: backtest.id,
    });
  }
  for (const factor of factors) {
    entries.push({
      id: `factor:${factor.id}`,
      occurredAt: factor.created_at,
      title: `${factor.factor} 因子研究已记录`,
      detail: `证据来自同一快照 ${factor.snapshot_id}。`,
      referenceId: factor.id,
    });
  }
  if (evidence.created_at && entries.length === 0) {
    entries.push({
      id: `evidence:${evidence.snapshot_id}`,
      occurredAt: evidence.created_at,
      title: "策略可信度已检查",
      detail: `证据状态为 ${evidence.status}。`,
      referenceId: evidence.snapshot_id,
    });
  }
  return [...entries].sort((left, right) => left.occurredAt.localeCompare(right.occurredAt));
}

export function buildAgentResearchModel(input: AgentResearchInput): AgentResearchModel {
  const backtest = input.evidence.backtest_id
    ? input.backtests.find((item) => (
      item.id === input.evidence.backtest_id &&
      item.mode === "live" &&
      item.snapshot_id === input.evidence.snapshot_id
    )) ?? null
    : null;
  const currentFactors = input.factors.filter((item) => (
    item.mode === "live" && item.snapshot_id === input.evidence.snapshot_id
  ));

  return {
    formal: {
      id: input.evidence.strategy,
      snapshotId: input.evidence.snapshot_id,
      backtestId: backtest?.id ?? null,
      status: input.evidence.status,
      updatedAt: backtest?.created_at ?? input.evidence.created_at,
      full: metricSet(backtest ? nestedValue(backtest.metrics, "full") : undefined),
      holdout: metricSet(backtest ? nestedValue(backtest.metrics, "holdout") : undefined),
      benchmark: metricSet(backtest ? nestedValue(backtest.metrics, "benchmarks", "spy") : undefined),
    },
    shadow: null,
    gates: evidenceGates(input.evidence),
    timeline: evidenceTimeline(input.evidence, backtest, currentFactors),
    currentFactors,
    equity: backtest ? input.equity : [],
    limitations: [...input.evidence.limitations],
    promotionReady: false,
  };
}
