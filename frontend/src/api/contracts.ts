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

export type QuantResearchRunState =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "paused"
  | "stopped_early"
  | "succeeded"
  | "rejected"
  | "cancelled"
  | "failed";

export interface QuantResearchAccepted {
  run_id: string;
  state: QuantResearchRunState;
}

export interface QuantResearchCreateInput {
  question: string;
  max_rounds: number;
  include_trading_reports: boolean;
}

export interface QuantResearchContext {
  id: string;
  checksum: string;
  mode: "live";
  snapshot_id: string;
  strategy_id: string;
  latest_session: string | null;
}

export interface QuantResearchReport {
  conclusion: string;
  factor_version_ids: string[];
  evaluation_ids: string[];
  strategy_version_id: string | null;
}

export interface QuantResearchRun {
  id: string;
  mode: "live";
  question: string;
  max_rounds: number;
  include_trading_reports: boolean;
  state: QuantResearchRunState;
  current_node: string;
  completed_rounds: number;
  campaign_id: string | null;
  stop_reason: string | null;
  context: QuantResearchContext | null;
  error: ErrorBody | null;
  report: QuantResearchReport | null;
  formal_factor_version_ids: string[];
  formal_evaluation_ids: string[];
  formal_strategy_version_id: string | null;
  created_at: string;
  updated_at: string;
}

export interface QuantResearchHistoryPage {
  items: QuantResearchRun[];
  next_cursor: string | null;
}

export interface QuantResearchTimelineItem {
  id: string;
  sequence: number;
  node: string;
  state: string;
  title: string;
  detail: string;
  evidence: Record<string, unknown>;
  occurred_at: string;
}

export interface AiResearchStatus {
  source_installed: boolean;
  environment_ready: boolean;
  upstream_version: string;
  upstream_commit: string;
  message: string;
  provider: string | null;
  quick_model: string | null;
  deep_model: string | null;
  error_code: string | null;
}

export interface AiResearchHistorySummary {
  ticker: string;
  analysis_date: string;
  depth: number;
  analysts: AiResearchAnalyst[];
  signal: string;
}

export interface AiResearchHistoryRequest {
  ticker: string;
  analysis_date: string;
  depth: number;
  analysts: AiResearchAnalyst[];
}

export interface AiResearchHistoryItem extends Run {
  kind: "ai_single_stock";
  created_at: string;
  updated_at: string;
  request: AiResearchHistoryRequest | null;
  summary: AiResearchHistorySummary | null;
}

export interface AiResearchHistoryPage {
  items: AiResearchHistoryItem[];
  next_cursor: string | null;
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

export type NewsImportance = "critical" | "high" | "normal" | "low_confidence";
export type NewsEventType =
  | "sec_filing"
  | "earnings"
  | "guidance"
  | "merger"
  | "regulatory"
  | "product"
  | "management"
  | "macro"
  | "recall"
  | "market"
  | "other";
export type NewsProviderState =
  | "healthy"
  | "pending"
  | "degraded"
  | "unavailable"
  | "unconfigured";
export type NewsRunStatus = "running" | "succeeded" | "partial" | "failed" | "skipped";
export type NewsScope = "all" | "holdings" | "top30";
export type NewsAiState = "succeeded" | "failed";
export type NewsImpactDirection = "positive" | "negative" | "mixed" | "uncertain";
export type NewsHorizon = "intraday" | "days" | "weeks" | "long_term";

export interface NewsEventFilters {
  symbol?: string;
  importance?: NewsImportance[];
  event_type?: NewsEventType[];
  official_only?: boolean;
  scope?: NewsScope;
  ai_state?: NewsAiState;
  limit?: number;
  cursor?: string;
}

export interface NewsImportanceReason {
  rule: string;
  points: number;
  reason: string;
}

export interface NewsSymbolSummary {
  ticker: string;
  confidence: number;
  match_basis: string;
  is_holding: boolean;
  is_top30: boolean;
}

export interface NewsSummaryAi {
  state: NewsAiState;
  summary_zh: string | null;
  impact_direction: NewsImpactDirection | null;
  horizon: NewsHorizon | null;
  created_at: string;
}

export interface NewsEventSummary {
  id: string;
  cluster_id: string;
  version: number;
  title: string;
  summary: string | null;
  event_type: NewsEventType;
  importance: NewsImportance;
  importance_score: number;
  importance_reasons: NewsImportanceReason[];
  official: boolean;
  conflicting_sources: boolean;
  low_confidence: boolean;
  published_at: string;
  event_at: string | null;
  first_seen_at: string;
  last_seen_at: string;
  symbols: NewsSymbolSummary[];
  source_count: number;
  ai: NewsSummaryAi | null;
}

export interface NewsSnapshotSummary {
  mode: DataMode;
  universe_id: string | null;
  universe_source: string;
  screening_id: string | null;
  market_snapshot_id: string | null;
  created_at: string | null;
  universe_count: number;
  holding_count: number;
}

export interface NewsEventPage {
  items: NewsEventSummary[];
  next_cursor: string | null;
  snapshot: NewsSnapshotSummary;
}

export interface NewsSourceSummary {
  id: string;
  provider: string;
  source_name: string;
  url: string;
  title: string;
  excerpt: string | null;
  published_at: string;
  event_at: string | null;
  is_official: boolean;
}

export interface NewsVersionSummary {
  id: string;
  version: number;
  title: string;
  event_type: NewsEventType;
  importance: NewsImportance;
  importance_score: number;
  published_at: string;
  created_at: string;
}

export interface NewsAnalysisPayload {
  summary_zh: string;
  confirmed_facts: string[];
  impact_direction: NewsImpactDirection;
  horizon: NewsHorizon;
  catalysts: string[];
  risks: string[];
  uncertainties: string[];
  needs_human_review: string[];
}

export type NewsSafeErrorCode =
  | "invalid_ai_response"
  | "ai_auth_failed"
  | "ai_rate_limited"
  | "ai_unavailable"
  | "ai_request_failed"
  | "ai_analysis_failed";

export interface NewsSafeError {
  code: NewsSafeErrorCode;
  retryable: boolean;
}

export interface NewsAiAnalysis {
  id: string;
  event_id: string;
  event_version: number;
  prompt_version: string;
  model: string;
  state: NewsAiState;
  analysis: NewsAnalysisPayload | null;
  safe_error: NewsSafeError | null;
  created_at: string;
}

export interface NewsEventDetail extends NewsEventSummary {
  sources: NewsSourceSummary[];
  versions: NewsVersionSummary[];
  ai_analysis: NewsAiAnalysis | null;
}

export interface NewsCoverage {
  universe_count: number;
  symbols_checked: number;
  symbols_pending: number;
}

export interface NewsSourceStateSummary {
  provider: string;
  configured: boolean;
  state: NewsProviderState;
  last_success_at: string | null;
  retry_after: string | null;
  message: string;
}

export interface UpcomingNewsItem {
  id: string;
  title: string;
  event_type: NewsEventType;
  event_at: string;
  symbols: string[];
}

export interface NewsStatus {
  mode: DataMode;
  market_phase: "pre_market" | "regular" | "after_hours" | "closed";
  generated_at: string;
  last_successful_snapshot: NewsSnapshotSummary | null;
  next_fixed_slot: { name: string; scheduled_for: string };
  stale_age_seconds: number | null;
  coverage: NewsCoverage;
  sources: NewsSourceStateSummary[];
  upcoming_earnings: {
    state: "available" | "unavailable";
    count: number;
    items: UpcomingNewsItem[];
  };
  event_count: number;
}

export type NewsRunFailureState = "failed" | "unavailable" | "rate_limited" | "degraded";

export interface NewsRunSummary {
  id: string;
  phase: "fixed" | "incremental";
  mode: DataMode;
  slot: string;
  scheduled_for: string | null;
  started_at: string;
  completed_at: string | null;
  status: NewsRunStatus;
  universe_id: string;
  requested_providers: string[];
  source_count: number;
  event_count: number;
  symbol_count: number;
  unmatched_count: number;
  report_id: string | null;
  error_summary: {
    failures: Array<{ provider: string; provider_state: NewsRunFailureState }>;
  } | null;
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
  reference_price: number;
  eligible: boolean;
  rank: number | null;
  status: "candidate" | "watch" | "outside" | "excluded";
  total_score: number;
  momentum_score: number | null;
  quality_score: number | null;
  value_score: number | null;
  risk_score: number | null;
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
  cash_balance_usd?: number | null;
  positions: Array<{ ticker: string; shares: number; cost_basis?: number | null }>;
}

export type HoldingSyncStage =
  | "validating"
  | "prices"
  | "fundamentals"
  | "news"
  | "decision"
  | "complete";
export type HoldingSyncState = "queued" | "running" | "ready" | "partial" | "failed";

export interface PortfolioImportPositionStatus {
  ticker: string;
  sync_state: "queued" | "not_required";
  analysis_origin: "screening_universe" | "holding_overlay";
}

export interface PortfolioImportResult {
  id: string;
  name: string;
  mode: DataMode;
  cash_balance_usd: number | null;
  invalid_tickers: string[];
  sync_run_id: string | null;
  sync_state: "queued" | "not_required";
  position_statuses: PortfolioImportPositionStatus[];
}

export interface SafeHoldingError {
  code:
    | "invalid_ticker"
    | "inactive_listing"
    | "identity_unavailable"
    | "history_unavailable"
    | "history_insufficient"
    | "fundamentals_unavailable"
    | "news_unavailable"
    | "decision_unavailable"
    | "sync_interrupted"
    | "sync_failed";
  retryable: boolean;
  details: Record<string, never>;
}

export interface HoldingPositionSync {
  ticker: string;
  stage: HoldingSyncStage;
  state: HoldingSyncState;
  sources: Record<string, string>;
  data_as_of: string | null;
  last_success_at: string | null;
  error: SafeHoldingError | null;
}

export interface PortfolioHoldingSync {
  portfolio_id: string;
  run_id: string | null;
  state: HoldingSyncState;
  items: HoldingPositionSync[];
}

export interface PortfolioAnalysis {
  portfolio_id: string;
  cash_balance_usd: number | null;
  snapshot_id: string;
  mode: DataMode;
  session: string;
  positions: Array<
    PositionDetail & {
      sector: string;
      analysis_origin: "screening_universe" | "holding_overlay";
      sync_state: HoldingSyncState;
      factor_evidence: Record<string, unknown> | null;
      data_coverage: {
        sessions: number;
        first_session: string;
        last_session: string;
      };
    }
  >;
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
  review_weight: number;
  unavailable_positions: Array<{
    ticker: string;
    sync_state: string;
    reason_code: string;
  }>;
  target_model: {
    target_size: number;
    position_weight: number;
    sector_limit: number;
  };
}

export interface TodayPortfolio {
  id: string;
  name: string;
  mode: DataMode;
  cash_balance_usd: number | null;
  positions: Array<{ ticker: string; shares: number; cost_basis?: number | null }>;
}

export interface TodayPortfolioSummary {
  position_count: number;
  volatility: number;
  beta: number;
  maximum_drawdown: number;
  position_concentration: number;
  turnover: number;
  cash_weight: number;
}

export interface TodayAction {
  ticker: string;
  action: "exit" | "reduce" | "increase" | "hold" | "initiate" | "review" | "cash";
  side: "buy" | "sell" | "hold" | "cash";
  reason: string;
  rank: number | null;
  score: number | null;
  current_holding: boolean;
  sector: string | null;
  current_shares: number | null;
  target_shares: number | null;
  share_delta: number | null;
  current_price: number | null;
  current_value: number | null;
  target_value: number | null;
  dollar_delta: number | null;
  current_weight: number | null;
  target_weight: number | null;
  weight_delta: number | null;
  cost_basis: number | null;
  unrealized_return: number | null;
  risk_share: number | null;
  positive_drivers: string[];
  risk_driver: string | null;
  analysis_origin?: "holding_overlay";
  data_status?: HoldingSyncState;
  factor_coverage?: number | null;
  shadow_score?: number | null;
  shadow_rank?: number | null;
  reason_codes?: string[];
  data_coverage?: {
    sessions?: number;
    first_session?: string;
    last_session?: string;
  } | null;
  reference_session?: string | null;
  price_source?: "holding_overlay_adjusted_close";
  news_evidence?: Array<{
    id: string;
    title: string;
    event_type: string;
    importance: NewsImportance;
    published_at: string;
    match_basis: string;
    sources: string[];
    source_count: number;
  }>;
  news_evidence_state?: "available" | "unavailable";
}

export interface TodayRebalance {
  portfolio_value: number;
  holdings_value: number;
  cash_balance_usd: number | null;
  cash_used_for_planning: number;
  account_value: number;
  target_cash_value: number;
  projected_cash_after: number;
  balance_basis: "holdings_only" | "provided_cash";
  price_session: string;
  price_basis: "latest_adjusted_close";
  fractional_shares: boolean;
  weight_tolerance: number;
  target_position_count: number;
  target_position_weight: number;
  sector_position_limit: number;
  recommended_buy_value: number;
  recommended_sell_value: number;
}

export interface TodayDecision {
  snapshot_id: string;
  mode: DataMode;
  session: string;
  generated_at: string;
  status: DataStatus;
  market: MarketOverview;
  screening: Screening;
  portfolio: TodayPortfolio | null;
  portfolio_summary: TodayPortfolioSummary | null;
  rebalance: TodayRebalance | null;
  actions: TodayAction[];
  unavailable_positions?: Array<{
    ticker: string;
    sync_state: string;
    reason_code: string;
  }>;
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

export type EvidenceStatus = "blocked" | "unvalidated" | "research_only" | "paper_ready";
export type EvidenceCheckState = "passed" | "failed" | "limited";

export interface StrategyEvidence {
  strategy: "price-baseline-v2" | "current-multifactor-v2";
  mode: DataMode;
  status: EvidenceStatus;
  backtest_id: string | null;
  snapshot_id: string;
  checks: Array<{ code: string; state: EvidenceCheckState; message: string }>;
  limitations: string[];
  created_at: string | null;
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
  strategy: "price-baseline-v2" | "current-multifactor-v1";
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
    action: "add" | "retain" | "review" | "cash";
    reasons: string[];
    reference_price: number | null;
    outcomes: Array<{
      horizon: 1 | 5 | 20;
      outcome_session: string;
      return_value: number;
      reference_price: number | null;
      benchmark_return: number | null;
      snapshot_id: string | null;
    }>;
  }>;
}
