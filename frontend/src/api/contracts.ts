export type DataMode = "demo" | "live";
export type DataState = "fresh" | "stale" | "blocked" | "partial";
export type RunState = "queued" | "running" | "succeeded" | "failed";
export type ProviderState =
  | "healthy"
  | "pending"
  | "degraded"
  | "unavailable"
  | "unconfigured";
export type QuoteLatency = "realtime" | "delayed" | "stale" | "unavailable";
export type MarketSession = "pre" | "regular" | "post" | "closed";
export type AiResearchAnalyst = "market" | "social" | "news" | "fundamentals";

export interface ProviderHealth {
  provider: string;
  role: string;
  configured: boolean;
  state: ProviderState;
  last_success_at: string | null;
  message: string | null;
  usage: Record<string, number>;
}

export interface ProviderStatusResponse {
  usage_tier: string;
  providers: ProviderHealth[];
  generated_at: string;
}

export interface RealtimeQuote {
  ticker: string;
  price: number;
  bid: number | null;
  ask: number | null;
  last_size: number | null;
  market_timestamp: string;
  received_at: string;
  provider: string;
  feed: string;
  latency_state: QuoteLatency;
  market_session: MarketSession;
}

export interface QuotesResponse {
  quotes: RealtimeQuote[];
  generated_at: string;
}

export interface MarketAlert {
  id: string;
  ticker: string;
  kind: string;
  severity: string;
  message: string;
  threshold: Record<string, unknown>;
  quote: Record<string, unknown>;
  provider: string;
  market_timestamp: string;
  created_at: string;
  resolved_at: string | null;
}

export type QuoteEvent =
  | { type: "snapshot"; quotes: RealtimeQuote[] }
  | { type: "quote"; quote: RealtimeQuote }
  | { type: "provider_status"; provider: string; state: string; message?: string }
  | { type: "alert"; alert: MarketAlert }
  | { type: "heartbeat"; generated_at: string };

export interface ErrorBody {
  code: string;
  message: string;
  details: Record<string, unknown>;
  retryable: boolean;
}

export interface HealthResponse {
  status: "ok";
  service: "us-stock-quant";
  api_version: "v1";
}

export interface DataStatus {
  snapshot_id: string;
  mode: DataMode;
  state: DataState;
  latest_session: string;
  created_at: string;
  provider: string;
  symbol_count: number;
  partial_count: number;
  exclusions: Array<{ ticker?: string; code: string; message: string }>;
  can_generate: boolean;
}

export interface Run {
  id: string;
  kind: string;
  state: RunState;
  progress: number;
  result_id?: string | null;
  error?: ErrorBody | null;
}

export interface AiResearchStatus {
  source_installed: boolean;
  environment_ready: boolean;
  upstream_version: string;
  upstream_commit: string;
  message: string;
}

export interface AiResearchRequest {
  ticker: string;
  analysis_date: string;
  depth: number;
  analysts: AiResearchAnalyst[];
}

export interface AiResearchResult {
  result_id: string;
  ticker: string;
  analysis_date: string;
  depth: number;
  analysts: AiResearchAnalyst[];
  signal: string;
  final_decision: string;
  sections: Record<string, string>;
  complete_report: string;
}

export interface MarketOverview {
  snapshot_id: string;
  session: string;
  regime: {
    score: number;
    label: "risk_off" | "neutral" | "risk_on";
    components: Record<string, number>;
    explanations: Record<string, string>;
    ten_year_yield: number;
  };
  indices: Record<"SPY" | "QQQ" | "VIX" | "TNX", number>;
  breadth: number;
}

export interface ExclusionReason {
  code: string;
  message: string;
  observed?: string | number | null;
  threshold?: string | number | null;
}

export interface ScreeningRow {
  ticker: string;
  sector: string;
  eligible: boolean;
  rank: number | null;
  status: "candidate" | "watch" | "outside" | "excluded";
  total_score: number;
  momentum_score: number;
  quality_score: number;
  value_score: number;
  risk_score: number;
  factor_coverage: number;
  positive_drivers: string[];
  risk_driver: string;
  exclusion_reasons: ExclusionReason[];
}

export interface Screening {
  id: string;
  snapshot_id: string;
  mode: DataMode;
  session: string;
  strategy: string;
  eligible_count: number;
  excluded_count: number;
  rows: ScreeningRow[];
  created_at: string;
}

export interface StockDetail {
  ticker: string;
  name: string;
  sector: string;
  session: string;
  price: number;
  change: number;
  screening: ScreeningRow | null;
}

export interface PriceBar {
  session: string;
  open: number;
  high: number;
  low: number;
  close: number;
  adjusted_close: number;
  volume: number;
}

export interface PortfolioInput {
  name: string;
  positions: Array<{ ticker: string; shares: number; cost_basis?: number }>;
}

export interface PortfolioAnalysis {
  portfolio_id: string;
  session: string;
  positions: PositionDetail[];
  weights: Record<string, number>;
  volatility: number;
  beta: number;
  maximum_drawdown: number;
  position_concentration: number;
  sector_weights: Record<string, number>;
  correlation: Record<string, Record<string, number>>;
  risk_contributions: Record<string, number>;
  turnover: number;
  actions: Array<{ ticker: string; action: "add" | "retain" | "review" | "cash"; reason: string }>;
  target_positions: Array<{ ticker: string; sector: string; weight: number; action: string; rank: number; score: number }>;
  cash_weight: number;
}

export interface PositionDetail {
  ticker: string;
  shares: number;
  cost_basis: number | null;
  reference_price: number;
}

export interface BacktestSummary {
  id: string;
  snapshot_id: string;
  mode: DataMode;
  strategy: string;
  parameters: Record<string, number>;
  metrics: Record<string, unknown>;
  checksum: string;
  created_at: string;
}

export interface EquityPoint {
  session: string;
  nav: number;
  benchmark_nav: number;
  drawdown: number;
}

export interface FactorStudy {
  id: string;
  snapshot_id: string;
  mode: DataMode;
  factor: string;
  metrics: Record<string, unknown>;
  checksum: string;
  created_at: string;
}

export interface Experiment {
  id: string;
  name: string;
  git_commit: string;
  snapshot_id: string;
  mode: DataMode;
  parameters: Record<string, unknown>;
  metrics: Record<string, unknown>;
  checksum: string;
  created_at: string;
}

export interface ResearchNote {
  id: string;
  experiment_id: string;
  content: string;
  created_at: string;
}

export interface SignalBatch {
  id: string;
  key: string;
  strategy: string;
  session: string;
  snapshot_id: string;
  mode: DataMode;
  parameters_checksum: string;
  created_at: string;
  signals: Array<{
    id: string;
    ticker: string;
    rank: number;
    score: number;
    action: string;
    reasons: string[];
    outcomes: Array<{ horizon: number; outcome_session: string; return_value: number }>;
  }>;
}
