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

export type ProviderId =
  | "alpaca"
  | "twelve_data"
  | "finnhub"
  | "massive"
  | "sec"
  | "marketaux"
  | "alpha_vantage"
  | "openai_compatible"
  | "nasdaq_trader"
  | "us_treasury"
  | "wikimedia_sp500"
  | "gdelt"
  | "yahoo"
  | "federal_reserve"
  | "openfda"
  | "ffiec_pws";

export interface ProviderCredentialField {
  field: string;
  label: string;
  secret: boolean;
  required: boolean;
}

export interface ProviderConfiguration {
  provider_id: ProviderId;
  display_name: string;
  registration_url: string;
  help_url: string;
  capabilities: string[];
  credential_fields: ProviderCredentialField[];
  required: boolean;
  enabled: boolean;
  non_secret: Record<string, string | boolean | number | null>;
  secret_present: Record<string, boolean>;
  secret_suffix: Record<string, string | null>;
  updated_at: string | null;
}

export interface ProviderConfigurationUpdate {
  enabled: boolean;
  non_secret: Record<string, string | boolean | number | null>;
  secret_suffix: Record<string, string | null>;
}

export interface ProviderConnectionResult {
  provider_id: ProviderId;
  state: "healthy" | "degraded" | "unavailable" | "unconfigured";
  capabilities: Record<string, "available" | "unavailable" | "unknown">;
  quota: {
    credits_used: number;
    credits_left: number | null;
    resets_at: string | null;
  } | null;
  checked_at: string;
  error: {
    code:
      | "credential_missing"
      | "authentication_failed"
      | "entitlement_missing"
      | "rate_limited"
      | "network_unavailable"
      | "schema_changed"
      | "internal_failure";
    retryable: boolean;
    retry_at: string | null;
  } | null;
}

export type DesktopOnboardingStep =
  | "profile"
  | "providers"
  | "terms"
  | "bootstrap"
  | "complete";

export interface DesktopOnboardingState {
  current_step: DesktopOnboardingStep;
  profile_ready: boolean;
  providers_ready: boolean;
  terms_ready: boolean;
  bootstrap_ready: boolean;
  blockers: Array<{
    code:
      | "profile_missing"
      | "credential_missing"
      | "provider_unhealthy"
      | "terms_missing"
      | "terms_changed"
      | "bootstrap_in_progress"
      | "rate_limited"
      | "critical_task_failed";
    provider_id: string | null;
    requirement_id: string | null;
    recovery_action:
      | "complete_profile"
      | "configure_provider"
      | "test_provider"
      | "confirm_terms"
      | "wait_until_retry"
      | "retry_task";
  }>;
}

export interface DesktopTaskSummary {
  total: number;
  completed: number;
  failed: number;
  rate_limited: number;
  current_symbol: string | null;
  next_retry_at: string | null;
  active_operation: { id: string; state: string } | null;
  paused: boolean;
  blockers: DesktopOnboardingState["blockers"];
}

export interface DesktopBackup {
  backup_id: string;
  kind: "daily" | "weekly" | "monthly";
  created_at: string;
  schema_revision: string;
  verified: boolean;
}

export interface DesktopDiagnostic {
  diagnostic_id: string;
  path: string;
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

export type OperationsHealthState = "unavailable" | "partial" | "stale" | "healthy";

export interface OperationsStatus {
  service: "running";
  runner: "idle" | "queued" | "running" | "failed";
  last_completed_session: string | null;
  current_run: {
    id: string;
    target_session: string;
    status: "queued" | "running" | "succeeded" | "partial" | "failed" | "skipped";
    phases: string[];
  } | null;
  next_due_at: string;
  evidence: {
    state: OperationsHealthState;
    sip: "unavailable" | "stale" | "healthy";
    corporate_actions: OperationsHealthState;
    sec: "unavailable" | "stale" | "healthy";
    latest_receipt_at: string | null;
  };
  backup: {
    state: "unavailable" | "stale" | "healthy";
    latest_backup_id: string | null;
    last_verified_at: string | null;
  };
  maturity: {
    monthly_observations: number;
    monthly_required: 20;
    shadow_sessions: number;
    shadow_required: 63;
  };
  limitations: Array<
    | "sip_evidence_unavailable"
    | "corporate_action_evidence_unavailable"
    | "sec_evidence_unavailable"
    | "backup_unavailable"
    | "observations_immature"
  >;
  generated_at: string;
}

export interface DataStatus {
  snapshot_id: string;
  mode: DataMode;
  state: DataState;
  latest_session: string;
  created_at: string;
  provider: string;
  providers: Record<string, string | string[]>;
  crosscheck_status: string | null;
  fundamental_coverage: number | null;
  macro_latest_date: string | null;
  symbol_count: number;
  partial_count: number;
  exclusions: Array<{ ticker?: string; code: string; message: string }>;
  can_generate: boolean;
}

export type AuthorityReasonCode =
  | "license_missing"
  | "reauthorization_required"
  | "rate_limited"
  | "bootstrap_in_progress"
  | "provider_unavailable"
  | "schema_changed"
  | "evidence_mismatch"
  | "point_in_time_incomplete";

export type DataAuthorityStatusState =
  | "ready"
  | "partial"
  | "using_last_qualified"
  | AuthorityReasonCode;

export interface DataAuthorityStatus {
  state: DataAuthorityStatusState;
  active_snapshot_id: string | null;
  as_of: string | null;
  latest_session: string | null;
  snapshot_age_seconds: number | null;
  progress: {
    completed: number;
    total: number;
    next_retry_at: string | null;
  };
  blockers: Array<{
    code: AuthorityReasonCode;
    provider: string | null;
    dataset: string | null;
    ticker: string | null;
  }>;
  sources: Array<{
    provider: string;
    dataset: string;
    role: string;
    state: "ready" | "awaiting" | "blocked" | "stale";
    latest_available_at: string | null;
  }>;
}

export type DataAuthorityPermission =
  | "live_decision"
  | "historical_backtest"
  | "raw_storage"
  | "derived_storage";

export interface DataAuthorityRequirement {
  requirement_id: string;
  provider: string;
  dataset: string;
  terms_url: string;
  permissions: DataAuthorityPermission[];
  required: boolean;
  document_checksum: string | null;
  captured_at: string | null;
  confirmed_until?: string | null;
}

export interface DataUsageGrant {
  provider: string;
  dataset: string;
  license_attestation_id: string;
  permissions: DataAuthorityPermission[];
  expires_at: string;
  checksum: string;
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

export type CapitalReadinessState =
  | "blocked"
  | "historically_qualified"
  | "shadow_observing"
  | "capital_reference_ready";

export type CapitalGateCode =
  | "live_only"
  | "historical_promotion"
  | "authoritative_data"
  | "qlib_baselines"
  | "qlib_incremental_rank_ic"
  | "qlib_seed_stability"
  | "deflated_sharpe"
  | "backtest_overfitting"
  | "execution_calibration"
  | "stress_tests"
  | "shadow_observations"
  | "shadow_duration"
  | "shadow_tracking_error"
  | "unresolved_warnings";

export type CapitalWarning =
  | "missing_delisted_prices"
  | "missing_corporate_actions"
  | "missing_authoritative_vwap"
  | "insufficient_shadow_history"
  | "execution_model_uncalibrated"
  | "provider_license_unverified";

export type QlibReason =
  | "qlib_not_installed"
  | "qlib_worker_failed"
  | "qlib_worker_timeout"
  | "qlib_result_invalid"
  | "authoritative_vwap_unavailable"
  | "corporate_action_evidence_unavailable"
  | "insufficient_qlib_history";

export interface CapitalReadinessGate {
  code: CapitalGateCode;
  passed: boolean;
  actual: boolean | number | string | string[] | null;
  required: boolean | number | string | string[] | null;
}

export interface CapitalReadinessMetrics {
  qlib_status: "not_run" | "completed" | "unavailable" | "failed";
  qlib_reason: QlibReason | null;
  qlib_incremental_rank_ic: number | null;
  qlib_seed_runs: number;
  dsr_probability: number | null;
  pbo_probability: number | null;
  execution_status: "completed" | "unavailable";
  execution_observations: number;
  execution_rmse: number | null;
  regime_status: "completed" | "unavailable";
  shadow_observations: number;
  shadow_sessions: number;
  shadow_tracking_error: number | null;
  warnings: CapitalWarning[];
  required_license_providers: string[];
  missing_license_providers: string[];
}

export interface CapitalReadiness {
  id: string;
  strategy_version_id: string;
  context_snapshot_id: string;
  qlib_run_id: string | null;
  policy_version: "capital-reference-v1";
  state: CapitalReadinessState;
  ready: boolean;
  metrics: CapitalReadinessMetrics;
  gates: CapitalReadinessGate[];
  checksum: string;
  created_at: string;
}

export interface CapitalAuthorityInput {
  strategy_version_id: string;
  context_snapshot_id: string;
}

export interface ExecutionObservationInput {
  strategy_version_id: string;
  signal_id: string;
  executed_at: string;
  shares: number;
  fill_price: number;
  fees: number;
}

export interface ExecutionObservation {
  id: string;
  strategy_version_id: string;
  signal_id: string;
  executed_at: string;
  shares: number;
  reference_price: number;
  fill_price: number;
  fees: number;
  source: "user_confirmed";
  checksum: string;
  created_at: string;
}

export interface DataLicenseAttestationInput {
  provider: string;
  terms_url: string;
  document_checksum: string;
  expires_at: string;
  private_research_permitted: true;
}

export interface DataLicenseAttestation {
  id: string;
  provider: string;
  usage_scope: "private_research";
  terms_url: string;
  document_checksum: string;
  private_research_permitted: true;
  source: "user_attested";
  checksum: string;
  expires_at: string;
  created_at: string;
}

export interface QlibValidationSummary {
  id: string;
  strategy_version_id: string;
  context_snapshot_id: string;
  feature_family: "qlib-alpha158-v1";
  status: "completed" | "unavailable" | "failed";
  reason_code: QlibReason | null;
  qlib_version: string | null;
  seed_count: number;
  incremental_rank_ic: number | null;
  median_lightgbm_rank_ic: number | null;
  linear_rank_ic: number | null;
  created_at: string;
}

export interface QlibValidationStatus {
  installed: boolean;
  required_for_capital_reference: true;
  message: string;
  latest: QlibValidationSummary | null;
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
  indices: Record<"SPY" | "QQQ" | "SPY_RV20" | "SPY_RV20_PERCENTILE" | "TNX", number>;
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
  risk_exit?: number | null;
  factor_coverage: number;
  factor_contributions?: FactorContribution[];
  positive_drivers: string[];
  risk_driver: string;
  exclusion_reasons: ExclusionReason[];
}

export interface FactorContribution {
  factor_version_id: string;
  family: string;
  standardized_value: number | null;
  weight: number;
  direction: -1 | 1;
  contribution: number | null;
  state: "available" | "missing";
}

export interface Screening {
  id: string;
  snapshot_id: string;
  mode: DataMode;
  session: string;
  strategy: string;
  strategy_version_id: string | null;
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

export interface InvestmentAccount {
  id: string;
  name: string;
  currency: "USD";
  portfolio_id: string | null;
  activated_at: string;
  created_at: string;
}

export type AccountTransactionType =
  | "opening_cash"
  | "opening_position"
  | "buy"
  | "sell"
  | "deposit"
  | "withdrawal"
  | "dividend"
  | "fee"
  | "refund"
  | "tax"
  | "split_adjustment"
  | "reversal";

export interface AccountTransaction {
  id: string;
  account_id: string;
  sequence: number;
  occurred_at: string;
  type: AccountTransactionType;
  ticker: string | null;
  quantity: string | null;
  price: string | null;
  amount: string | null;
  currency: "USD";
  reversal_of: string | null;
  idempotency_key: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface AccountLedger {
  account_id: string;
  snapshot_id: string;
  checksum: string;
  cash: string;
  positions: Array<{ ticker: string; quantity: string; average_cost: string }>;
  realized_profit: string;
  fees: string;
  taxes: string;
  reversed_transaction_ids: string[];
  transaction_count: number;
}

export interface ExecutionProfile {
  id: string;
  account_id: string;
  version: number;
  share_mode: "whole" | "fractional";
  quantity_increment: string;
  minimum_order_notional: string;
  cash_buffer_ratio: string;
  rebalance_band_ratio: string;
  fee_fixed: string;
  fee_rate: string;
  allow_unsettled_sale_proceeds: boolean;
  single_trade_risk_ratio: string;
  daily_loss_halt_ratio: string;
  checksum: string;
  created_at: string;
}

export interface AccountImportPreview {
  valid: boolean;
  row_count: number;
  rows: Array<Record<string, string | null>>;
  errors: Array<{ row: number; message: string }>;
  checksum: string;
}

export interface AccountPerformance {
  account_id: string;
  state: "available" | "insufficient_history";
  cash: string;
  realized_profit: string;
  fees: string;
  taxes: string;
  time_weighted_return: number | null;
  money_weighted_return: number | null;
  benchmark_return: number | null;
  snapshot_count: number;
  limitations: string[];
}

export interface AccountExecutionPlanSummary {
  id: string;
  decision_id: string;
  checksum: string;
  created_at: string;
  recommendations: Array<{
    ticker: string;
    side: "buy" | "sell" | "hold" | null;
    quantity: string | null;
    notional: string | null;
    risk_exit: string | null;
    planned_max_loss: string | null;
    risk_budget: string | null;
    kelly_cap: string | null;
  }>;
}

export interface AccountReconciliation {
  account_id: string;
  bound_trade_count: number;
  unbound_trade_count: number;
  items: Array<{
    execution_plan_id: string;
    decision_id: string;
    ticker: string;
    side: "buy" | "sell";
    recommended_quantity: string;
    recommended_notional: string;
    actual_quantity: string;
    actual_notional: string;
    quantity_variance: string;
    notional_variance: string;
    transaction_ids: string[];
  }>;
}

export interface TodayPortfolio {
  id: string;
  name: string;
  mode: DataMode;
  cash_balance_usd: number | null;
  positions: Array<{ ticker: string; shares: number; cost_basis?: number | null }>;
}

export interface TodayPortfolioSummary {
  portfolio_id: string;
  position_count: number;
  cash_balance_usd: number | null;
  holdings_value: number | null;
  account_value: number | null;
  cash_weight: number | null;
  volatility: number | null;
  beta: number | null;
  maximum_drawdown: number | null;
  position_concentration: number | null;
  turnover: number | null;
}

export interface TodayActionEvidence {
  snapshot_id: string;
  strategy_version_id: string;
  capital_evidence_checksum: string;
  news_state: "available" | "partial" | "unavailable";
  ai_state: "available" | "partial" | "unavailable";
}

export type HoldingFactorReason =
  | "price_below_minimum"
  | "liquidity_below_minimum"
  | "insufficient_history"
  | "low_coverage"
  | "blocked_price_data"
  | "low_factor_coverage";

export interface TodayFactorDetails {
  group_scores: {
    momentum: number | null;
    quality: number | null;
    value: number | null;
    risk: number | null;
  };
  reason_codes: HoldingFactorReason[];
}

export interface TodayAction {
  ticker: string;
  company_name: string;
  action: "exit" | "reduce" | "increase" | "hold" | "initiate" | "review";
  side: "buy" | "sell" | "hold";
  reason_code: "candidate_rank" | "holding_review" | "target_rebalance";
  reason: string;
  rank: number | null;
  score: number | null;
  coverage: number | null;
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
  price_session: string;
  price_source: "latest_adjusted_close";
  positive_drivers: string[];
  risk_driver: string | null;
  factor_contributions?: FactorContribution[];
  factor_details?: TodayFactorDetails | null;
  overlay_state: "base" | "holding_overlay" | "syncing" | "unavailable";
  evidence: TodayActionEvidence;
  research_target_shares: number | null;
  research_target_notional: number | null;
  factor_availability: {
    momentum: boolean;
    quality: boolean;
    value: boolean;
    risk: boolean;
  };
  executable_shares: number | null;
  executable_notional: number | null;
  executable_side: "buy" | "sell" | "hold" | null;
  execution_reason_codes: string[];
  risk_exit: number | null;
  planned_max_loss: number | null;
  risk_budget: number | null;
  kelly_cap: number | null;
}

export interface DecisionReadiness {
  policy_version: string;
  state: "manual_actionable" | "research_only" | "unavailable";
  capital_state: "immature" | "historically_qualified" | "capital_reference_ready";
  reason_codes: string[];
  missing_factor_groups: string[];
  checksum: string;
  authority: Record<string, unknown>;
  created_at?: string;
}

export interface TodayExecutionPlan {
  id: string;
  checksum: string;
  account_id: string | null;
  account_snapshot_id: string | null;
  execution_profile_id: string | null;
  price_snapshot_id: string;
  created_at?: string;
}

export interface AccountAuthority {
  account_id: string;
  ledger_snapshot_id: string;
  account_snapshot_id: string | null;
  execution_profile_id: string | null;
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
  decision_id: string | null;
  snapshot_id: string;
  strategy_version_id: string | null;
  portfolio_checksum: string | null;
  capital_evidence: {
    state: string;
    checksum: string;
    limitations: string[];
    kelly_cap: number | null;
  } | null;
  execution_plan_id: string | null;
  decision_readiness: DecisionReadiness;
  account_authority: AccountAuthority | null;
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
  holds: TodayAction[];
  unavailable_positions: Array<{
    ticker: string;
    sync_state: string;
    reason_code: string;
  }>;
}

export interface CompanyDecisionAuthority {
  decision_id: string;
  schema_version: 2;
  snapshot_id: string;
  strategy_version_id: string;
  portfolio_id: string;
  portfolio_checksum: string;
  capital_evidence_checksum: string;
  mode: "live";
  session: string;
  generated_at: string;
  checksum: string;
}

export interface CompanyDecisionHistory {
  decision_id: string;
  schema_version: 1 | 2;
  session: string;
  generated_at: string;
  action: TodayAction["action"];
  reason_code: TodayAction["reason_code"] | "cash_reserve";
  target_weight: number | null;
  target_shares: number | null;
  dollar_delta: number | null;
  portfolio_id: string | null;
}

export interface CompanyDecision {
  authority: CompanyDecisionAuthority | null;
  decision_readiness: DecisionReadiness | null;
  execution_plan: TodayExecutionPlan | null;
  company: {
    ticker: string;
    name: string;
    sector: string | null;
    current_holding: boolean;
  };
  official_decision: TodayAction | null;
  portfolio_impact: {
    portfolio_summary: TodayPortfolioSummary;
    rebalance: {
      price_session: string;
      price_basis: "latest_adjusted_close";
      fractional_shares: boolean;
      weight_tolerance: number;
      target_position_count: number;
      target_position_weight: number;
      sector_position_limit: number;
      recommended_buy_value: number | null;
      recommended_sell_value: number | null;
      target_cash_value: number | null;
      projected_cash_after: number | null;
      balance_basis: "holdings_only" | "provided_cash";
    };
    current_value: number | null;
    target_value: number | null;
    dollar_delta: number | null;
    current_weight: number | null;
    target_weight: number | null;
  } | null;
  price_and_factors: {
    session: string;
    source: "latest_adjusted_close";
    price: number | null;
    rank: number | null;
    score: number | null;
    coverage: number | null;
    positive_drivers: string[];
    risk_driver: string | null;
    factor_contributions?: FactorContribution[];
    factor_details?: TodayFactorDetails | null;
  };
  strategy_evidence: {
    strategy_version_id: string | null;
    capital_evidence_checksum: string | null;
    capital_evidence_state: "unavailable" | "blocked" | "historically_qualified" | "shadow_observing" | "capital_reference_ready";
    state: "bound" | "unavailable";
  };
  news_evidence: { state: "available" | "partial" | "unavailable" };
  ai_research_evidence: { state: "available" | "partial" | "unavailable" };
  history: CompanyDecisionHistory[];
  data_health: {
    state: "available" | "partial" | "decision_unavailable";
    limitations: string[];
  };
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

export type ResearchFailureCode =
  | "insufficient_history"
  | "point_in_time_invalid"
  | "lookahead_detected"
  | "provider_coverage_low"
  | "judge_gate_failed"
  | "backtest_execution_failed"
  | "stale_evidence"
  | "activation_conflict"
  | "live_refresh_failed"
  | "agent_failed";

export interface ResearchFailure {
  code: ResearchFailureCode;
  retryable: boolean;
  message: string;
}

export type FactorGateCode =
  | "minimum_price_market_sessions"
  | "minimum_sec_quarters"
  | "minimum_news_sessions"
  | "minimum_news_clusters"
  | "minimum_median_coverage"
  | "minimum_fold_coverage"
  | "minimum_rank_ic_20d"
  | "minimum_icir"
  | "minimum_direction_hit_rate"
  | "minimum_aligned_horizons"
  | "maximum_reverse_rank_ic"
  | "minimum_quintile_fold_ratio"
  | "minimum_neutralized_rank_ic"
  | "maximum_rank_correlation"
  | "minimum_ablation_sharpe_gain"
  | "minimum_deflated_sharpe_probability"
  | "optional_source_coverage";

export interface FactorMetrics {
  minimum_price_market_sessions: number | null;
  minimum_sec_quarters: number | null;
  minimum_news_sessions: number | null;
  minimum_news_clusters: number | null;
  minimum_median_coverage: number | null;
  minimum_fold_coverage: number | null;
  minimum_rank_ic_20d: number | null;
  minimum_icir: number | null;
  minimum_direction_hit_rate: number | null;
  minimum_aligned_horizons: number | null;
  maximum_reverse_rank_ic: number | null;
  minimum_quintile_fold_ratio: number | null;
  minimum_neutralized_rank_ic: number | null;
  maximum_rank_correlation: number | null;
  minimum_ablation_sharpe_gain: number | null;
  minimum_deflated_sharpe_probability: number | null;
  optional_source_coverage: number | null;
}

export interface FactorGate {
  code: FactorGateCode;
  state: "passed" | "failed" | "warning" | "not_applicable";
  actual: number | null;
  threshold: number | null;
  hard: boolean;
  reason: string;
}

export interface FactorEvaluation {
  id: string;
  factor_version_id: string;
  context_snapshot_id: string;
  data_manifest_checksum: string;
  judge_policy_version: "factor-promotion-v1";
  metrics: FactorMetrics;
  gates: FactorGate[];
  verdict: "qualified" | "limited" | "blocked" | "failed";
  checksum: string;
  created_at: string;
}

export interface FactorVersionSummary {
  id: string;
  name: string;
  family: string;
  source_dependencies: Array<"price_volume" | "market" | "sec" | "news_ai">;
  expected_direction: -1 | 1;
  primary_horizon: 1 | 5 | 20 | 60;
  code_checksum: string;
  parent_factor_version_id: string | null;
  created_by_run_id: string | null;
  created_at: string;
  latest_evaluation: FactorEvaluation | null;
}

export interface FactorVersionDetail {
  version: FactorVersionSummary;
  expression: Record<string, unknown>;
  observation_policy: {
    as_of: "session_close";
    lag_sessions: 1;
    missing: null;
  };
  evaluations: FactorEvaluation[];
}

export type FactorLifecycleState =
  | "pending_backtest"
  | "backtest_running"
  | "qualified_not_active"
  | "strategy_candidate"
  | "shadow"
  | "active"
  | "blocked"
  | "failed"
  | "rejected"
  | "inconclusive"
  | "degraded"
  | "suspended"
  | "retired";

export interface FactorEvidence {
  factor_version_id: string;
  lifecycle_state: FactorLifecycleState;
  semantic_trial_count: number;
  first_hard_failure: string | null;
  analytics: Record<string, unknown>;
  equity: Array<{
    session: string;
    candidate: number;
    SPY: number | null;
    investable_equal_weight: number | null;
  }>;
  partitions: Array<{
    partition: "full" | "walk_forward_1" | "walk_forward_2" | "walk_forward_3" | "walk_forward_4" | "walk_forward_5" | "final_holdout";
    start_session: string;
    end_session: string;
    metrics: Record<string, unknown>;
    checksum: string;
  }>;
  benchmarks: ["SPY", "investable_equal_weight"];
  strategy_version_id: string | null;
  backtest_id: string | null;
  backtest_trial_id: string | null;
}

export interface FactorVersionPage {
  items: FactorVersionSummary[];
  next_cursor: string | null;
}

export interface FactorEvaluationPage {
  items: FactorEvaluation[];
  next_cursor: string | null;
}

export type FactorDiscoveryCandidateState =
  | "registered"
  | "development_running"
  | "development_completed"
  | "judge_locked"
  | "qualified"
  | "rejected"
  | "blocked"
  | "failed";

export interface FactorDiscoveryCandidate {
  id: string;
  sequence: number;
  name: string;
  family: string;
  factor_version_id: string;
  trial_attempt_id: string;
  recipe_checksum: string;
  state: FactorDiscoveryCandidateState;
  development_evaluation_id: string | null;
  evaluation_id: string | null;
  safe_failure_code: string | null;
  checksum: string;
}

export interface FactorDiscoveryBatch {
  id: string;
  template_id: "northstar-public-evidence-ten-v1";
  template_checksum: string;
  context_snapshot_id: string;
  state: "registered" | "running" | "completed" | "partial" | "failed";
  counts: { qualified: number; rejected: number; blocked: number; failed: number };
  candidates: FactorDiscoveryCandidate[];
  blend: {
    state: "created" | "blocked_insufficient_families" | "blocked_evidence_incomplete" | "blocked_strategy_validation_failed";
    included_factor_ids: string[];
    weights: Record<string, number>;
    excluded: Record<string, string>;
    correlation_evidence_checksum: string | null;
    source_evaluation_ids: string[];
    source_evaluations: Record<string, string>;
    development_sessions_checksum: string | null;
    safe_failure_code: string | null;
    checksum: string;
  } | null;
  challenger_strategy_version_id: string | null;
  strategy_lifecycle_state: string | null;
  backtest_id: string | null;
  strategy_failure_code: string | null;
  checksum: string;
  created_at: string;
}

export interface FactorDiscoveryBatchPage {
  items: FactorDiscoveryBatch[];
  next_cursor: string | null;
}

export type ActivationWarning =
  | "short_shadow_history"
  | "optional_provider_coverage"
  | "large_holding_change"
  | "small_regime_sample";

export type StrategyGateCode =
  | "positive_holdout_sharpe"
  | "sharpe_improvement"
  | "net_return_improvement"
  | "drawdown_tolerance"
  | "walk_forward_majority"
  | "cost_30bps_ir"
  | "stress_50bps"
  | "delay_resilience"
  | "breakeven_cost"
  | "adv_capacity"
  | "portfolio_validity"
  | "deflated_sharpe";

export interface StrategyGate {
  code: StrategyGateCode;
  state: "passed" | "failed";
  actual: number | null;
  threshold: number;
  reason: string;
}

export interface StrategyPromotionMetrics {
  holdout_sharpe: number | null;
  holdout_sharpe_gain: number | null;
  holdout_net_return_gain: number | null;
  drawdown_degradation: number | null;
  better_fold_ratio: number | null;
  cost_30bps_ir: number | null;
  stress_holdout_return: number | null;
  delayed_excess_return: number | null;
  breakeven_cost_multiple: number | null;
  maximum_adv_participation: number | null;
  portfolio_valid: 0 | 1 | null;
  deflated_sharpe_probability: number | null;
}

export type BacktestScenarioCode =
  | "base_open"
  | "cost_30"
  | "cost_50"
  | "next_vwap"
  | "delay_one_session";

export interface BacktestScenario {
  code: BacktestScenarioCode;
  status: "completed" | "unavailable";
  reason_code: string | null;
  full_checksum: string;
  fold_checksums: string[];
  holdout_checksum: string;
  formal_full_checksum: string;
  formal_fold_checksums: string[];
  formal_holdout_checksum: string;
}

export type StrategyVersionStatus =
  | "formal"
  | "reference"
  | "pending"
  | "candidate"
  | "validating"
  | "rejected"
  | "shadow"
  | "paper_ready"
  | "retired"
  | "rollback_pending";

export interface StrategyVersionSummary {
  id: string;
  parent_version_id: string | null;
  target_size: number;
  rebalance_rule: "weekly" | "biweekly" | "monthly";
  hard_risk_policy_id: "northstar-hard-risk-v1";
  created_by_run_id: string | null;
  content_checksum: string;
  created_at: string;
  status: StrategyVersionStatus;
  backtest_id: string | null;
  gates: StrategyGate[];
  required_warnings: ActivationWarning[];
  activation_eligible: boolean;
  failure: ResearchFailure | null;
}

export interface StrategyFactor {
  factor_version_id: string;
  weight: number;
  direction: -1 | 1;
  transform: { operator: "identity" };
  missing_policy: { missing: null };
}

export interface StrategyEvent {
  id: string;
  strategy_version_id: string;
  event_type:
    | "created"
    | "validation_started"
    | "validation_failed"
    | "shadow_started"
    | "paper_ready"
    | "activation_requested"
    | "activated"
    | "superseded"
    | "rejected"
    | "rollback_requested"
    | "reactivated";
  actor_type: "system" | "agent" | "user";
  actor_id: string | null;
  created_at: string;
}

export interface StrategyVersionDetail {
  version: StrategyVersionSummary;
  factors: StrategyFactor[];
  events: StrategyEvent[];
  scenarios: BacktestScenario[];
  metrics: StrategyPromotionMetrics | null;
}

export interface StrategyVersionPage {
  items: StrategyVersionSummary[];
  next_cursor: string | null;
}

export interface StrategyVersionDiff {
  formal_strategy_version_id: string;
  candidate_strategy_version_id: string;
  factor_changes: Array<{
    factor_version_id: string;
    formal_weight: number | null;
    candidate_weight: number | null;
    formal_direction: -1 | 1 | null;
    candidate_direction: -1 | 1 | null;
  }>;
  target_size: { formal: number; candidate: number };
  rebalance_rule: { formal: string; candidate: string };
  holdings: {
    formal: Array<{ ticker: string; weight: number }>;
    candidate: Array<{ ticker: string; weight: number }>;
  };
  cash: { formal: number; candidate: number };
  turnover: { formal: number; candidate: number };
  evidence_checksum: string;
}

export interface ActiveStrategy {
  mode: "live";
  strategy_version_id: string;
  activation_event_id: string;
  activation_id: string;
  rollback_eligible: boolean;
  lock_version: number;
  updated_at: string;
}

export interface StrategyActivation {
  id: string;
  mode: "live";
  strategy_version_id: string;
  replaced_strategy_version_id: string | null;
  request_event_id: string | null;
  approved_by: string;
  approved_at: string;
  evidence_checksum: string;
  effective_snapshot_id: string | null;
  effective_signal_batch_id: string | null;
  rollback_of_activation_id: string | null;
  state: "pending" | "activated" | "failed" | "cancelled" | "superseded";
  warnings: ActivationWarning[];
  note: string;
  idempotency_key: string;
  safe_error: ResearchFailure | null;
  created_at: string;
  activated_at: string | null;
}

export interface ResearchOverview {
  active_strategy: ActiveStrategy;
  pending_activation: StrategyActivation | null;
  factors: FactorVersionSummary[];
  strategies: StrategyVersionSummary[];
}

export interface StrategyActivationInput {
  warnings: ActivationWarning[];
  note: string;
  idempotency_key: string;
}

export interface StrategyRollbackInput {
  note: string;
  idempotency_key: string;
}

export interface VersionedBacktestInput {
  strategy_version_id: string;
  context_snapshot_id: string;
  protocol: "exploration" | "promotion";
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
