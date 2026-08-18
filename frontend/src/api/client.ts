import type {
  AiResearchAnalyst,
  AiResearchHistoryItem,
  AiResearchHistoryPage,
  AiResearchHistoryRequest,
  AiResearchHistorySummary,
  AiResearchRequest,
  AiResearchResult,
  AiResearchStatus,
  BacktestSummary,
  DataMode,
  DataStatus,
  EquityPoint,
  ErrorBody,
  Experiment,
  FactorStudy,
  HealthResponse,
  HoldingSyncStage,
  HoldingSyncState,
  MarketOverview,
  PortfolioAnalysis,
  PortfolioHoldingSync,
  PortfolioInput,
  PortfolioImportResult,
  PriceBar,
  QuantResearchAccepted,
  QuantResearchCreateInput,
  QuantResearchHistoryPage,
  QuantResearchReport,
  QuantResearchRun,
  QuantResearchRunState,
  QuantResearchTimelineItem,
  ProviderHealth,
  ProviderStatusResponse,
  QuotesResponse,
  RealtimeQuote,
  MarketAlert,
  NewsAiAnalysis,
  NewsAiState,
  NewsAnalysisPayload,
  NewsEventDetail,
  NewsEventFilters,
  NewsEventPage,
  NewsEventSummary,
  NewsEventType,
  NewsHorizon,
  NewsImpactDirection,
  NewsImportance,
  NewsProviderState,
  NewsRunFailureState,
  NewsRunStatus,
  NewsRunSummary,
  NewsSafeError,
  NewsSafeErrorCode,
  NewsScope,
  NewsSnapshotSummary,
  NewsSourceSummary,
  NewsStatus,
  NewsSummaryAi,
  NewsVersionSummary,
  ResearchNote,
  Run,
  SafeHoldingError,
  Screening,
  ScreeningRow,
  SignalBatch,
  StockDetail,
  StrategyEvidence,
  TodayDecision,
} from "./contracts";

type Fetcher = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
    public readonly details: Record<string, unknown> = {},
    public readonly retryable = false,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

function requiredObject(value: unknown, label: string): asserts value is Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new ApiError(500, "invalid_response", `${label} response is not an object.`);
  }
}

function requiredExactObject(
  value: unknown,
  label: string,
  allowedKeys: ReadonlySet<string>,
): asserts value is Record<string, unknown> {
  requiredObject(value, label);
  if (Object.keys(value).some((key) => !allowedKeys.has(key))) {
    throw new ApiError(500, "invalid_response", `${label} contains an unknown field.`);
  }
}

function requiredArray(value: unknown, label: string): unknown[] {
  if (!Array.isArray(value)) {
    throw new ApiError(500, "invalid_response", `${label} is not an array.`);
  }
  return value;
}

function requiredString(value: unknown, label: string): string {
  if (typeof value !== "string") {
    throw new ApiError(500, "invalid_response", `${label} is not a string.`);
  }
  return value;
}

function requiredNumber(value: unknown, label: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    throw new ApiError(500, "invalid_response", `${label} is not a finite number.`);
  }
  return value;
}

function requiredInteger(value: unknown, label: string): number {
  const number = requiredNumber(value, label);
  if (!Number.isInteger(number)) {
    throw new ApiError(500, "invalid_response", `${label} is not an integer.`);
  }
  return number;
}

function requiredEnum<T extends string>(
  value: unknown,
  label: string,
  allowed: ReadonlySet<T>,
): T {
  const item = requiredString(value, label);
  if (!(allowed as ReadonlySet<string>).has(item)) {
    throw new ApiError(500, "invalid_response", `${label} contains an unknown value.`);
  }
  return item as T;
}

function nullableString(value: unknown, label: string): string | null {
  return value === null ? null : requiredString(value, label);
}

function requiredBoolean(value: unknown, label: string): boolean {
  if (typeof value !== "boolean") {
    throw new ApiError(500, "invalid_response", `${label} is not a boolean.`);
  }
  return value;
}

function nullableNumber(value: unknown, label: string): number | null {
  return value === null ? null : requiredNumber(value, label);
}

const DATA_MODES = new Set<DataMode>(["demo", "live"]);
const HOLDING_SYNC_STAGES = new Set<HoldingSyncStage>([
  "validating",
  "prices",
  "fundamentals",
  "news",
  "decision",
  "complete",
]);
const HOLDING_SYNC_STATES = new Set<HoldingSyncState>([
  "queued",
  "running",
  "ready",
  "partial",
  "failed",
]);
const HOLDING_ERROR_CODES = new Set<SafeHoldingError["code"]>([
  "invalid_ticker",
  "inactive_listing",
  "identity_unavailable",
  "history_unavailable",
  "history_insufficient",
  "fundamentals_unavailable",
  "news_unavailable",
  "decision_unavailable",
  "sync_interrupted",
  "sync_failed",
]);
const HOLDING_ERROR_RETRYABLE: Readonly<Record<SafeHoldingError["code"], boolean>> = {
  invalid_ticker: false,
  inactive_listing: false,
  identity_unavailable: true,
  history_unavailable: true,
  history_insufficient: false,
  fundamentals_unavailable: true,
  news_unavailable: true,
  decision_unavailable: true,
  sync_interrupted: true,
  sync_failed: false,
};
const NEWS_IMPORTANCES = new Set<NewsImportance>([
  "critical",
  "high",
  "normal",
  "low_confidence",
]);
const NEWS_EVENT_TYPES = new Set<NewsEventType>([
  "sec_filing",
  "earnings",
  "guidance",
  "merger",
  "regulatory",
  "product",
  "management",
  "macro",
  "recall",
  "market",
  "other",
]);
const NEWS_PROVIDER_STATES = new Set<NewsProviderState>([
  "healthy",
  "pending",
  "degraded",
  "unavailable",
  "unconfigured",
]);
const NEWS_RUN_STATUSES = new Set<NewsRunStatus>([
  "running",
  "succeeded",
  "partial",
  "failed",
  "skipped",
]);
const NEWS_SCOPES = new Set<NewsScope>(["all", "holdings", "top30"]);
const NEWS_AI_STATES = new Set<NewsAiState>(["succeeded", "failed"]);
const NEWS_IMPACT_DIRECTIONS = new Set<NewsImpactDirection>([
  "positive",
  "negative",
  "mixed",
  "uncertain",
]);
const NEWS_HORIZONS = new Set<NewsHorizon>(["intraday", "days", "weeks", "long_term"]);
const NEWS_MARKET_PHASES = new Set<NewsStatus["market_phase"]>([
  "pre_market",
  "regular",
  "after_hours",
  "closed",
]);
const NEWS_UPCOMING_STATES = new Set<NewsStatus["upcoming_earnings"]["state"]>([
  "available",
  "unavailable",
]);
const NEWS_RUN_PHASES = new Set<NewsRunSummary["phase"]>(["fixed", "incremental"]);
const NEWS_RUN_FAILURE_STATES = new Set<NewsRunFailureState>([
  "failed",
  "unavailable",
  "rate_limited",
  "degraded",
]);
const NEWS_SAFE_ERROR_CODES = new Set<NewsSafeErrorCode>([
  "invalid_ai_response",
  "ai_auth_failed",
  "ai_rate_limited",
  "ai_unavailable",
  "ai_request_failed",
  "ai_analysis_failed",
]);
const NEWS_SAFE_ERROR_RETRYABLE: Readonly<Record<NewsSafeErrorCode, boolean>> = {
  invalid_ai_response: false,
  ai_auth_failed: false,
  ai_rate_limited: true,
  ai_unavailable: true,
  ai_request_failed: false,
  ai_analysis_failed: false,
};

function decodeDataMode(value: unknown, label: string): DataMode {
  return requiredEnum(value, label, DATA_MODES);
}

function decodeNewsImportance(value: unknown, label: string): NewsImportance {
  return requiredEnum(value, label, NEWS_IMPORTANCES);
}

function decodeNewsEventType(value: unknown, label: string): NewsEventType {
  return requiredEnum(value, label, NEWS_EVENT_TYPES);
}

function decodeNullableEnum<T extends string>(
  value: unknown,
  label: string,
  allowed: ReadonlySet<T>,
): T | null {
  return value === null ? null : requiredEnum<T>(value, label, allowed);
}

function decodeNewsSummaryAi(value: unknown): NewsSummaryAi | null {
  if (value === null) return null;
  requiredObject(value, "news event.ai");
  return {
    state: requiredEnum(value.state, "news event.ai.state", NEWS_AI_STATES),
    summary_zh: nullableString(value.summary_zh, "news event.ai.summary_zh"),
    impact_direction: decodeNullableEnum(
      value.impact_direction,
      "news event.ai.impact_direction",
      NEWS_IMPACT_DIRECTIONS,
    ),
    horizon: decodeNullableEnum(value.horizon, "news event.ai.horizon", NEWS_HORIZONS),
    created_at: requiredString(value.created_at, "news event.ai.created_at"),
  };
}

function decodeNewsEventSummary(value: unknown): NewsEventSummary {
  requiredObject(value, "news event");
  return {
    id: requiredString(value.id, "news event.id"),
    cluster_id: requiredString(value.cluster_id, "news event.cluster_id"),
    version: requiredInteger(value.version, "news event.version"),
    title: requiredString(value.title, "news event.title"),
    summary: nullableString(value.summary, "news event.summary"),
    event_type: decodeNewsEventType(value.event_type, "news event.event_type"),
    importance: decodeNewsImportance(value.importance, "news event.importance"),
    importance_score: requiredInteger(value.importance_score, "news event.importance_score"),
    importance_reasons: requiredArray(
      value.importance_reasons,
      "news event.importance_reasons",
    ).map((reason) => {
      requiredObject(reason, "news event.importance_reason");
      return {
        rule: requiredString(reason.rule, "news event.importance_reason.rule"),
        points: requiredInteger(reason.points, "news event.importance_reason.points"),
        reason: requiredString(reason.reason, "news event.importance_reason.reason"),
      };
    }),
    official: requiredBoolean(value.official, "news event.official"),
    conflicting_sources: requiredBoolean(
      value.conflicting_sources,
      "news event.conflicting_sources",
    ),
    low_confidence: requiredBoolean(value.low_confidence, "news event.low_confidence"),
    published_at: requiredString(value.published_at, "news event.published_at"),
    event_at: nullableString(value.event_at, "news event.event_at"),
    first_seen_at: requiredString(value.first_seen_at, "news event.first_seen_at"),
    last_seen_at: requiredString(value.last_seen_at, "news event.last_seen_at"),
    symbols: requiredArray(value.symbols, "news event.symbols").map((symbol) => {
      requiredObject(symbol, "news event.symbol");
      return {
        ticker: requiredString(symbol.ticker, "news event.symbol.ticker"),
        confidence: requiredNumber(symbol.confidence, "news event.symbol.confidence"),
        match_basis: requiredString(symbol.match_basis, "news event.symbol.match_basis"),
        is_holding: requiredBoolean(symbol.is_holding, "news event.symbol.is_holding"),
        is_top30: requiredBoolean(symbol.is_top30, "news event.symbol.is_top30"),
      };
    }),
    source_count: requiredInteger(value.source_count, "news event.source_count"),
    ai: decodeNewsSummaryAi(value.ai),
  };
}

function decodeNewsSnapshot(value: unknown): NewsSnapshotSummary {
  requiredObject(value, "news snapshot");
  return {
    mode: decodeDataMode(value.mode, "news snapshot.mode"),
    universe_id: nullableString(value.universe_id, "news snapshot.universe_id"),
    universe_source: requiredString(value.universe_source, "news snapshot.universe_source"),
    screening_id: nullableString(value.screening_id, "news snapshot.screening_id"),
    market_snapshot_id: nullableString(
      value.market_snapshot_id,
      "news snapshot.market_snapshot_id",
    ),
    created_at: nullableString(value.created_at, "news snapshot.created_at"),
    universe_count: requiredInteger(value.universe_count, "news snapshot.universe_count"),
    holding_count: requiredInteger(value.holding_count, "news snapshot.holding_count"),
  };
}

function decodeNewsEventPage(value: unknown): NewsEventPage {
  requiredObject(value, "news events");
  return {
    items: requiredArray(value.items, "news events.items").map(decodeNewsEventSummary),
    next_cursor: nullableString(value.next_cursor, "news events.next_cursor"),
    snapshot: decodeNewsSnapshot(value.snapshot),
  };
}

function decodeNewsSource(value: unknown): NewsSourceSummary {
  requiredObject(value, "news source");
  return {
    id: requiredString(value.id, "news source.id"),
    provider: requiredString(value.provider, "news source.provider"),
    source_name: requiredString(value.source_name, "news source.source_name"),
    url: requiredString(value.url, "news source.url"),
    title: requiredString(value.title, "news source.title"),
    excerpt: nullableString(value.excerpt, "news source.excerpt"),
    published_at: requiredString(value.published_at, "news source.published_at"),
    event_at: nullableString(value.event_at, "news source.event_at"),
    is_official: requiredBoolean(value.is_official, "news source.is_official"),
  };
}

function decodeNewsVersion(value: unknown): NewsVersionSummary {
  requiredObject(value, "news version");
  return {
    id: requiredString(value.id, "news version.id"),
    version: requiredInteger(value.version, "news version.version"),
    title: requiredString(value.title, "news version.title"),
    event_type: decodeNewsEventType(value.event_type, "news version.event_type"),
    importance: decodeNewsImportance(value.importance, "news version.importance"),
    importance_score: requiredInteger(value.importance_score, "news version.importance_score"),
    published_at: requiredString(value.published_at, "news version.published_at"),
    created_at: requiredString(value.created_at, "news version.created_at"),
  };
}

function decodeNonblankStrings(value: unknown, label: string, maximum: number): string[] {
  const items = requiredArray(value, label);
  if (items.length > maximum) {
    throw new ApiError(500, "invalid_response", `${label} contains too many items.`);
  }
  return items.map((item, index) => {
    const text = requiredString(item, `${label}[${index}]`);
    if (!text.trim()) {
      throw new ApiError(500, "invalid_response", `${label}[${index}] is blank.`);
    }
    return text;
  });
}

function decodeNewsAnalysisPayload(value: unknown): NewsAnalysisPayload {
  requiredObject(value, "news analysis payload");
  const summary = requiredString(value.summary_zh, "news analysis payload.summary_zh");
  if (!summary.trim() || [...summary].length > 800) {
    throw new ApiError(500, "invalid_response", "news analysis payload.summary_zh is invalid.");
  }
  return {
    summary_zh: summary,
    confirmed_facts: decodeNonblankStrings(
      value.confirmed_facts,
      "news analysis payload.confirmed_facts",
      12,
    ),
    impact_direction: requiredEnum(
      value.impact_direction,
      "news analysis payload.impact_direction",
      NEWS_IMPACT_DIRECTIONS,
    ),
    horizon: requiredEnum(value.horizon, "news analysis payload.horizon", NEWS_HORIZONS),
    catalysts: decodeNonblankStrings(value.catalysts, "news analysis payload.catalysts", 10),
    risks: decodeNonblankStrings(value.risks, "news analysis payload.risks", 10),
    uncertainties: decodeNonblankStrings(
      value.uncertainties,
      "news analysis payload.uncertainties",
      10,
    ),
    needs_human_review: decodeNonblankStrings(
      value.needs_human_review,
      "news analysis payload.needs_human_review",
      10,
    ),
  };
}

function decodeNewsSafeError(value: unknown): NewsSafeError | null {
  if (value === null) return null;
  requiredObject(value, "news analysis.safe_error");
  const code = requiredEnum<NewsSafeErrorCode>(
    value.code,
    "news analysis.safe_error.code",
    NEWS_SAFE_ERROR_CODES,
  );
  const retryable = requiredBoolean(value.retryable, "news analysis.safe_error.retryable");
  if (NEWS_SAFE_ERROR_RETRYABLE[code] !== retryable) {
    throw new ApiError(500, "invalid_response", "news analysis.safe_error pair is invalid.");
  }
  return { code, retryable };
}

function decodeNewsAiAnalysis(value: unknown): NewsAiAnalysis | null {
  if (value === null) return null;
  requiredObject(value, "news analysis");
  const state = requiredEnum<NewsAiState>(value.state, "news analysis.state", NEWS_AI_STATES);
  const analysis = value.analysis === null ? null : decodeNewsAnalysisPayload(value.analysis);
  const safeError = decodeNewsSafeError(value.safe_error);
  if (
    (state === "succeeded" && (analysis === null || safeError !== null)) ||
    (state === "failed" && (analysis !== null || safeError === null))
  ) {
    throw new ApiError(500, "invalid_response", "news analysis state payload is invalid.");
  }
  return {
    id: requiredString(value.id, "news analysis.id"),
    event_id: requiredString(value.event_id, "news analysis.event_id"),
    event_version: requiredInteger(value.event_version, "news analysis.event_version"),
    prompt_version: requiredString(value.prompt_version, "news analysis.prompt_version"),
    model: requiredString(value.model, "news analysis.model"),
    state,
    analysis,
    safe_error: safeError,
    created_at: requiredString(value.created_at, "news analysis.created_at"),
  };
}

function decodeNewsEventDetail(value: unknown): NewsEventDetail {
  requiredObject(value, "news event detail");
  return {
    ...decodeNewsEventSummary(value),
    sources: requiredArray(value.sources, "news event detail.sources").map(decodeNewsSource),
    versions: requiredArray(value.versions, "news event detail.versions").map(
      decodeNewsVersion,
    ),
    ai_analysis: decodeNewsAiAnalysis(value.ai_analysis),
  };
}

function decodeNewsStatus(value: unknown): NewsStatus {
  requiredObject(value, "news status");
  requiredObject(value.next_fixed_slot, "news status.next_fixed_slot");
  requiredObject(value.coverage, "news status.coverage");
  requiredObject(value.upcoming_earnings, "news status.upcoming_earnings");
  return {
    mode: decodeDataMode(value.mode, "news status.mode"),
    market_phase: requiredEnum(
      value.market_phase,
      "news status.market_phase",
      NEWS_MARKET_PHASES,
    ),
    generated_at: requiredString(value.generated_at, "news status.generated_at"),
    last_successful_snapshot:
      value.last_successful_snapshot === null
        ? null
        : decodeNewsSnapshot(value.last_successful_snapshot),
    next_fixed_slot: {
      name: requiredString(value.next_fixed_slot.name, "news status.next_fixed_slot.name"),
      scheduled_for: requiredString(
        value.next_fixed_slot.scheduled_for,
        "news status.next_fixed_slot.scheduled_for",
      ),
    },
    stale_age_seconds: nullableNumber(value.stale_age_seconds, "news status.stale_age_seconds"),
    coverage: {
      universe_count: requiredInteger(
        value.coverage.universe_count,
        "news status.coverage.universe_count",
      ),
      symbols_checked: requiredInteger(
        value.coverage.symbols_checked,
        "news status.coverage.symbols_checked",
      ),
      symbols_pending: requiredInteger(
        value.coverage.symbols_pending,
        "news status.coverage.symbols_pending",
      ),
    },
    sources: requiredArray(value.sources, "news status.sources").map((source) => {
      requiredObject(source, "news status.source");
      return {
        provider: requiredString(source.provider, "news status.source.provider"),
        configured: requiredBoolean(source.configured, "news status.source.configured"),
        state: requiredEnum(source.state, "news status.source.state", NEWS_PROVIDER_STATES),
        last_success_at: nullableString(
          source.last_success_at,
          "news status.source.last_success_at",
        ),
        retry_after: nullableString(source.retry_after, "news status.source.retry_after"),
        message: requiredString(source.message, "news status.source.message"),
      };
    }),
    upcoming_earnings: {
      state: requiredEnum(
        value.upcoming_earnings.state,
        "news status.upcoming_earnings.state",
        NEWS_UPCOMING_STATES,
      ),
      count: requiredInteger(
        value.upcoming_earnings.count,
        "news status.upcoming_earnings.count",
      ),
      items: requiredArray(
        value.upcoming_earnings.items,
        "news status.upcoming_earnings.items",
      ).map((item) => {
        requiredObject(item, "news status.upcoming item");
        return {
          id: requiredString(item.id, "news status.upcoming item.id"),
          title: requiredString(item.title, "news status.upcoming item.title"),
          event_type: decodeNewsEventType(
            item.event_type,
            "news status.upcoming item.event_type",
          ),
          event_at: requiredString(item.event_at, "news status.upcoming item.event_at"),
          symbols: requiredArray(item.symbols, "news status.upcoming item.symbols").map(
            (symbol) => requiredString(symbol, "news status.upcoming item.symbol"),
          ),
        };
      }),
    },
    event_count: requiredInteger(value.event_count, "news status.event_count"),
  };
}

function decodeNewsRun(value: unknown): NewsRunSummary {
  requiredObject(value, "news run");
  const errorSummary = value.error_summary;
  let decodedError: NewsRunSummary["error_summary"] = null;
  if (errorSummary !== null) {
    requiredObject(errorSummary, "news run.error_summary");
    const failures = requiredArray(errorSummary.failures, "news run.error_summary.failures");
    if (failures.length === 0) {
      throw new ApiError(500, "invalid_response", "news run.error_summary.failures is empty.");
    }
    decodedError = {
      failures: failures.map((failure) => {
        requiredObject(failure, "news run failure");
        return {
          provider: requiredString(failure.provider, "news run failure.provider"),
          provider_state: requiredEnum(
            failure.provider_state,
            "news run failure.provider_state",
            NEWS_RUN_FAILURE_STATES,
          ),
        };
      }),
    };
  }
  return {
    id: requiredString(value.id, "news run.id"),
    phase: requiredEnum(value.phase, "news run.phase", NEWS_RUN_PHASES),
    mode: decodeDataMode(value.mode, "news run.mode"),
    slot: requiredString(value.slot, "news run.slot"),
    scheduled_for: nullableString(value.scheduled_for, "news run.scheduled_for"),
    started_at: requiredString(value.started_at, "news run.started_at"),
    completed_at: nullableString(value.completed_at, "news run.completed_at"),
    status: requiredEnum(value.status, "news run.status", NEWS_RUN_STATUSES),
    universe_id: requiredString(value.universe_id, "news run.universe_id"),
    requested_providers: requiredArray(
      value.requested_providers,
      "news run.requested_providers",
    ).map((provider) => requiredString(provider, "news run.requested_provider")),
    source_count: requiredInteger(value.source_count, "news run.source_count"),
    event_count: requiredInteger(value.event_count, "news run.event_count"),
    symbol_count: requiredInteger(value.symbol_count, "news run.symbol_count"),
    unmatched_count: requiredInteger(value.unmatched_count, "news run.unmatched_count"),
    report_id: nullableString(value.report_id, "news run.report_id"),
    error_summary: decodedError,
  };
}

function validateNewsFilters(filters: NewsEventFilters) {
  if (filters.importance !== undefined) {
    requiredArray(filters.importance, "news filters.importance").forEach((value) =>
      decodeNewsImportance(value, "news filters.importance"),
    );
  }
  if (filters.event_type !== undefined) {
    requiredArray(filters.event_type, "news filters.event_type").forEach((value) =>
      decodeNewsEventType(value, "news filters.event_type"),
    );
  }
  if (filters.scope !== undefined) {
    requiredEnum(filters.scope, "news filters.scope", NEWS_SCOPES);
  }
  if (filters.ai_state !== undefined) {
    requiredEnum(filters.ai_state, "news filters.ai_state", NEWS_AI_STATES);
  }
  if (filters.official_only !== undefined) {
    requiredBoolean(filters.official_only, "news filters.official_only");
  }
  if (filters.limit !== undefined) requiredInteger(filters.limit, "news filters.limit");
  if (filters.symbol !== undefined) requiredString(filters.symbol, "news filters.symbol");
  if (filters.cursor !== undefined) requiredString(filters.cursor, "news filters.cursor");
}

const RUN_STATES = new Set<Run["state"]>(["queued", "running", "succeeded", "failed"]);
const QUANT_RESEARCH_STATES = new Set<QuantResearchRunState>([
  "queued",
  "running",
  "awaiting_approval",
  "paused",
  "stopped_early",
  "succeeded",
  "rejected",
  "cancelled",
  "failed",
]);
const EVIDENCE_STRATEGIES = new Set<StrategyEvidence["strategy"]>([
  "price-baseline-v2",
  "current-multifactor-v2",
]);
const EVIDENCE_STATUSES = new Set<StrategyEvidence["status"]>([
  "blocked",
  "unvalidated",
  "research_only",
  "paper_ready",
]);
const EVIDENCE_CHECK_STATES = new Set<StrategyEvidence["checks"][number]["state"]>([
  "passed",
  "failed",
  "limited",
]);

function decodeGenericRun(value: unknown): Run {
  requiredObject(value, "run");
  let error: ErrorBody | null = null;
  if (value.error !== null) {
    requiredObject(value.error, "run.error");
    requiredObject(value.error.details, "run.error.details");
    error = {
      code: requiredString(value.error.code, "run.error.code"),
      message: requiredString(value.error.message, "run.error.message"),
      details: {},
      retryable: requiredBoolean(value.error.retryable, "run.error.retryable"),
    };
  }
  return {
    id: requiredString(value.id, "run.id"),
    kind: requiredString(value.kind, "run.kind"),
    state: requiredEnum(value.state, "run.state", RUN_STATES),
    progress: requiredNumber(value.progress, "run.progress"),
    result_id: nullableString(value.result_id, "run.result_id"),
    error,
  };
}

function decodeQuantResearchAccepted(value: unknown): QuantResearchAccepted {
  requiredExactObject(value, "quantitative research accepted", new Set(["run_id", "state"]));
  return {
    run_id: requiredString(value.run_id, "quantitative research accepted.run_id"),
    state: requiredEnum(
      value.state,
      "quantitative research accepted.state",
      QUANT_RESEARCH_STATES,
    ),
  };
}

function decodeQuantResearchError(value: unknown): ErrorBody | null {
  if (value === null) return null;
  requiredObject(value, "quantitative research run.error");
  requiredObject(value.details, "quantitative research run.error.details");
  return {
    code: requiredString(value.code, "quantitative research run.error.code"),
    message: requiredString(value.message, "quantitative research run.error.message"),
    details: {},
    retryable: requiredBoolean(value.retryable, "quantitative research run.error.retryable"),
  };
}

function decodeQuantResearchReport(value: unknown): QuantResearchReport | null {
  if (value === null) return null;
  requiredObject(value, "quantitative research run.report");
  return {
    conclusion: requiredString(value.conclusion, "quantitative research run.report.conclusion"),
    factor_version_ids: requiredArray(
      value.factor_version_ids,
      "quantitative research run.report.factor_version_ids",
    ).map((item, index) => requiredString(
      item,
      `quantitative research run.report.factor_version_ids[${index}]`,
    )),
    evaluation_ids: requiredArray(
      value.evaluation_ids,
      "quantitative research run.report.evaluation_ids",
    ).map((item, index) => requiredString(
      item,
      `quantitative research run.report.evaluation_ids[${index}]`,
    )),
    strategy_version_id: nullableString(
      value.strategy_version_id,
      "quantitative research run.report.strategy_version_id",
    ),
  };
}

function decodeQuantResearchRun(value: unknown): QuantResearchRun {
  requiredObject(value, "quantitative research run");
  let context: QuantResearchRun["context"] = null;
  if (value.context !== null) {
    requiredObject(value.context, "quantitative research run.context");
    const mode = requiredString(value.context.mode, "quantitative research run.context.mode");
    if (mode !== "live") {
      throw new ApiError(500, "invalid_response", "quantitative research context is not LIVE.");
    }
    context = {
      id: requiredString(value.context.id, "quantitative research run.context.id"),
      checksum: requiredString(
        value.context.checksum,
        "quantitative research run.context.checksum",
      ),
      mode,
      snapshot_id: requiredString(
        value.context.snapshot_id,
        "quantitative research run.context.snapshot_id",
      ),
      strategy_id: requiredString(
        value.context.strategy_id,
        "quantitative research run.context.strategy_id",
      ),
      latest_session: nullableString(
        value.context.latest_session,
        "quantitative research run.context.latest_session",
      ),
    };
  }
  const mode = requiredString(value.mode, "quantitative research run.mode");
  if (mode !== "live") {
    throw new ApiError(500, "invalid_response", "quantitative research run is not LIVE.");
  }
  const maxRounds = requiredInteger(value.max_rounds, "quantitative research run.max_rounds");
  const completedRounds = requiredInteger(
    value.completed_rounds,
    "quantitative research run.completed_rounds",
  );
  if (maxRounds < 3 || maxRounds > 20 || completedRounds < 0 || completedRounds > maxRounds) {
    throw new ApiError(500, "invalid_response", "quantitative research round counts are invalid.");
  }
  return {
    id: requiredString(value.id, "quantitative research run.id"),
    mode,
    question: requiredString(value.question, "quantitative research run.question"),
    max_rounds: maxRounds,
    include_trading_reports: requiredBoolean(
      value.include_trading_reports,
      "quantitative research run.include_trading_reports",
    ),
    state: requiredEnum(value.state, "quantitative research run.state", QUANT_RESEARCH_STATES),
    current_node: requiredString(
      value.current_node,
      "quantitative research run.current_node",
    ),
    completed_rounds: completedRounds,
    campaign_id: nullableString(
      value.campaign_id,
      "quantitative research run.campaign_id",
    ),
    stop_reason: nullableString(
      value.stop_reason,
      "quantitative research run.stop_reason",
    ),
    context,
    error: decodeQuantResearchError(value.error),
    report: decodeQuantResearchReport(value.report),
    formal_factor_version_ids: requiredArray(
      value.formal_factor_version_ids,
      "quantitative research run.formal_factor_version_ids",
    ).map((item, index) => requiredString(
      item,
      `quantitative research run.formal_factor_version_ids[${index}]`,
    )),
    formal_evaluation_ids: requiredArray(
      value.formal_evaluation_ids,
      "quantitative research run.formal_evaluation_ids",
    ).map((item, index) => requiredString(
      item,
      `quantitative research run.formal_evaluation_ids[${index}]`,
    )),
    formal_strategy_version_id: nullableString(
      value.formal_strategy_version_id,
      "quantitative research run.formal_strategy_version_id",
    ),
    created_at: requiredString(value.created_at, "quantitative research run.created_at"),
    updated_at: requiredString(value.updated_at, "quantitative research run.updated_at"),
  };
}

function decodeQuantResearchTimelineItem(value: unknown): QuantResearchTimelineItem {
  requiredObject(value, "quantitative research timeline item");
  requiredObject(value.evidence, "quantitative research timeline item.evidence");
  return {
    id: requiredString(value.id, "quantitative research timeline item.id"),
    sequence: requiredInteger(value.sequence, "quantitative research timeline item.sequence"),
    node: requiredString(value.node, "quantitative research timeline item.node"),
    state: requiredString(value.state, "quantitative research timeline item.state"),
    title: requiredString(value.title, "quantitative research timeline item.title"),
    detail: requiredString(value.detail, "quantitative research timeline item.detail"),
    evidence: {},
    occurred_at: requiredString(
      value.occurred_at,
      "quantitative research timeline item.occurred_at",
    ),
  };
}

function decodePortfolioImport(value: unknown): PortfolioImportResult {
  requiredExactObject(
    value,
    "portfolio import",
    new Set([
      "id",
      "name",
      "mode",
      "cash_balance_usd",
      "invalid_tickers",
      "sync_run_id",
      "sync_state",
      "position_statuses",
    ]),
  );
  const syncState = requiredEnum(
    value.sync_state,
    "portfolio import.sync_state",
    new Set(["queued", "not_required"] as const),
  );
  return {
    id: requiredString(value.id, "portfolio import.id"),
    name: requiredString(value.name, "portfolio import.name"),
    mode: requiredEnum(value.mode, "portfolio import.mode", DATA_MODES),
    cash_balance_usd: nullableNumber(value.cash_balance_usd, "portfolio import.cash_balance_usd"),
    invalid_tickers: requiredArray(value.invalid_tickers, "portfolio import.invalid_tickers").map(
      (item) => requiredString(item, "portfolio import.invalid_ticker"),
    ),
    sync_run_id: nullableString(value.sync_run_id, "portfolio import.sync_run_id"),
    sync_state: syncState,
    position_statuses: requiredArray(
      value.position_statuses,
      "portfolio import.position_statuses",
    ).map((item) => {
      requiredExactObject(
        item,
        "portfolio import.position_status",
        new Set(["ticker", "sync_state", "analysis_origin"]),
      );
      return {
        ticker: requiredString(item.ticker, "portfolio import.position_status.ticker"),
        sync_state: requiredEnum(
          item.sync_state,
          "portfolio import.position_status.sync_state",
          new Set(["queued", "not_required"] as const),
        ),
        analysis_origin: requiredEnum(
          item.analysis_origin,
          "portfolio import.position_status.analysis_origin",
          new Set(["screening_universe", "holding_overlay"] as const),
        ),
      };
    }),
  };
}

function decodeHoldingError(value: unknown): SafeHoldingError | null {
  if (value === null) return null;
  requiredExactObject(value, "holding sync.error", new Set(["code", "retryable", "details"]));
  requiredExactObject(value.details, "holding sync.error.details", new Set());
  const code = requiredEnum(value.code, "holding sync.error.code", HOLDING_ERROR_CODES);
  const retryable = requiredBoolean(value.retryable, "holding sync.error.retryable");
  if (retryable !== HOLDING_ERROR_RETRYABLE[code]) {
    throw new ApiError(500, "invalid_response", "holding sync.error retry policy is invalid.");
  }
  return { code, retryable, details: {} };
}

function decodePortfolioHoldingSync(value: unknown): PortfolioHoldingSync {
  requiredExactObject(
    value,
    "holding sync",
    new Set(["portfolio_id", "run_id", "state", "items"]),
  );
  return {
    portfolio_id: requiredString(value.portfolio_id, "holding sync.portfolio_id"),
    run_id: nullableString(value.run_id, "holding sync.run_id"),
    state: requiredEnum(value.state, "holding sync.state", HOLDING_SYNC_STATES),
    items: requiredArray(value.items, "holding sync.items").map((item) => {
      requiredExactObject(
        item,
        "holding sync.item",
        new Set([
          "ticker",
          "stage",
          "state",
          "sources",
          "data_as_of",
          "last_success_at",
          "error",
        ]),
      );
      requiredObject(item.sources, "holding sync.item.sources");
      const sources: Record<string, string> = {};
      for (const [key, source] of Object.entries(item.sources)) {
        if (!new Set(["history", "fundamentals"]).has(key)) {
          throw new ApiError(500, "invalid_response", "holding sync.item.sources is invalid.");
        }
        sources[key] = requiredString(source, `holding sync.item.sources.${key}`);
      }
      return {
        ticker: requiredString(item.ticker, "holding sync.item.ticker"),
        stage: requiredEnum(item.stage, "holding sync.item.stage", HOLDING_SYNC_STAGES),
        state: requiredEnum(item.state, "holding sync.item.state", HOLDING_SYNC_STATES),
        sources,
        data_as_of: nullableString(item.data_as_of, "holding sync.item.data_as_of"),
        last_success_at: nullableString(
          item.last_success_at,
          "holding sync.item.last_success_at",
        ),
        error: decodeHoldingError(item.error),
      };
    }),
  };
}

function decodeQuote(value: unknown): RealtimeQuote {
  requiredObject(value, "quote");
  return {
    ticker: requiredString(value.ticker, "quote.ticker"),
    price: requiredNumber(value.price, "quote.price"),
    bid: nullableNumber(value.bid, "quote.bid"),
    ask: nullableNumber(value.ask, "quote.ask"),
    last_size: nullableNumber(value.last_size, "quote.last_size"),
    market_timestamp: requiredString(value.market_timestamp, "quote.market_timestamp"),
    received_at: requiredString(value.received_at, "quote.received_at"),
    provider: requiredString(value.provider, "quote.provider"),
    feed: requiredString(value.feed, "quote.feed"),
    latency_state: requiredString(value.latency_state, "quote.latency_state") as RealtimeQuote["latency_state"],
    market_session: requiredString(value.market_session, "quote.market_session") as RealtimeQuote["market_session"],
  };
}

function decodeProvider(value: unknown): ProviderHealth {
  requiredObject(value, "provider");
  requiredObject(value.usage, "provider.usage");
  const usage = Object.fromEntries(
    Object.entries(value.usage).filter(
      ([key, item]) => !/(key|secret|token)/i.test(key) && typeof item === "number",
    ),
  ) as Record<string, number>;
  return {
    provider: requiredString(value.provider, "provider.provider"),
    role: requiredString(value.role, "provider.role"),
    configured: Boolean(value.configured),
    state: requiredString(value.state, "provider.state") as ProviderHealth["state"],
    last_success_at:
      value.last_success_at == null
        ? null
        : requiredString(value.last_success_at, "provider.last_success_at"),
    message: value.message == null ? null : requiredString(value.message, "provider.message"),
    usage,
  };
}

function decodeAlert(value: unknown): MarketAlert {
  requiredObject(value, "alert");
  requiredObject(value.threshold, "alert.threshold");
  requiredObject(value.quote, "alert.quote");
  return {
    id: requiredString(value.id, "alert.id"),
    ticker: requiredString(value.ticker, "alert.ticker"),
    kind: requiredString(value.kind, "alert.kind"),
    severity: requiredString(value.severity, "alert.severity"),
    message: requiredString(value.message, "alert.message"),
    threshold: value.threshold,
    quote: value.quote,
    provider: requiredString(value.provider, "alert.provider"),
    market_timestamp: requiredString(value.market_timestamp, "alert.market_timestamp"),
    created_at: requiredString(value.created_at, "alert.created_at"),
    resolved_at:
      value.resolved_at === null
        ? null
        : requiredString(value.resolved_at, "alert.resolved_at"),
  };
}

const AI_ANALYSTS = new Set<AiResearchAnalyst>(["market", "social", "news", "fundamentals"]);
const AI_RESEARCH_DATE = /^\d{4}-\d{2}-\d{2}$/;
const AI_SECTION_KEYS = new Set([
  "market_report",
  "sentiment_report",
  "news_report",
  "fundamentals_report",
  "investment_plan",
  "trader_investment_plan",
  "final_trade_decision",
  "risk_aggressive_history",
  "risk_neutral_history",
  "risk_conservative_history",
  "risk_judge_decision",
]);

function decodeAiResearchStatus(value: unknown): AiResearchStatus {
  requiredObject(value, "AI research status");
  return {
    source_installed: requiredBoolean(value.source_installed, "AI research status.source_installed"),
    environment_ready: requiredBoolean(value.environment_ready, "AI research status.environment_ready"),
    upstream_version: requiredString(value.upstream_version, "AI research status.upstream_version"),
    upstream_commit: requiredString(value.upstream_commit, "AI research status.upstream_commit"),
    message: requiredString(value.message, "AI research status.message"),
    provider: nullableString(value.provider, "AI research status.provider"),
    quick_model: nullableString(value.quick_model, "AI research status.quick_model"),
    deep_model: nullableString(value.deep_model, "AI research status.deep_model"),
    error_code: nullableString(value.error_code, "AI research status.error_code"),
  };
}

function requiredTimestamp(value: unknown, label: string): string {
  const timestamp = requiredString(value, label);
  if (!timestamp || Number.isNaN(Date.parse(timestamp))) {
    throw new ApiError(500, "invalid_response", `${label} is not a valid timestamp.`);
  }
  return timestamp;
}

function requiredNonblankString(value: unknown, label: string): string {
  const text = requiredString(value, label);
  if (!text.trim()) {
    throw new ApiError(500, "invalid_response", `${label} is blank.`);
  }
  return text;
}

function decodeStrategyEvidence(value: unknown): StrategyEvidence {
  requiredExactObject(
    value,
    "strategy evidence",
    new Set([
      "strategy",
      "mode",
      "status",
      "backtest_id",
      "snapshot_id",
      "checks",
      "limitations",
      "created_at",
    ]),
  );
  const checks = requiredArray(value.checks, "strategy evidence.checks");
  if (checks.length > 50) {
    throw new ApiError(500, "invalid_response", "strategy evidence.checks contains too many items.");
  }
  return {
    strategy: requiredEnum(value.strategy, "strategy evidence.strategy", EVIDENCE_STRATEGIES),
    mode: decodeDataMode(value.mode, "strategy evidence.mode"),
    status: requiredEnum(value.status, "strategy evidence.status", EVIDENCE_STATUSES),
    backtest_id:
      value.backtest_id === null
        ? null
        : requiredNonblankString(value.backtest_id, "strategy evidence.backtest_id"),
    snapshot_id: requiredNonblankString(value.snapshot_id, "strategy evidence.snapshot_id"),
    checks: checks.map((check, index) => {
      const label = `strategy evidence.checks[${index}]`;
      requiredExactObject(check, label, new Set(["code", "state", "message"]));
      return {
        code: requiredNonblankString(check.code, `${label}.code`),
        state: requiredEnum(check.state, `${label}.state`, EVIDENCE_CHECK_STATES),
        message: requiredNonblankString(check.message, `${label}.message`),
      };
    }),
    limitations: decodeNonblankStrings(value.limitations, "strategy evidence.limitations", 50),
    created_at:
      value.created_at === null
        ? null
        : requiredTimestamp(value.created_at, "strategy evidence.created_at"),
  };
}

const SIGNAL_STRATEGIES = new Set(["price-baseline-v2", "current-multifactor-v1"]);
const SIGNAL_ACTIONS = new Set(["add", "retain", "review", "cash"]);
const SIGNAL_HORIZONS = new Set([1, 5, 20]);

function decodeSignalBatches(value: unknown): { batches: SignalBatch[] } {
  requiredExactObject(value, "signal batches", new Set(["batches"]));
  const batches = requiredArray(value.batches, "signal batches.batches");
  if (batches.length > 500) {
    throw new ApiError(500, "invalid_response", "signal batches contains too many items.");
  }
  return {
    batches: batches.map((batch, batchIndex) => {
      const batchLabel = `signal batches.batches[${batchIndex}]`;
      requiredExactObject(batch, batchLabel, new Set([
        "id", "key", "strategy", "session", "snapshot_id", "mode",
        "parameters_checksum", "created_at", "signals",
      ]));
      const signals = requiredArray(batch.signals, `${batchLabel}.signals`);
      if (signals.length > 100) {
        throw new ApiError(500, "invalid_response", `${batchLabel}.signals has too many items.`);
      }
      return {
        id: requiredNonblankString(batch.id, `${batchLabel}.id`),
        key: requiredNonblankString(batch.key, `${batchLabel}.key`),
        strategy: requiredEnum(
          batch.strategy,
          `${batchLabel}.strategy`,
          SIGNAL_STRATEGIES,
        ) as SignalBatch["strategy"],
        session: requiredNonblankString(batch.session, `${batchLabel}.session`),
        snapshot_id: requiredNonblankString(batch.snapshot_id, `${batchLabel}.snapshot_id`),
        mode: decodeDataMode(batch.mode, `${batchLabel}.mode`),
        parameters_checksum: requiredNonblankString(
          batch.parameters_checksum,
          `${batchLabel}.parameters_checksum`,
        ),
        created_at: requiredTimestamp(batch.created_at, `${batchLabel}.created_at`),
        signals: signals.map((signal, signalIndex) => {
          const signalLabel = `${batchLabel}.signals[${signalIndex}]`;
          requiredExactObject(signal, signalLabel, new Set([
            "id", "ticker", "rank", "score", "action", "reasons",
            "reference_price", "outcomes",
          ]));
          const rank = requiredInteger(signal.rank, `${signalLabel}.rank`);
          const referencePrice = nullableNumber(
            signal.reference_price,
            `${signalLabel}.reference_price`,
          );
          if (rank < 1 || (referencePrice !== null && referencePrice <= 0)) {
            throw new ApiError(500, "invalid_response", `${signalLabel} is invalid.`);
          }
          const outcomes = requiredArray(signal.outcomes, `${signalLabel}.outcomes`);
          if (outcomes.length > 3) {
            throw new ApiError(500, "invalid_response", `${signalLabel}.outcomes has too many items.`);
          }
          return {
            id: requiredNonblankString(signal.id, `${signalLabel}.id`),
            ticker: requiredNonblankString(signal.ticker, `${signalLabel}.ticker`),
            rank,
            score: requiredNumber(signal.score, `${signalLabel}.score`),
            action: requiredEnum(
              signal.action,
              `${signalLabel}.action`,
              SIGNAL_ACTIONS,
            ) as SignalBatch["signals"][number]["action"],
            reasons: decodeNonblankStrings(signal.reasons, `${signalLabel}.reasons`, 50),
            reference_price: referencePrice,
            outcomes: outcomes.map((outcome, outcomeIndex) => {
              const outcomeLabel = `${signalLabel}.outcomes[${outcomeIndex}]`;
              requiredExactObject(outcome, outcomeLabel, new Set([
                "horizon", "outcome_session", "return_value", "reference_price",
                "benchmark_return", "snapshot_id",
              ]));
              const horizon = requiredInteger(outcome.horizon, `${outcomeLabel}.horizon`);
              if (!SIGNAL_HORIZONS.has(horizon)) {
                throw new ApiError(500, "invalid_response", `${outcomeLabel}.horizon is invalid.`);
              }
              const referencePrice = nullableNumber(
                outcome.reference_price,
                `${outcomeLabel}.reference_price`,
              );
              if (referencePrice !== null && referencePrice <= 0) {
                throw new ApiError(
                  500,
                  "invalid_response",
                  `${outcomeLabel}.reference_price is invalid.`,
                );
              }
              return {
                horizon: horizon as 1 | 5 | 20,
                outcome_session: requiredNonblankString(
                  outcome.outcome_session,
                  `${outcomeLabel}.outcome_session`,
                ),
                return_value: requiredNumber(outcome.return_value, `${outcomeLabel}.return_value`),
                reference_price: referencePrice,
                benchmark_return: nullableNumber(
                  outcome.benchmark_return,
                  `${outcomeLabel}.benchmark_return`,
                ),
                snapshot_id: nullableString(outcome.snapshot_id, `${outcomeLabel}.snapshot_id`),
              };
            }),
          };
        }),
      };
    }),
  };
}

function decodeAiResearchHistoryRequest(value: unknown): AiResearchHistoryRequest {
  requiredObject(value, "AI research history request");
  const ticker = requiredString(value.ticker, "AI research history request.ticker");
  const analysisDate = requiredString(
    value.analysis_date,
    "AI research history request.analysis_date",
  );
  const depth = requiredInteger(value.depth, "AI research history request.depth");
  const analysts = requiredArray(value.analysts, "AI research history request.analysts").map(
    (item) => {
      const analyst = requiredString(
        item,
        "AI research history request.analyst",
      ) as AiResearchAnalyst;
      if (!AI_ANALYSTS.has(analyst)) {
        throw new ApiError(
          500,
          "invalid_response",
          "AI research history request contains an unknown analyst.",
        );
      }
      return analyst;
    },
  );
  if (!ticker || !AI_RESEARCH_DATE.test(analysisDate) || depth < 1 || depth > 3) {
    throw new ApiError(500, "invalid_response", "AI research history request is invalid.");
  }
  if (analysts.length === 0 || new Set(analysts).size !== analysts.length) {
    throw new ApiError(
      500,
      "invalid_response",
      "AI research history request contains a duplicate analyst.",
    );
  }
  return { ticker, analysis_date: analysisDate, depth, analysts };
}

function decodeAiResearchHistorySummary(value: unknown): AiResearchHistorySummary {
  const request = decodeAiResearchHistoryRequest(value);
  requiredObject(value, "AI research history summary");
  const signal = requiredString(value.signal, "AI research history summary.signal");
  if (!signal) {
    throw new ApiError(500, "invalid_response", "AI research history summary.signal is blank.");
  }
  return { ...request, signal };
}

function decodeAiResearchHistoryItem(value: unknown): AiResearchHistoryItem {
  requiredObject(value, "AI research history item");
  const run = decodeGenericRun(value);
  if (run.kind !== "ai_single_stock") {
    throw new ApiError(500, "invalid_response", "AI research history item kind is invalid.");
  }
  return {
    ...run,
    kind: "ai_single_stock",
    created_at: requiredTimestamp(value.created_at, "AI research history item.created_at"),
    updated_at: requiredTimestamp(value.updated_at, "AI research history item.updated_at"),
    request: value.request === null ? null : decodeAiResearchHistoryRequest(value.request),
    summary: value.summary === null ? null : decodeAiResearchHistorySummary(value.summary),
  };
}

function decodeAiResearchHistoryPage(value: unknown): AiResearchHistoryPage {
  requiredObject(value, "AI research history");
  const nextCursor = nullableString(value.next_cursor, "AI research history.next_cursor");
  if (nextCursor !== null && !nextCursor) {
    throw new ApiError(500, "invalid_response", "AI research history.next_cursor is blank.");
  }
  return {
    items: requiredArray(value.items, "AI research history.items").map(
      decodeAiResearchHistoryItem,
    ),
    next_cursor: nextCursor,
  };
}

function decodeAiResearchResult(value: unknown): AiResearchResult {
  requiredObject(value, "AI research result");
  requiredObject(value.sections, "AI research result.sections");
  const analysts = requiredArray(value.analysts, "AI research result.analysts").map((item) => {
    const analyst = requiredString(item, "AI research result.analyst") as AiResearchAnalyst;
    if (!AI_ANALYSTS.has(analyst)) {
      throw new ApiError(500, "invalid_response", "AI research result contains an unknown analyst.");
    }
    return analyst;
  });
  const sections = Object.fromEntries(
    Object.entries(value.sections)
      .filter(([key]) => AI_SECTION_KEYS.has(key))
      .map(([key, content]) => [key, requiredString(content, `AI research result.sections.${key}`)]),
  );
  return {
    result_id: requiredString(value.result_id, "AI research result.result_id"),
    ticker: requiredString(value.ticker, "AI research result.ticker"),
    analysis_date: requiredString(value.analysis_date, "AI research result.analysis_date"),
    depth: requiredNumber(value.depth, "AI research result.depth"),
    analysts,
    signal: requiredString(value.signal, "AI research result.signal"),
    final_decision: requiredString(value.final_decision, "AI research result.final_decision"),
    sections,
    complete_report: requiredString(value.complete_report, "AI research result.complete_report"),
  };
}

export class ApiClient {
  private dataMode: DataMode = "live";

  constructor(
    private readonly baseUrl = "",
    private readonly fetcher: Fetcher = globalThis.fetch.bind(globalThis),
    private readonly pollIntervalMs = 500,
  ) {}

  setMode(mode: DataMode) { this.dataMode = mode; }
  getMode() { return this.dataMode; }

  private modePath(path: string) {
    return `${path}${path.includes("?") ? "&" : "?"}mode=${this.dataMode}`;
  }

  private async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const response = await this.fetcher(`${this.baseUrl}${path}`, {
      ...init,
      headers: { "Content-Type": "application/json", ...init.headers },
    });
    const payload: unknown = await response.json();
    requiredObject(payload, path);
    if (!response.ok) {
      const body = payload.error as ErrorBody | undefined;
      throw new ApiError(
        response.status,
        body?.code ?? "request_failed",
        body?.message ?? `Request failed with status ${response.status}.`,
        body?.details ?? {},
        body?.retryable ?? false,
      );
    }
    return payload as T;
  }

  private post<T>(path: string, body: unknown): Promise<T> {
    return this.request<T>(path, { method: "POST", body: JSON.stringify(body) });
  }

  private async accepted(path: string, body: unknown): Promise<Run> {
    const accepted = await this.post<{ run_id: string }>(path, body);
    for (;;) {
      await new Promise((resolve) => window.setTimeout(resolve, this.pollIntervalMs));
      const run = await this.run(accepted.run_id);
      if (run.state === "succeeded") return run;
      if (run.state === "failed") {
        const error = run.error;
        throw new ApiError(409, error?.code ?? "run_failed", error?.message ?? "Run failed.", error?.details);
      }
    }
  }

  private async acceptedNews(body: Record<string, unknown>): Promise<Run> {
    const accepted = await this.post<unknown>("/api/v1/news/refresh", body);
    requiredObject(accepted, "news refresh");
    const runId = requiredString(accepted.run_id, "news refresh.run_id");
    const state = requiredString(accepted.state, "news refresh.state");
    if (state !== "queued") {
      throw new ApiError(500, "invalid_response", "news refresh.state is invalid.");
    }
    for (;;) {
      await new Promise((resolve) => window.setTimeout(resolve, this.pollIntervalMs));
      const run = decodeGenericRun(await this.request<unknown>(`/api/v1/runs/${encodeURIComponent(runId)}`));
      if (run.state === "succeeded") return run;
      if (run.state === "failed") {
        const error = run.error;
        throw new ApiError(
          409,
          error?.code ?? "run_failed",
          error?.message ?? "Run failed.",
          error?.details,
          error?.retryable,
        );
      }
    }
  }

  health(signal?: AbortSignal) { return this.request<HealthResponse>("/api/v1/health", { signal }); }
  async aiResearchStatus(signal?: AbortSignal): Promise<AiResearchStatus> {
    return decodeAiResearchStatus(await this.request<unknown>("/api/v1/ai-research/status", { signal }));
  }
  async aiResearchRuns(
    limit = 20,
    cursor?: string,
    signal?: AbortSignal,
  ): Promise<AiResearchHistoryPage> {
    if (!Number.isInteger(limit) || limit < 1 || limit > 50) {
      throw new ApiError(400, "invalid_request", "AI research run limit must be between 1 and 50.");
    }
    if (cursor !== undefined && cursor.trim() === "") {
      throw new ApiError(400, "invalid_request", "AI research history cursor cannot be blank.");
    }
    const query = new URLSearchParams({ limit: String(limit) });
    if (cursor !== undefined) query.set("cursor", cursor);
    return decodeAiResearchHistoryPage(await this.request<unknown>(
      `/api/v1/ai-research/runs?${query.toString()}`,
      { signal },
    ));
  }
  async startAiResearch(input: AiResearchRequest): Promise<{ run_id: string; state: "queued" }> {
    const payload = await this.post<unknown>("/api/v1/ai-research/runs", input);
    requiredObject(payload, "AI research run");
    return { run_id: requiredString(payload.run_id, "AI research run.run_id"), state: "queued" };
  }
  async aiResearchResult(resultId: string, signal?: AbortSignal): Promise<AiResearchResult> {
    const payload = await this.request<unknown>(
      `/api/v1/ai-research/results/${encodeURIComponent(resultId)}`,
      { signal },
    );
    return decodeAiResearchResult(payload);
  }
  async createQuantResearchRun(input: QuantResearchCreateInput): Promise<QuantResearchAccepted> {
    const question = requiredString(input.question, "quantitative research question").trim();
    const maxRounds = requiredInteger(input.max_rounds, "quantitative research max_rounds");
    if (question.length < 8 || question.length > 2000 || maxRounds < 3 || maxRounds > 20) {
      throw new ApiError(400, "invalid_request", "Quantitative research request is invalid.");
    }
    requiredBoolean(
      input.include_trading_reports,
      "quantitative research include_trading_reports",
    );
    return decodeQuantResearchAccepted(await this.post<unknown>("/api/v1/quant-research/runs", {
      question,
      max_rounds: maxRounds,
      include_trading_reports: input.include_trading_reports,
    }));
  }
  async quantResearchRuns(
    limit = 20,
    cursor?: string,
    signal?: AbortSignal,
  ): Promise<QuantResearchHistoryPage> {
    if (!Number.isInteger(limit) || limit < 1 || limit > 50) {
      throw new ApiError(400, "invalid_request", "Research history limit must be between 1 and 50.");
    }
    if (cursor !== undefined && cursor.trim() === "") {
      throw new ApiError(400, "invalid_request", "Research history cursor cannot be blank.");
    }
    const query = new URLSearchParams({ limit: String(limit) });
    if (cursor !== undefined) query.set("cursor", cursor);
    const value = await this.request<unknown>(
      `/api/v1/quant-research/runs?${query.toString()}`,
      { signal },
    );
    requiredObject(value, "quantitative research history");
    return {
      items: requiredArray(value.items, "quantitative research history.items").map(
        decodeQuantResearchRun,
      ),
      next_cursor: nullableString(
        value.next_cursor,
        "quantitative research history.next_cursor",
      ),
    };
  }
  async quantResearchRun(runId: string, signal?: AbortSignal): Promise<QuantResearchRun> {
    return decodeQuantResearchRun(await this.request<unknown>(
      `/api/v1/quant-research/runs/${encodeURIComponent(runId)}`,
      { signal },
    ));
  }
  async quantResearchTimeline(
    runId: string,
    signal?: AbortSignal,
  ): Promise<{ items: QuantResearchTimelineItem[] }> {
    const value = await this.request<unknown>(
      `/api/v1/quant-research/runs/${encodeURIComponent(runId)}/timeline`,
      { signal },
    );
    requiredObject(value, "quantitative research timeline");
    return {
      items: requiredArray(value.items, "quantitative research timeline.items").map(
        decodeQuantResearchTimelineItem,
      ),
    };
  }
  async approveQuantResearchRun(
    runId: string,
    approved: boolean,
    note?: string,
  ): Promise<QuantResearchAccepted> {
    requiredBoolean(approved, "quantitative research approval");
    return decodeQuantResearchAccepted(await this.post<unknown>(
      `/api/v1/quant-research/runs/${encodeURIComponent(runId)}/approve`,
      { approved, ...(note === undefined ? {} : { note }) },
    ));
  }
  async resumeQuantResearchRun(runId: string): Promise<QuantResearchAccepted> {
    return decodeQuantResearchAccepted(await this.post<unknown>(
      `/api/v1/quant-research/runs/${encodeURIComponent(runId)}/resume`,
      {},
    ));
  }
  async cancelQuantResearchRun(runId: string): Promise<QuantResearchAccepted> {
    return decodeQuantResearchAccepted(await this.post<unknown>(
      `/api/v1/quant-research/runs/${encodeURIComponent(runId)}/cancel`,
      {},
    ));
  }
  async quantResearchReport(
    runId: string,
    signal?: AbortSignal,
  ): Promise<QuantResearchReport> {
    const report = decodeQuantResearchReport(await this.request<unknown>(
      `/api/v1/quant-research/runs/${encodeURIComponent(runId)}/report`,
      { signal },
    ));
    if (report === null) {
      throw new ApiError(500, "invalid_response", "Quantitative research report is missing.");
    }
    return report;
  }
  async providerStatus(signal?: AbortSignal): Promise<ProviderStatusResponse> {
    const payload = await this.request<Record<string, unknown>>("/api/v1/providers/status", { signal });
    return {
      usage_tier: requiredString(payload.usage_tier, "provider status.usage_tier"),
      providers: requiredArray(payload.providers, "provider status.providers").map(decodeProvider),
      generated_at: requiredString(payload.generated_at, "provider status.generated_at"),
    };
  }
  async quotes(symbols: string[], signal?: AbortSignal): Promise<QuotesResponse> {
    const query = symbols.map((item) => item.trim().toUpperCase()).filter(Boolean).join(",");
    const payload = await this.request<Record<string, unknown>>(
      `/api/v1/quotes?symbols=${encodeURIComponent(query)}`,
      { signal },
    );
    return {
      quotes: requiredArray(payload.quotes, "quotes.quotes").map(decodeQuote),
      generated_at: requiredString(payload.generated_at, "quotes.generated_at"),
    };
  }
  async alerts(activeOnly = true, signal?: AbortSignal): Promise<{ alerts: MarketAlert[] }> {
    const payload = await this.request<Record<string, unknown>>(
      `/api/v1/alerts?active_only=${activeOnly}`,
      { signal },
    );
    return { alerts: requiredArray(payload.alerts, "alerts.alerts").map(decodeAlert) };
  }
  async newsEvents(
    filters: NewsEventFilters,
    signal?: AbortSignal,
  ): Promise<NewsEventPage> {
    validateNewsFilters(filters);
    const params = new URLSearchParams();
    if (filters.symbol !== undefined) params.append("symbol", filters.symbol);
    filters.importance?.forEach((importance) => params.append("importance", importance));
    filters.event_type?.forEach((eventType) => params.append("event_type", eventType));
    if (filters.official_only !== undefined) {
      params.append("official_only", String(filters.official_only));
    }
    if (filters.scope !== undefined) params.append("scope", filters.scope);
    if (filters.ai_state !== undefined) params.append("ai_state", filters.ai_state);
    if (filters.limit !== undefined) params.append("limit", String(filters.limit));
    if (filters.cursor !== undefined) params.append("cursor", filters.cursor);
    params.append("mode", this.dataMode);
    return decodeNewsEventPage(
      await this.request<unknown>(`/api/v1/news/events?${params.toString()}`, { signal }),
    );
  }
  async newsEvent(id: string, signal?: AbortSignal): Promise<NewsEventDetail> {
    const params = new URLSearchParams({ mode: this.dataMode });
    return decodeNewsEventDetail(
      await this.request<unknown>(
        `/api/v1/news/events/${encodeURIComponent(id)}?${params.toString()}`,
        { signal },
      ),
    );
  }
  async tickerNews(
    symbol: string,
    cursor?: string,
    signal?: AbortSignal,
  ): Promise<NewsEventPage> {
    const params = new URLSearchParams();
    if (cursor !== undefined) params.append("cursor", cursor);
    params.append("mode", this.dataMode);
    return decodeNewsEventPage(
      await this.request<unknown>(
        `/api/v1/news/tickers/${encodeURIComponent(symbol)}?${params.toString()}`,
        { signal },
      ),
    );
  }
  async newsStatus(signal?: AbortSignal): Promise<NewsStatus> {
    const params = new URLSearchParams({ mode: this.dataMode });
    return decodeNewsStatus(
      await this.request<unknown>(`/api/v1/news/status?${params.toString()}`, { signal }),
    );
  }
  async newsRuns(signal?: AbortSignal): Promise<{ items: NewsRunSummary[] }> {
    const params = new URLSearchParams({ mode: this.dataMode });
    const payload = await this.request<unknown>(`/api/v1/news/runs?${params.toString()}`, {
      signal,
    });
    requiredObject(payload, "news runs");
    return { items: requiredArray(payload.items, "news runs.items").map(decodeNewsRun) };
  }
  refreshNews(providers?: string[]): Promise<Run> {
    if (providers !== undefined) {
      requiredArray(providers, "news refresh.providers").forEach((provider) =>
        requiredString(provider, "news refresh.provider"),
      );
    }
    return this.acceptedNews({
      mode: this.dataMode,
      ...(providers === undefined ? {} : { providers }),
    });
  }
  dataStatus(signal?: AbortSignal) { return this.request<DataStatus>(this.modePath("/api/v1/data/status"), { signal }); }
  refreshData(mode: DataMode = this.dataMode) { return this.accepted("/api/v1/data/refresh", { mode }); }
  marketOverview(signal?: AbortSignal) { return this.request<MarketOverview>(this.modePath("/api/v1/market/overview"), { signal }); }
  todayDecision(signal?: AbortSignal) { return this.request<TodayDecision>(this.modePath("/api/v1/today/decision"), { signal }); }
  latestScreening(signal?: AbortSignal) { return this.request<Screening>(this.modePath("/api/v1/screenings/latest"), { signal }); }
  screening(id: string, signal?: AbortSignal) { return this.request<Screening>(`/api/v1/screenings/${id}`, { signal }); }
  createScreening(mode: DataMode = this.dataMode) { return this.accepted("/api/v1/screenings", { mode }); }
  stock(ticker: string, signal?: AbortSignal) { return this.request<StockDetail>(this.modePath(`/api/v1/stocks/${ticker}`), { signal }); }
  stockBars(ticker: string, range = "1y", signal?: AbortSignal) {
    return this.request<{ ticker: string; range: string; bars: PriceBar[] }>(
      this.modePath(`/api/v1/stocks/${ticker}/bars?range=${encodeURIComponent(range)}`),
      { signal },
    );
  }
  stockFactors(ticker: string, signal?: AbortSignal) { return this.request<ScreeningRow>(this.modePath(`/api/v1/stocks/${ticker}/factors`), { signal }); }
  defaultPortfolio(signal?: AbortSignal) { return this.request<{ portfolio: PortfolioInput | null }>(this.modePath("/api/v1/portfolio/default"), { signal }); }
  async importPortfolio(input: PortfolioInput): Promise<PortfolioImportResult> {
    return decodePortfolioImport(
      await this.post<unknown>("/api/v1/portfolio/import", { ...input, mode: this.dataMode }),
    );
  }
  async holdingSync(portfolioId: string, signal?: AbortSignal): Promise<PortfolioHoldingSync> {
    return decodePortfolioHoldingSync(
      await this.request<unknown>(
        `/api/v1/portfolio/${encodeURIComponent(portfolioId)}/sync`,
        { signal },
      ),
    );
  }
  async retryHoldingSync(portfolioId: string): Promise<{ run_id: string; state: "queued" }> {
    const value = await this.post<unknown>(
      `/api/v1/portfolio/${encodeURIComponent(portfolioId)}/sync`,
      {},
    );
    requiredExactObject(value, "holding sync retry", new Set(["run_id", "state"]));
    const state = requiredString(value.state, "holding sync retry.state");
    if (state !== "queued") {
      throw new ApiError(500, "invalid_response", "holding sync retry.state is invalid.");
    }
    return { run_id: requiredString(value.run_id, "holding sync retry.run_id"), state };
  }
  portfolioAnalysis(id: string, signal?: AbortSignal) { return this.request<PortfolioAnalysis>(this.modePath(`/api/v1/portfolio/${id}/analysis`), { signal }); }
  run(id: string) { return this.request<Run>(`/api/v1/runs/${id}`); }
  createBacktest(mode: DataMode = this.dataMode) { return this.accepted("/api/v1/backtests", { mode }); }
  backtests(signal?: AbortSignal) { return this.request<{ items: BacktestSummary[] }>(this.modePath("/api/v1/backtests"), { signal }); }
  backtestEquity(id: string, signal?: AbortSignal) { return this.request<{ points: EquityPoint[] }>(`/api/v1/backtests/${id}/equity`, { signal }); }
  async strategyEvidence(signal?: AbortSignal): Promise<StrategyEvidence> {
    return decodeStrategyEvidence(
      await this.request<unknown>(this.modePath("/api/v1/research/strategy-evidence"), { signal }),
    );
  }
  factorStudies(signal?: AbortSignal) { return this.request<{ items: FactorStudy[] }>(this.modePath("/api/v1/research/factors"), { signal }); }
  createFactorStudy(factor = "momentum") { return this.accepted("/api/v1/research/factors", { factor, mode: this.dataMode }); }
  experiments(signal?: AbortSignal) { return this.request<{ items: Experiment[] }>(this.modePath("/api/v1/research/experiments"), { signal }); }
  createExperiment(name: string) { return this.accepted("/api/v1/research/experiments", { name, mode: this.dataMode }); }
  experimentNotes(id: string, signal?: AbortSignal) { return this.request<{ items: ResearchNote[] }>(`/api/v1/research/experiments/${id}/notes`, { signal }); }
  addExperimentNote(id: string, content: string) { return this.post<ResearchNote>(`/api/v1/research/experiments/${id}/notes`, { content }); }
  async signals(signal?: AbortSignal): Promise<{ batches: SignalBatch[] }> {
    return decodeSignalBatches(
      await this.request<unknown>(this.modePath("/api/v1/research/signals"), { signal }),
    );
  }
  createSignals(mode: DataMode = this.dataMode) {
    return this.accepted("/api/v1/research/signals", {
      mode,
      strategy: "price-baseline-v2",
    });
  }
}

export const apiClient = new ApiClient();
