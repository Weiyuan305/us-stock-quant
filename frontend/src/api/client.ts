import type {
  AiResearchAnalyst,
  AiResearchHistoryItem,
  AiResearchHistoryPage,
  AiResearchHistoryRequest,
  AiResearchHistorySummary,
  AiResearchRequest,
  AiResearchResult,
  AiResearchStatus,
  ActivationWarning,
  AccountExecutionPlanSummary,
  AccountImportPreview,
  AccountLedger,
  AccountPerformance,
  AccountReconciliation,
  AccountTransaction,
  AccountTransactionType,
  BacktestScenario,
  BacktestSummary,
  CapitalAuthorityInput,
  CapitalGateCode,
  CapitalReadiness,
  CapitalReadinessGate,
  CapitalReadinessMetrics,
  CapitalReadinessState,
  CapitalWarning,
  CompanyDecision,
  DataMode,
  DataLicenseAttestation,
  DataLicenseAttestationInput,
  DataAuthorityPermission,
  DataAuthorityRequirement,
  DataAuthorityStatus,
  DataStatus,
  DesktopOnboardingState,
  DesktopOnboardingStep,
  DesktopBackup,
  DesktopDiagnostic,
  DesktopTaskSummary,
  DataUsageGrant,
  EquityPoint,
  ErrorBody,
  Experiment,
  ExecutionProfile,
  ExecutionObservation,
  ExecutionObservationInput,
  FactorDiscoveryBatch,
  FactorDiscoveryBatchPage,
  FactorDiscoveryCandidate,
  FactorEvidence,
  FactorEvaluation,
  FactorEvaluationPage,
  FactorGate,
  FactorGateCode,
  FactorMetrics,
  FactorStudy,
  FactorVersionDetail,
  FactorVersionPage,
  FactorVersionSummary,
  HealthResponse,
  HoldingSyncStage,
  HoldingSyncState,
  MarketOverview,
  InvestmentAccount,
  PortfolioAnalysis,
  PortfolioHoldingSync,
  PortfolioInput,
  PortfolioImportResult,
  PriceBar,
  QlibValidationSummary,
  QlibValidationStatus,
  QlibReason,
  QuantResearchAccepted,
  QuantResearchCreateInput,
  QuantResearchHistoryPage,
  QuantResearchReport,
  QuantResearchRun,
  QuantResearchRunState,
  QuantResearchTimelineItem,
  ProviderHealth,
  ProviderConfiguration,
  ProviderConfigurationUpdate,
  ProviderConnectionResult,
  ProviderId,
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
  OperationsStatus,
  ResearchNote,
  ResearchFailure,
  ResearchFailureCode,
  ResearchOverview,
  Run,
  SafeHoldingError,
  Screening,
  ScreeningRow,
  SignalBatch,
  StockDetail,
  StrategyEvidence,
  StrategyActivation,
  StrategyActivationInput,
  StrategyEvent,
  StrategyFactor,
  StrategyGate,
  StrategyGateCode,
  StrategyPromotionMetrics,
  StrategyRollbackInput,
  StrategyVersionDetail,
  StrategyVersionDiff,
  StrategyVersionPage,
  StrategyVersionStatus,
  StrategyVersionSummary,
  TodayDecision,
  VersionedBacktestInput,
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

const OPERATIONS_STATES = new Set(["unavailable", "partial", "stale", "healthy"] as const);
const OPERATIONS_LIMITATIONS = new Set([
  "sip_evidence_unavailable",
  "corporate_action_evidence_unavailable",
  "sec_evidence_unavailable",
  "backup_unavailable",
  "observations_immature",
] as const);
const OPERATIONS_PHASES = new Set([
  "schema_audit", "pre_backup", "data_bootstrap", "live_publication", "strategy_validation", "holding_overlay", "news",
  "evidence", "capital_readiness", "health", "post_backup",
]);

const AUTHORITY_REASONS = new Set([
  "license_missing", "reauthorization_required", "rate_limited", "bootstrap_in_progress",
  "provider_unavailable", "schema_changed", "evidence_mismatch", "point_in_time_incomplete",
] as const);
const AUTHORITY_STATES = new Set([
  "ready", "partial", "using_last_qualified", ...AUTHORITY_REASONS,
] as const);
const AUTHORITY_SOURCE_STATES = new Set(["ready", "awaiting", "blocked", "stale"] as const);
const AUTHORITY_PERMISSIONS = new Set<DataAuthorityPermission>([
  "live_decision", "historical_backtest", "raw_storage", "derived_storage",
]);

const PROVIDER_IDS = new Set<ProviderId>([
  "alpaca", "twelve_data", "finnhub", "massive", "sec", "marketaux",
  "alpha_vantage", "openai_compatible", "nasdaq_trader", "us_treasury",
  "wikimedia_sp500", "gdelt", "yahoo", "federal_reserve", "openfda", "ffiec_pws",
]);
const PROVIDER_CONNECTION_STATES = new Set([
  "healthy", "degraded", "unavailable", "unconfigured",
] as const);
const PROVIDER_CAPABILITY_STATES = new Set([
  "available", "unavailable", "unknown",
] as const);
const PROVIDER_SAFE_ERRORS = new Set([
  "credential_missing", "authentication_failed", "entitlement_missing", "rate_limited",
  "network_unavailable", "schema_changed", "internal_failure",
] as const);
const ONBOARDING_STEPS = new Set([
  "profile", "providers", "terms", "bootstrap", "complete",
] as const);
const ONBOARDING_BLOCKERS = new Set([
  "profile_missing", "credential_missing", "provider_unhealthy", "terms_missing",
  "terms_changed", "bootstrap_in_progress", "rate_limited", "critical_task_failed",
] as const);
const ONBOARDING_RECOVERY = new Set([
  "complete_profile", "configure_provider", "test_provider", "confirm_terms",
  "wait_until_retry", "retry_task",
] as const);

function validDateOrNull(value: unknown, label: string): string | null {
  const result = nullableString(value, label);
  if (result !== null && Number.isNaN(Date.parse(result))) {
    throw new ApiError(500, "invalid_response", `${label} is not a timestamp.`);
  }
  return result;
}

function safeScalarRecord(
  value: unknown,
  label: string,
): Record<string, string | boolean | number | null> {
  requiredObject(value, label);
  if (Object.keys(value).some((key) => /secret|token|password|api[_-]?key/i.test(key))) {
    throw new ApiError(500, "invalid_response", `${label} contains a secret field.`);
  }
  return Object.fromEntries(Object.entries(value).map(([key, item]) => {
    if (item !== null && typeof item !== "string" && typeof item !== "boolean"
      && (typeof item !== "number" || !Number.isFinite(item))) {
      throw new ApiError(500, "invalid_response", `${label}.${key} is invalid.`);
    }
    return [key, item as string | boolean | number | null];
  }));
}

function decodeProviderConfiguration(value: unknown): ProviderConfiguration {
  requiredExactObject(value, "provider configuration", new Set([
    "provider_id", "display_name", "registration_url", "help_url", "capabilities",
    "credential_fields", "required", "enabled", "non_secret", "secret_present",
    "secret_suffix", "updated_at",
  ]));
  const providerId = requiredEnum(value.provider_id, "provider configuration.provider_id", PROVIDER_IDS);
  const registrationUrl = requiredString(value.registration_url, "provider configuration.registration_url");
  const helpUrl = requiredString(value.help_url, "provider configuration.help_url");
  if (!/^https:\/\/[^?#\s]+(?:[/?#][^\s]*)?$/.test(registrationUrl)
    || !/^https:\/\/[^?#\s]+(?:[/?#][^\s]*)?$/.test(helpUrl)) {
    throw new ApiError(500, "invalid_response", "Provider links must use HTTPS.");
  }
  requiredObject(value.secret_present, "provider configuration.secret_present");
  requiredObject(value.secret_suffix, "provider configuration.secret_suffix");
  const secretPresent = Object.fromEntries(Object.entries(value.secret_present).map(([key, item]) => [
    key, requiredBoolean(item, `provider configuration.secret_present.${key}`),
  ]));
  const secretSuffix = Object.fromEntries(Object.entries(value.secret_suffix).map(([key, item]) => {
    const suffix = nullableString(item, `provider configuration.secret_suffix.${key}`);
    if (suffix !== null && !/^\S{4}$/u.test(suffix)) {
      throw new ApiError(500, "invalid_response", "Provider secret suffix is invalid.");
    }
    return [key, suffix];
  }));
  return {
    provider_id: providerId,
    display_name: requiredString(value.display_name, "provider configuration.display_name"),
    registration_url: registrationUrl,
    help_url: helpUrl,
    capabilities: requiredArray(value.capabilities, "provider configuration.capabilities").map(
      (item, index) => requiredString(item, `provider configuration.capabilities[${index}]`),
    ),
    credential_fields: requiredArray(value.credential_fields, "provider configuration.credential_fields").map((item, index) => {
      const label = `provider configuration.credential_fields[${index}]`;
      requiredExactObject(item, label, new Set(["field", "label", "secret", "required"]));
      return {
        field: requiredString(item.field, `${label}.field`),
        label: requiredString(item.label, `${label}.label`),
        secret: requiredBoolean(item.secret, `${label}.secret`),
        required: requiredBoolean(item.required, `${label}.required`),
      };
    }),
    required: requiredBoolean(value.required, "provider configuration.required"),
    enabled: requiredBoolean(value.enabled, "provider configuration.enabled"),
    non_secret: safeScalarRecord(value.non_secret, "provider configuration.non_secret"),
    secret_present: secretPresent,
    secret_suffix: secretSuffix,
    updated_at: validDateOrNull(value.updated_at, "provider configuration.updated_at"),
  };
}

function decodeProviderConnection(value: unknown): ProviderConnectionResult {
  requiredExactObject(value, "provider connection", new Set([
    "provider_id", "state", "capabilities", "quota", "checked_at", "error",
  ]));
  requiredObject(value.capabilities, "provider connection.capabilities");
  const capabilities = Object.fromEntries(Object.entries(value.capabilities).map(([key, item]) => [
    key, requiredEnum(item, `provider connection.capabilities.${key}`, PROVIDER_CAPABILITY_STATES),
  ]));
  let quota: ProviderConnectionResult["quota"] = null;
  if (value.quota !== null) {
    requiredExactObject(value.quota, "provider connection.quota", new Set([
      "credits_used", "credits_left", "resets_at",
    ]));
    const creditsUsed = requiredInteger(value.quota.credits_used, "provider connection.quota.credits_used");
    const creditsLeft = value.quota.credits_left === null
      ? null : requiredInteger(value.quota.credits_left, "provider connection.quota.credits_left");
    if (creditsUsed < 0 || (creditsLeft !== null && creditsLeft < 0)) {
      throw new ApiError(500, "invalid_response", "Provider quota is invalid.");
    }
    quota = {
      credits_used: creditsUsed,
      credits_left: creditsLeft,
      resets_at: validDateOrNull(value.quota.resets_at, "provider connection.quota.resets_at"),
    };
  }
  let error: ProviderConnectionResult["error"] = null;
  if (value.error !== null) {
    requiredExactObject(value.error, "provider connection.error", new Set([
      "code", "retryable", "retry_at",
    ]));
    error = {
      code: requiredEnum(value.error.code, "provider connection.error.code", PROVIDER_SAFE_ERRORS),
      retryable: requiredBoolean(value.error.retryable, "provider connection.error.retryable"),
      retry_at: validDateOrNull(value.error.retry_at, "provider connection.error.retry_at"),
    };
  }
  return {
    provider_id: requiredEnum(value.provider_id, "provider connection.provider_id", PROVIDER_IDS),
    state: requiredEnum(value.state, "provider connection.state", PROVIDER_CONNECTION_STATES),
    capabilities,
    quota,
    checked_at: requiredString(value.checked_at, "provider connection.checked_at"),
    error,
  };
}

function decodeDesktopOnboarding(value: unknown): DesktopOnboardingState {
  requiredExactObject(value, "desktop onboarding", new Set([
    "current_step", "profile_ready", "providers_ready", "terms_ready",
    "bootstrap_ready", "blockers",
  ]));
  return {
    current_step: requiredEnum(value.current_step, "desktop onboarding.current_step", ONBOARDING_STEPS),
    profile_ready: requiredBoolean(value.profile_ready, "desktop onboarding.profile_ready"),
    providers_ready: requiredBoolean(value.providers_ready, "desktop onboarding.providers_ready"),
    terms_ready: requiredBoolean(value.terms_ready, "desktop onboarding.terms_ready"),
    bootstrap_ready: requiredBoolean(value.bootstrap_ready, "desktop onboarding.bootstrap_ready"),
    blockers: requiredArray(value.blockers, "desktop onboarding.blockers").map((item, index) => {
      const label = `desktop onboarding.blockers[${index}]`;
      requiredExactObject(item, label, new Set([
        "code", "provider_id", "requirement_id", "recovery_action",
      ]));
      return {
        code: requiredEnum(item.code, `${label}.code`, ONBOARDING_BLOCKERS),
        provider_id: nullableString(item.provider_id, `${label}.provider_id`),
        requirement_id: nullableString(item.requirement_id, `${label}.requirement_id`),
        recovery_action: requiredEnum(item.recovery_action, `${label}.recovery_action`, ONBOARDING_RECOVERY),
      };
    }),
  };
}

function decodeDesktopBlockers(value: unknown): DesktopOnboardingState["blockers"] {
  return requiredArray(value, "desktop blockers").map((item, index) => {
    const label = `desktop blockers[${index}]`;
    requiredExactObject(item, label, new Set([
      "code", "provider_id", "requirement_id", "recovery_action",
    ]));
    return {
      code: requiredEnum(item.code, `${label}.code`, ONBOARDING_BLOCKERS),
      provider_id: nullableString(item.provider_id, `${label}.provider_id`),
      requirement_id: nullableString(item.requirement_id, `${label}.requirement_id`),
      recovery_action: requiredEnum(item.recovery_action, `${label}.recovery_action`, ONBOARDING_RECOVERY),
    };
  });
}

function decodeDesktopTasks(value: unknown): DesktopTaskSummary {
  requiredExactObject(value, "desktop tasks", new Set([
    "total", "completed", "failed", "rate_limited", "current_symbol", "next_retry_at",
    "active_operation", "paused", "blockers",
  ]));
  const total = requiredInteger(value.total, "desktop tasks.total");
  const completed = requiredInteger(value.completed, "desktop tasks.completed");
  const failed = requiredInteger(value.failed, "desktop tasks.failed");
  const rateLimited = requiredInteger(value.rate_limited, "desktop tasks.rate_limited");
  if ([total, completed, failed, rateLimited].some((item) => item < 0)
    || completed > total || failed > total || rateLimited > total) {
    throw new ApiError(500, "invalid_response", "Desktop task counts are invalid.");
  }
  let activeOperation: DesktopTaskSummary["active_operation"] = null;
  if (value.active_operation !== null) {
    requiredExactObject(value.active_operation, "desktop tasks.active_operation", new Set(["id", "state"]));
    activeOperation = {
      id: requiredString(value.active_operation.id, "desktop tasks.active_operation.id"),
      state: requiredString(value.active_operation.state, "desktop tasks.active_operation.state"),
    };
  }
  return {
    total,
    completed,
    failed,
    rate_limited: rateLimited,
    current_symbol: nullableString(value.current_symbol, "desktop tasks.current_symbol"),
    next_retry_at: validDateOrNull(value.next_retry_at, "desktop tasks.next_retry_at"),
    active_operation: activeOperation,
    paused: requiredBoolean(value.paused, "desktop tasks.paused"),
    blockers: decodeDesktopBlockers(value.blockers),
  };
}

function decodeDataAuthorityStatus(value: unknown): DataAuthorityStatus {
  requiredExactObject(value, "data authority status", new Set([
    "state", "active_snapshot_id", "as_of", "latest_session", "snapshot_age_seconds",
    "progress", "blockers", "sources",
  ]));
  requiredExactObject(value.progress, "data authority progress", new Set([
    "completed", "total", "next_retry_at",
  ]));
  const completed = requiredInteger(value.progress.completed, "data authority completed");
  const total = requiredInteger(value.progress.total, "data authority total");
  if (completed < 0 || total < 0 || completed > total) {
    throw new ApiError(500, "invalid_response", "data authority progress is invalid.");
  }
  const blockers = requiredArray(value.blockers, "data authority blockers").map((item, index) => {
    requiredExactObject(item, `data authority blocker ${index}`, new Set([
      "code", "provider", "dataset", "ticker",
    ]));
    return {
      code: requiredEnum(item.code, `data authority blocker ${index}.code`, AUTHORITY_REASONS),
      provider: nullableString(item.provider, `data authority blocker ${index}.provider`),
      dataset: nullableString(item.dataset, `data authority blocker ${index}.dataset`),
      ticker: nullableString(item.ticker, `data authority blocker ${index}.ticker`),
    };
  });
  const sources = requiredArray(value.sources, "data authority sources").map((item, index) => {
    requiredExactObject(item, `data authority source ${index}`, new Set([
      "provider", "dataset", "role", "state", "latest_available_at",
    ]));
    return {
      provider: requiredString(item.provider, `data authority source ${index}.provider`),
      dataset: requiredString(item.dataset, `data authority source ${index}.dataset`),
      role: requiredString(item.role, `data authority source ${index}.role`),
      state: requiredEnum(item.state, `data authority source ${index}.state`, AUTHORITY_SOURCE_STATES),
      latest_available_at: item.latest_available_at === null
        ? null
        : requiredTimestamp(item.latest_available_at, `data authority source ${index}.latest_available_at`),
    };
  });
  if (sources.length > 8) {
    throw new ApiError(500, "invalid_response", "data authority sources exceed the formal manifest.");
  }
  const snapshotAge = nullableNumber(value.snapshot_age_seconds, "data authority snapshot age");
  if (snapshotAge !== null && (!Number.isInteger(snapshotAge) || snapshotAge < 0)) {
    throw new ApiError(500, "invalid_response", "data authority snapshot age is invalid.");
  }
  return {
    state: requiredEnum(value.state, "data authority state", AUTHORITY_STATES),
    active_snapshot_id: nullableString(value.active_snapshot_id, "data authority snapshot id"),
    as_of: value.as_of === null ? null : requiredTimestamp(value.as_of, "data authority as of"),
    latest_session: value.latest_session === null ? null : requiredDateString(value.latest_session, "data authority session"),
    snapshot_age_seconds: snapshotAge,
    progress: {
      completed,
      total,
      next_retry_at: value.progress.next_retry_at === null
        ? null
        : requiredTimestamp(value.progress.next_retry_at, "data authority retry time"),
    },
    blockers,
    sources,
  };
}

function decodeDataAuthorityRequirement(value: unknown, index: number): DataAuthorityRequirement {
  requiredExactObject(value, `data authority requirement ${index}`, new Set([
    "requirement_id", "provider", "dataset", "terms_url", "permissions",
    "required", "document_checksum", "captured_at", "confirmed_until",
  ]));
  const checksum = nullableString(value.document_checksum, `data authority requirement ${index}.checksum`);
  if (checksum !== null && !/^[0-9a-f]{64}$/.test(checksum)) {
    throw new ApiError(500, "invalid_response", "data authority checksum is invalid.");
  }
  const termsUrl = requiredString(value.terms_url, `data authority requirement ${index}.terms_url`);
  if (!termsUrl.startsWith("https://")) {
    throw new ApiError(500, "invalid_response", "data authority terms URL is invalid.");
  }
  return {
    requirement_id: requiredString(value.requirement_id, `data authority requirement ${index}.id`),
    provider: requiredString(value.provider, `data authority requirement ${index}.provider`),
    dataset: requiredString(value.dataset, `data authority requirement ${index}.dataset`),
    terms_url: termsUrl,
    permissions: requiredArray(value.permissions, `data authority requirement ${index}.permissions`).map(
      (item) => requiredEnum(item, `data authority requirement ${index}.permission`, AUTHORITY_PERMISSIONS),
    ),
    required: value.required === undefined
      ? true // Older eight-source cores did not publish this flag.
      : requiredBoolean(value.required, `data authority requirement ${index}.required`),
    document_checksum: checksum,
    captured_at: value.captured_at === null
      ? null
      : requiredTimestamp(value.captured_at, `data authority requirement ${index}.captured_at`),
    confirmed_until: value.confirmed_until == null
      ? null
      : requiredTimestamp(value.confirmed_until, `data authority requirement ${index}.confirmed_until`),
  };
}

function decodeDataAuthorityRequirements(value: unknown): { items: DataAuthorityRequirement[] } {
  requiredExactObject(value, "data authority requirements", new Set(["items"]));
  const items = requiredArray(value.items, "data authority requirements.items").map(
    decodeDataAuthorityRequirement,
  );
  if (items.length > 10) {
    throw new ApiError(500, "invalid_response", "data authority requirements exceed the manifest.");
  }
  return { items };
}

function decodeDataUsageGrant(value: unknown): DataUsageGrant {
  requiredExactObject(value, "data usage grant", new Set([
    "provider", "dataset", "license_attestation_id", "permissions", "expires_at", "checksum",
  ]));
  const license = requiredString(value.license_attestation_id, "data usage grant attestation");
  const checksum = requiredString(value.checksum, "data usage grant checksum");
  if (!/^[0-9a-f]{64}$/.test(license) || !/^[0-9a-f]{64}$/.test(checksum)) {
    throw new ApiError(500, "invalid_response", "data usage grant checksum is invalid.");
  }
  return {
    provider: requiredString(value.provider, "data usage grant provider"),
    dataset: requiredString(value.dataset, "data usage grant dataset"),
    license_attestation_id: license,
    permissions: requiredArray(value.permissions, "data usage grant permissions").map(
      (item) => requiredEnum(item, "data usage grant permission", AUTHORITY_PERMISSIONS),
    ),
    expires_at: requiredTimestamp(value.expires_at, "data usage grant expiry"),
    checksum,
  };
}

function requiredDateString(value: unknown, label: string): string {
  const item = requiredString(value, label);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(item) || Number.isNaN(Date.parse(`${item}T00:00:00Z`))) {
    throw new ApiError(500, "invalid_response", `${label} is not a date.`);
  }
  return item;
}

function decodeOperationsStatus(value: unknown): OperationsStatus {
  requiredExactObject(
    value,
    "operations status",
    new Set([
      "service", "runner", "last_completed_session", "current_run", "next_due_at",
      "evidence", "backup", "maturity", "limitations", "generated_at",
    ]),
  );
  if (value.service !== "running") throw new ApiError(500, "invalid_response", "operations service is invalid.");
  const runner = requiredEnum(value.runner, "operations runner", new Set(["idle", "queued", "running", "failed"] as const));
  requiredExactObject(value.evidence, "operations evidence", new Set(["state", "sip", "corporate_actions", "sec", "latest_receipt_at"]));
  const evidence = {
    state: requiredEnum(value.evidence.state, "operations evidence state", OPERATIONS_STATES),
    sip: requiredEnum(value.evidence.sip, "operations SIP", new Set(["unavailable", "stale", "healthy"] as const)),
    corporate_actions: requiredEnum(value.evidence.corporate_actions, "operations corporate actions", OPERATIONS_STATES),
    sec: requiredEnum(value.evidence.sec, "operations SEC", new Set(["unavailable", "stale", "healthy"] as const)),
    latest_receipt_at: value.evidence.latest_receipt_at === null ? null : requiredTimestamp(value.evidence.latest_receipt_at, "operations latest receipt"),
  };
  requiredExactObject(value.backup, "operations backup", new Set(["state", "latest_backup_id", "last_verified_at"]));
  const backup = {
    state: requiredEnum(value.backup.state, "operations backup state", new Set(["unavailable", "stale", "healthy"] as const)),
    latest_backup_id: value.backup.latest_backup_id === null ? null : requiredBoundedString(value.backup.latest_backup_id, "operations backup id", 64),
    last_verified_at: value.backup.last_verified_at === null ? null : requiredTimestamp(value.backup.last_verified_at, "operations backup time"),
  };
  requiredExactObject(value.maturity, "operations maturity", new Set(["monthly_observations", "monthly_required", "shadow_sessions", "shadow_required"]));
  const maturity = {
    monthly_observations: requiredInteger(value.maturity.monthly_observations, "monthly observations"),
    monthly_required: requiredInteger(value.maturity.monthly_required, "monthly required"),
    shadow_sessions: requiredInteger(value.maturity.shadow_sessions, "shadow sessions"),
    shadow_required: requiredInteger(value.maturity.shadow_required, "shadow required"),
  };
  if (maturity.monthly_observations < 0 || maturity.monthly_required !== 20 || maturity.shadow_sessions < 0 || maturity.shadow_required !== 63) {
    throw new ApiError(500, "invalid_response", "operations maturity is invalid.");
  }
  const limitations = requiredArray(value.limitations, "operations limitations").map((item) => requiredEnum(item, "operations limitation", OPERATIONS_LIMITATIONS));
  if (limitations.length > 5 || new Set(limitations).size !== limitations.length) throw new ApiError(500, "invalid_response", "operations limitations are invalid.");
  let currentRun: OperationsStatus["current_run"] = null;
  if (value.current_run !== null) {
    requiredExactObject(value.current_run, "operations current run", new Set(["id", "target_session", "status", "phases"]));
    const phases = requiredArray(value.current_run.phases, "operations phases").map((item) => requiredEnum(item, "operations phase", OPERATIONS_PHASES));
    if (phases.length > OPERATIONS_PHASES.size || new Set(phases).size !== phases.length) throw new ApiError(500, "invalid_response", "operations phases are invalid.");
    currentRun = {
      id: requiredBoundedString(value.current_run.id, "operations run id", 64),
      target_session: requiredDateString(value.current_run.target_session, "operations target session"),
      status: requiredEnum(value.current_run.status, "operations run status", new Set(["queued", "running", "succeeded", "partial", "failed", "skipped"] as const)),
      phases,
    };
  }
  return {
    service: "running", runner,
    last_completed_session: value.last_completed_session === null ? null : requiredDateString(value.last_completed_session, "operations completed session"),
    current_run: currentRun,
    next_due_at: requiredTimestamp(value.next_due_at, "operations next due"),
    evidence, backup, maturity: maturity as OperationsStatus["maturity"], limitations,
    generated_at: requiredTimestamp(value.generated_at, "operations generated time"),
  };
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

const TODAY_ACTIONS = new Set<TodayDecision["actions"][number]["action"]>([
  "exit", "reduce", "review", "increase", "initiate", "hold",
]);
const TODAY_SIDES = new Set<TodayDecision["actions"][number]["side"]>([
  "sell", "hold", "buy",
]);
const TODAY_REASONS = new Set<TodayDecision["actions"][number]["reason_code"]>([
  "candidate_rank", "holding_review", "target_rebalance",
]);
const EVIDENCE_STATES = new Set(["available", "partial", "unavailable"] as const);
const CAPITAL_EVIDENCE_STATES = new Set<CompanyDecision["strategy_evidence"]["capital_evidence_state"]>([
  "unavailable", "blocked", "historically_qualified", "shadow_observing",
  "capital_reference_ready",
]);
const HOLDING_FACTOR_REASONS = new Set([
  "price_below_minimum", "liquidity_below_minimum", "insufficient_history",
  "low_coverage", "blocked_price_data", "low_factor_coverage",
] as const);

function decodeFactorDetails(value: unknown, label: string): TodayDecision["actions"][number]["factor_details"] {
  if (value === null || value === undefined) return null;
  requiredExactObject(value, label, new Set(["group_scores", "reason_codes"]));
  requiredExactObject(value.group_scores, `${label}.group_scores`, new Set([
    "momentum", "quality", "value", "risk",
  ]));
  const score = (item: unknown, scoreLabel: string): number | null => {
    const result = nullableNumber(item, scoreLabel);
    if (result !== null && (result < 0 || result > 100)) {
      throw new ApiError(500, "invalid_response", `${scoreLabel} is outside 0-100.`);
    }
    return result;
  };
  const reasonCodes = requiredArray(value.reason_codes, `${label}.reason_codes`).map((item, index) => (
    requiredEnum(item, `${label}.reason_codes[${index}]`, HOLDING_FACTOR_REASONS)
  ));
  if (reasonCodes.length !== new Set(reasonCodes).size) {
    throw new ApiError(500, "invalid_response", `${label}.reason_codes contains duplicates.`);
  }
  return {
    group_scores: {
      momentum: score(value.group_scores.momentum, `${label}.group_scores.momentum`),
      quality: score(value.group_scores.quality, `${label}.group_scores.quality`),
      value: score(value.group_scores.value, `${label}.group_scores.value`),
      risk: score(value.group_scores.risk, `${label}.group_scores.risk`),
    },
    reason_codes: reasonCodes,
  };
}

function checksum(value: unknown, label: string): string {
  const result = requiredString(value, label);
  if (!/^[0-9a-f]{64}$/.test(result)) {
    throw new ApiError(500, "invalid_response", `${label} is not a checksum.`);
  }
  return result;
}

function stringArray(value: unknown, label: string): string[] {
  return requiredArray(value, label).map((item, index) => requiredString(item, `${label}[${index}]`));
}

function numberRecord(value: unknown, label: string): Record<string, number> {
  requiredObject(value, label);
  return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, requiredNumber(item, `${label}.${key}`)]));
}

function stringRecord(value: unknown, label: string): Record<string, string> {
  requiredObject(value, label);
  return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, requiredString(item, `${label}.${key}`)]));
}

function dataProviderRecord(value: unknown, label: string): Record<string, string | string[]> {
  requiredObject(value, label);
  return Object.fromEntries(Object.entries(value).map(([key, item]) => {
    if (key === "corporate_actions" && Array.isArray(item)) {
      const sources = item.map((source, index) => requiredString(source, `${label}.${key}[${index}]`));
      if (sources.length === 0 || new Set(sources).size !== sources.length) {
        throw new ApiError(500, "invalid_response", `${label}.${key} sources are invalid.`);
      }
      return [key, sources];
    }
    return [key, requiredString(item, `${label}.${key}`)];
  }));
}

const READINESS_STATES = new Set(["manual_actionable", "research_only", "unavailable"] as const);
const CAPITAL_STATES = new Set(["immature", "historically_qualified", "capital_reference_ready"] as const);
function decodeDecisionReadiness(value: unknown, label: string) {
  requiredExactObject(value, label, new Set([
    "policy_version", "state", "capital_state", "reason_codes", "missing_factor_groups",
    "checksum", "authority", "created_at",
  ]));
  requiredObject(value.authority, `${label}.authority`);
  return {
    policy_version: requiredString(value.policy_version, `${label}.policy_version`),
    state: requiredEnum(value.state, `${label}.state`, READINESS_STATES),
    capital_state: requiredEnum(value.capital_state, `${label}.capital_state`, CAPITAL_STATES),
    reason_codes: stringArray(value.reason_codes, `${label}.reason_codes`),
    missing_factor_groups: stringArray(value.missing_factor_groups, `${label}.missing_factor_groups`),
    checksum: checksum(value.checksum, `${label}.checksum`),
    authority: value.authority,
    ...(value.created_at === undefined
      ? {}
      : { created_at: requiredString(value.created_at, `${label}.created_at`) }),
  };
}

function decodeExecutionPlan(value: unknown, label: string) {
  requiredExactObject(value, label, new Set([
    "id", "checksum", "account_id", "account_snapshot_id", "execution_profile_id",
    "price_snapshot_id", "created_at",
  ]));
  return {
    id: requiredString(value.id, `${label}.id`),
    checksum: checksum(value.checksum, `${label}.checksum`),
    account_id: nullableString(value.account_id, `${label}.account_id`),
    account_snapshot_id: nullableString(value.account_snapshot_id, `${label}.account_snapshot_id`),
    execution_profile_id: nullableString(value.execution_profile_id, `${label}.execution_profile_id`),
    price_snapshot_id: requiredString(value.price_snapshot_id, `${label}.price_snapshot_id`),
    ...(value.created_at === undefined
      ? {}
      : { created_at: requiredString(value.created_at, `${label}.created_at`) }),
  };
}

function decodeAccountAuthority(value: unknown, label: string) {
  requiredExactObject(value, label, new Set([
    "account_id", "ledger_snapshot_id", "account_snapshot_id", "execution_profile_id",
  ]));
  return {
    account_id: requiredString(value.account_id, `${label}.account_id`),
    ledger_snapshot_id: requiredString(value.ledger_snapshot_id, `${label}.ledger_snapshot_id`),
    account_snapshot_id: nullableString(value.account_snapshot_id, `${label}.account_snapshot_id`),
    execution_profile_id: nullableString(value.execution_profile_id, `${label}.execution_profile_id`),
  };
}

function decodeFactorContributions(value: unknown, label: string) {
  return requiredArray(value, label).map((item, index) => {
    const itemLabel = `${label}[${index}]`;
    requiredExactObject(item, itemLabel, new Set([
      "factor_version_id", "family", "standardized_value", "weight", "direction",
      "contribution", "state",
    ]));
    const direction = requiredInteger(item.direction, `${itemLabel}.direction`);
    if (direction !== -1 && direction !== 1) {
      throw new ApiError(500, "invalid_response", `${itemLabel}.direction is invalid.`);
    }
    return {
      factor_version_id: requiredString(
        item.factor_version_id,
        `${itemLabel}.factor_version_id`,
      ),
      family: requiredString(item.family, `${itemLabel}.family`),
      standardized_value: nullableNumber(
        item.standardized_value,
        `${itemLabel}.standardized_value`,
      ),
      weight: requiredNumber(item.weight, `${itemLabel}.weight`),
      direction: direction as -1 | 1,
      contribution: nullableNumber(item.contribution, `${itemLabel}.contribution`),
      state: requiredEnum(
        item.state,
        `${itemLabel}.state`,
        new Set(["available", "missing"] as const),
      ),
    };
  });
}

function decodeTodayAction(value: unknown, label: string): TodayDecision["actions"][number] {
  requiredExactObject(value, label, new Set([
    "ticker", "company_name", "action", "side", "reason_code", "reason", "rank", "score",
    "coverage", "current_holding", "sector", "current_shares", "target_shares", "share_delta",
    "current_price", "current_value", "target_value", "dollar_delta", "current_weight",
    "target_weight", "weight_delta", "cost_basis", "unrealized_return", "risk_share",
    "price_session", "price_source", "positive_drivers", "risk_driver", "factor_contributions", "factor_details", "overlay_state", "evidence",
    "research_target_shares", "research_target_notional", "factor_availability",
    "executable_shares", "executable_notional", "executable_side", "execution_reason_codes",
    "risk_exit", "planned_max_loss", "risk_budget", "kelly_cap",
  ]));
  const action = requiredEnum(value.action, `${label}.action`, TODAY_ACTIONS);
  const side = requiredEnum(value.side, `${label}.side`, TODAY_SIDES);
  if (
    ((action === "exit" || action === "reduce") && side !== "sell")
    || ((action === "increase" || action === "initiate") && side !== "buy")
    || ((action === "review" || action === "hold") && side !== "hold")
  ) {
    throw new ApiError(500, "invalid_response", `${label} action and side conflict.`);
  }
  requiredExactObject(value.evidence, `${label}.evidence`, new Set([
    "snapshot_id", "strategy_version_id", "capital_evidence_checksum", "news_state", "ai_state",
  ]));
  const overlayStates = new Set(["base", "holding_overlay", "syncing", "unavailable"] as const);
  requiredExactObject(value.factor_availability, `${label}.factor_availability`, new Set([
    "momentum", "quality", "value", "risk",
  ]));
  return {
    ticker: requiredString(value.ticker, `${label}.ticker`),
    company_name: requiredString(value.company_name, `${label}.company_name`),
    action,
    side,
    reason_code: requiredEnum(value.reason_code, `${label}.reason_code`, TODAY_REASONS),
    reason: requiredString(value.reason, `${label}.reason`),
    rank: value.rank === null ? null : requiredInteger(value.rank, `${label}.rank`),
    score: nullableNumber(value.score, `${label}.score`),
    coverage: nullableNumber(value.coverage, `${label}.coverage`),
    current_holding: requiredBoolean(value.current_holding, `${label}.current_holding`),
    sector: nullableString(value.sector, `${label}.sector`),
    current_shares: nullableNumber(value.current_shares, `${label}.current_shares`),
    target_shares: nullableNumber(value.target_shares, `${label}.target_shares`),
    share_delta: nullableNumber(value.share_delta, `${label}.share_delta`),
    current_price: nullableNumber(value.current_price, `${label}.current_price`),
    current_value: nullableNumber(value.current_value, `${label}.current_value`),
    target_value: nullableNumber(value.target_value, `${label}.target_value`),
    dollar_delta: nullableNumber(value.dollar_delta, `${label}.dollar_delta`),
    current_weight: nullableNumber(value.current_weight, `${label}.current_weight`),
    target_weight: nullableNumber(value.target_weight, `${label}.target_weight`),
    weight_delta: nullableNumber(value.weight_delta, `${label}.weight_delta`),
    cost_basis: nullableNumber(value.cost_basis, `${label}.cost_basis`),
    unrealized_return: nullableNumber(value.unrealized_return, `${label}.unrealized_return`),
    risk_share: nullableNumber(value.risk_share, `${label}.risk_share`),
    price_session: requiredString(value.price_session, `${label}.price_session`),
    price_source: requiredEnum(value.price_source, `${label}.price_source`, new Set(["latest_adjusted_close"] as const)),
    positive_drivers: stringArray(value.positive_drivers, `${label}.positive_drivers`),
    risk_driver: nullableString(value.risk_driver, `${label}.risk_driver`),
    factor_contributions: value.factor_contributions === undefined
      ? []
      : decodeFactorContributions(value.factor_contributions, `${label}.factor_contributions`),
    factor_details: decodeFactorDetails(value.factor_details, `${label}.factor_details`),
    overlay_state: requiredEnum(value.overlay_state, `${label}.overlay_state`, overlayStates),
    evidence: {
      snapshot_id: requiredString(value.evidence.snapshot_id, `${label}.evidence.snapshot_id`),
      strategy_version_id: requiredString(value.evidence.strategy_version_id, `${label}.evidence.strategy_version_id`),
      capital_evidence_checksum: checksum(value.evidence.capital_evidence_checksum, `${label}.evidence.capital_evidence_checksum`),
      news_state: requiredEnum(value.evidence.news_state, `${label}.evidence.news_state`, EVIDENCE_STATES),
      ai_state: requiredEnum(value.evidence.ai_state, `${label}.evidence.ai_state`, EVIDENCE_STATES),
    },
    research_target_shares: nullableNumber(value.research_target_shares, `${label}.research_target_shares`),
    research_target_notional: nullableNumber(value.research_target_notional, `${label}.research_target_notional`),
    factor_availability: {
      momentum: requiredBoolean(value.factor_availability.momentum, `${label}.factor_availability.momentum`),
      quality: requiredBoolean(value.factor_availability.quality, `${label}.factor_availability.quality`),
      value: requiredBoolean(value.factor_availability.value, `${label}.factor_availability.value`),
      risk: requiredBoolean(value.factor_availability.risk, `${label}.factor_availability.risk`),
    },
    executable_shares: nullableNumber(value.executable_shares, `${label}.executable_shares`),
    executable_notional: nullableNumber(value.executable_notional, `${label}.executable_notional`),
    executable_side: value.executable_side === null
      ? null
      : requiredEnum(value.executable_side, `${label}.executable_side`, TODAY_SIDES),
    execution_reason_codes: stringArray(value.execution_reason_codes, `${label}.execution_reason_codes`),
    risk_exit: value.risk_exit === undefined ? null : nullableNumber(value.risk_exit, `${label}.risk_exit`),
    planned_max_loss: value.planned_max_loss === undefined ? null : nullableNumber(value.planned_max_loss, `${label}.planned_max_loss`),
    risk_budget: value.risk_budget === undefined ? null : nullableNumber(value.risk_budget, `${label}.risk_budget`),
    kelly_cap: value.kelly_cap === undefined ? null : nullableNumber(value.kelly_cap, `${label}.kelly_cap`),
  };
}

function decodeTodayPortfolioSummary(value: unknown, label: string): TodayDecision["portfolio_summary"] {
  requiredExactObject(value, label, new Set([
    "portfolio_id", "position_count", "cash_balance_usd", "holdings_value", "account_value",
    "cash_weight", "volatility", "beta", "maximum_drawdown", "position_concentration", "turnover",
  ]));
  return {
    portfolio_id: requiredString(value.portfolio_id, `${label}.portfolio_id`),
    position_count: requiredInteger(value.position_count, `${label}.position_count`),
    cash_balance_usd: nullableNumber(value.cash_balance_usd, `${label}.cash_balance_usd`),
    holdings_value: nullableNumber(value.holdings_value, `${label}.holdings_value`),
    account_value: nullableNumber(value.account_value, `${label}.account_value`),
    cash_weight: nullableNumber(value.cash_weight, `${label}.cash_weight`),
    volatility: nullableNumber(value.volatility, `${label}.volatility`),
    beta: nullableNumber(value.beta, `${label}.beta`),
    maximum_drawdown: nullableNumber(value.maximum_drawdown, `${label}.maximum_drawdown`),
    position_concentration: nullableNumber(value.position_concentration, `${label}.position_concentration`),
    turnover: nullableNumber(value.turnover, `${label}.turnover`),
  };
}

function decodeCompanyRebalance(value: unknown, label: string): NonNullable<CompanyDecision["portfolio_impact"]>["rebalance"] {
  requiredExactObject(value, label, new Set([
    "price_session", "price_basis", "fractional_shares", "weight_tolerance", "target_position_count",
    "target_position_weight", "sector_position_limit", "recommended_buy_value", "recommended_sell_value",
    "target_cash_value", "projected_cash_after", "balance_basis",
  ]));
  return {
    price_session: requiredString(value.price_session, `${label}.price_session`),
    price_basis: requiredEnum(value.price_basis, `${label}.price_basis`, new Set(["latest_adjusted_close"] as const)),
    fractional_shares: requiredBoolean(value.fractional_shares, `${label}.fractional_shares`),
    weight_tolerance: requiredNumber(value.weight_tolerance, `${label}.weight_tolerance`),
    target_position_count: requiredInteger(value.target_position_count, `${label}.target_position_count`),
    target_position_weight: requiredNumber(value.target_position_weight, `${label}.target_position_weight`),
    sector_position_limit: requiredInteger(value.sector_position_limit, `${label}.sector_position_limit`),
    recommended_buy_value: nullableNumber(value.recommended_buy_value, `${label}.recommended_buy_value`),
    recommended_sell_value: nullableNumber(value.recommended_sell_value, `${label}.recommended_sell_value`),
    target_cash_value: nullableNumber(value.target_cash_value, `${label}.target_cash_value`),
    projected_cash_after: nullableNumber(value.projected_cash_after, `${label}.projected_cash_after`),
    balance_basis: requiredEnum(value.balance_basis, `${label}.balance_basis`, new Set(["holdings_only", "provided_cash"] as const)),
  };
}

function decodeCompanyDecision(value: unknown): CompanyDecision {
  requiredExactObject(value, "company decision", new Set([
    "authority", "company", "official_decision", "portfolio_impact", "price_and_factors",
    "strategy_evidence", "news_evidence", "ai_research_evidence", "history", "data_health",
    "decision_readiness", "execution_plan",
  ]));
  const authority = value.authority === null ? null : (() => {
    requiredExactObject(value.authority, "company decision.authority", new Set([
      "decision_id", "schema_version", "snapshot_id", "strategy_version_id", "portfolio_id",
      "portfolio_checksum", "capital_evidence_checksum", "mode", "session", "generated_at", "checksum",
    ]));
    if (requiredInteger(value.authority.schema_version, "company decision.authority.schema_version") !== 2) {
      throw new ApiError(500, "invalid_response", "company decision authority is not v2.");
    }
    return {
      decision_id: requiredString(value.authority.decision_id, "company decision.authority.decision_id"),
      schema_version: 2 as const,
      snapshot_id: requiredString(value.authority.snapshot_id, "company decision.authority.snapshot_id"),
      strategy_version_id: requiredString(value.authority.strategy_version_id, "company decision.authority.strategy_version_id"),
      portfolio_id: requiredString(value.authority.portfolio_id, "company decision.authority.portfolio_id"),
      portfolio_checksum: checksum(value.authority.portfolio_checksum, "company decision.authority.portfolio_checksum"),
      capital_evidence_checksum: checksum(value.authority.capital_evidence_checksum, "company decision.authority.capital_evidence_checksum"),
      mode: requiredEnum(value.authority.mode, "company decision.authority.mode", new Set(["live"] as const)),
      session: requiredString(value.authority.session, "company decision.authority.session"),
      generated_at: requiredString(value.authority.generated_at, "company decision.authority.generated_at"),
      checksum: checksum(value.authority.checksum, "company decision.authority.checksum"),
    };
  })();
  requiredExactObject(value.company, "company decision.company", new Set(["ticker", "name", "sector", "current_holding"]));
  requiredExactObject(value.price_and_factors, "company decision.price_and_factors", new Set([
    "session", "source", "price", "rank", "score", "coverage", "positive_drivers", "risk_driver", "factor_contributions", "factor_details",
  ]));
  requiredExactObject(value.strategy_evidence, "company decision.strategy_evidence", new Set([
    "strategy_version_id", "capital_evidence_checksum", "capital_evidence_state", "state",
  ]));
  requiredExactObject(value.news_evidence, "company decision.news_evidence", new Set(["state"]));
  requiredExactObject(value.ai_research_evidence, "company decision.ai_research_evidence", new Set(["state"]));
  requiredExactObject(value.data_health, "company decision.data_health", new Set(["state", "limitations"]));
  const official = value.official_decision === null ? null : decodeTodayAction(value.official_decision, "company decision.official_decision");
  const portfolioImpact = value.portfolio_impact === null ? null : (() => {
    requiredExactObject(value.portfolio_impact, "company decision.portfolio_impact", new Set([
      "portfolio_summary", "rebalance", "current_value", "target_value", "dollar_delta", "current_weight", "target_weight",
    ]));
    const summary = decodeTodayPortfolioSummary(value.portfolio_impact.portfolio_summary, "company decision.portfolio_impact.portfolio_summary");
    if (summary === null) throw new ApiError(500, "invalid_response", "company decision portfolio summary is missing.");
    return {
      portfolio_summary: summary,
      rebalance: decodeCompanyRebalance(value.portfolio_impact.rebalance, "company decision.portfolio_impact.rebalance"),
      current_value: nullableNumber(value.portfolio_impact.current_value, "company decision.portfolio_impact.current_value"),
      target_value: nullableNumber(value.portfolio_impact.target_value, "company decision.portfolio_impact.target_value"),
      dollar_delta: nullableNumber(value.portfolio_impact.dollar_delta, "company decision.portfolio_impact.dollar_delta"),
      current_weight: nullableNumber(value.portfolio_impact.current_weight, "company decision.portfolio_impact.current_weight"),
      target_weight: nullableNumber(value.portfolio_impact.target_weight, "company decision.portfolio_impact.target_weight"),
    };
  })();
  const historyActions = new Set([...TODAY_ACTIONS]);
  const historyReasons = new Set([...TODAY_REASONS, "cash_reserve"] as const);
  const history = requiredArray(value.history, "company decision.history").map((item, index) => {
    const label = `company decision.history[${index}]`;
    requiredExactObject(item, label, new Set([
      "decision_id", "schema_version", "session", "generated_at", "action", "reason_code",
      "target_weight", "target_shares", "dollar_delta", "portfolio_id",
    ]));
    const schemaVersion = requiredInteger(item.schema_version, `${label}.schema_version`);
    if (schemaVersion !== 1 && schemaVersion !== 2) throw new ApiError(500, "invalid_response", `${label} schema is invalid.`);
    return {
      decision_id: requiredString(item.decision_id, `${label}.decision_id`),
      schema_version: schemaVersion as 1 | 2,
      session: requiredString(item.session, `${label}.session`),
      generated_at: requiredString(item.generated_at, `${label}.generated_at`),
      action: requiredEnum(item.action, `${label}.action`, historyActions),
      reason_code: requiredEnum(item.reason_code, `${label}.reason_code`, historyReasons),
      target_weight: nullableNumber(item.target_weight, `${label}.target_weight`),
      target_shares: nullableNumber(item.target_shares, `${label}.target_shares`),
      dollar_delta: nullableNumber(item.dollar_delta, `${label}.dollar_delta`),
      portfolio_id: nullableString(item.portfolio_id, `${label}.portfolio_id`),
    };
  });
  return {
    authority,
    decision_readiness: value.decision_readiness === null
      ? null
      : decodeDecisionReadiness(value.decision_readiness, "company decision.decision_readiness"),
    execution_plan: value.execution_plan === null
      ? null
      : decodeExecutionPlan(value.execution_plan, "company decision.execution_plan"),
    company: {
      ticker: requiredString(value.company.ticker, "company decision.company.ticker"),
      name: requiredString(value.company.name, "company decision.company.name"),
      sector: nullableString(value.company.sector, "company decision.company.sector"),
      current_holding: requiredBoolean(value.company.current_holding, "company decision.company.current_holding"),
    },
    official_decision: official,
    portfolio_impact: portfolioImpact,
    price_and_factors: {
      session: requiredString(value.price_and_factors.session, "company decision.price_and_factors.session"),
      source: requiredEnum(value.price_and_factors.source, "company decision.price_and_factors.source", new Set(["latest_adjusted_close"] as const)),
      price: nullableNumber(value.price_and_factors.price, "company decision.price_and_factors.price"),
      rank: value.price_and_factors.rank === null ? null : requiredInteger(value.price_and_factors.rank, "company decision.price_and_factors.rank"),
      score: nullableNumber(value.price_and_factors.score, "company decision.price_and_factors.score"),
      coverage: nullableNumber(value.price_and_factors.coverage, "company decision.price_and_factors.coverage"),
      positive_drivers: stringArray(value.price_and_factors.positive_drivers, "company decision.price_and_factors.positive_drivers"),
      risk_driver: nullableString(value.price_and_factors.risk_driver, "company decision.price_and_factors.risk_driver"),
      factor_contributions: value.price_and_factors.factor_contributions === undefined
        ? []
        : decodeFactorContributions(
          value.price_and_factors.factor_contributions,
          "company decision.price_and_factors.factor_contributions",
        ),
      factor_details: decodeFactorDetails(value.price_and_factors.factor_details, "company decision.price_and_factors.factor_details"),
    },
    strategy_evidence: {
      strategy_version_id: nullableString(value.strategy_evidence.strategy_version_id, "company decision.strategy_evidence.strategy_version_id"),
      capital_evidence_checksum: value.strategy_evidence.capital_evidence_checksum === null ? null : checksum(value.strategy_evidence.capital_evidence_checksum, "company decision.strategy_evidence.capital_evidence_checksum"),
      capital_evidence_state: requiredEnum(value.strategy_evidence.capital_evidence_state, "company decision.strategy_evidence.capital_evidence_state", CAPITAL_EVIDENCE_STATES),
      state: requiredEnum(value.strategy_evidence.state, "company decision.strategy_evidence.state", new Set(["bound", "unavailable"] as const)),
    },
    news_evidence: { state: requiredEnum(value.news_evidence.state, "company decision.news_evidence.state", EVIDENCE_STATES) },
    ai_research_evidence: { state: requiredEnum(value.ai_research_evidence.state, "company decision.ai_research_evidence.state", EVIDENCE_STATES) },
    history,
    data_health: {
      state: requiredEnum(value.data_health.state, "company decision.data_health.state", new Set(["available", "partial", "decision_unavailable"] as const)),
      limitations: stringArray(value.data_health.limitations, "company decision.data_health.limitations"),
    },
  };
}

function decodeTodayDecision(value: unknown): TodayDecision {
  requiredExactObject(value, "today decision", new Set([
    "decision_id", "snapshot_id", "strategy_version_id", "portfolio_checksum", "capital_evidence",
    "mode", "session", "generated_at", "status", "market", "screening", "portfolio",
    "portfolio_summary", "rebalance", "actions", "holds", "unavailable_positions",
    "execution_plan_id", "decision_readiness", "account_authority",
  ]));
  requiredExactObject(value.status, "today decision.status", new Set([
    "snapshot_id", "mode", "state", "latest_session", "created_at", "provider", "symbol_count",
    "providers", "crosscheck_status", "fundamental_coverage", "macro_latest_date",
    "partial_count", "exclusions", "can_generate",
  ]));
  requiredExactObject(value.market, "today decision.market", new Set([
    "snapshot_id", "session", "regime", "indices", "breadth",
  ]));
  requiredExactObject(value.market.regime, "today decision.market.regime", new Set([
    "score", "label", "components", "explanations", "ten_year_yield",
  ]));
  requiredExactObject(value.market.indices, "today decision.market.indices", new Set(["SPY", "QQQ", "SPY_RV20", "SPY_RV20_PERCENTILE", "TNX"]));
  requiredExactObject(value.screening, "today decision.screening", new Set([
    "id", "snapshot_id", "mode", "session", "strategy", "strategy_version_id",
    "eligible_count", "excluded_count", "rows", "created_at",
  ]));
  const screeningRows = requiredArray(value.screening.rows, "today decision.screening.rows").map((row, index) => {
    const label = `today decision.screening.rows[${index}]`;
    requiredExactObject(row, label, new Set([
      "ticker", "sector", "reference_price", "eligible", "rank", "status", "total_score",
      "momentum_score", "quality_score", "value_score", "risk_score", "factor_coverage",
      "positive_drivers", "risk_driver", "factor_contributions", "exclusion_reasons", "risk_exit",
    ]));
    const exclusionReasons = requiredArray(row.exclusion_reasons, `${label}.exclusion_reasons`).map((reason, reasonIndex) => {
      const reasonLabel = `${label}.exclusion_reasons[${reasonIndex}]`;
      requiredExactObject(reason, reasonLabel, new Set(["code", "message", "observed", "threshold"]));
      const scalar = (item: unknown, itemLabel: string): string | number | null | undefined => {
        if (item === undefined) return undefined;
        if (item === null || typeof item === "string") return item;
        return requiredNumber(item, itemLabel);
      };
      return {
        code: requiredString(reason.code, `${reasonLabel}.code`),
        message: requiredString(reason.message, `${reasonLabel}.message`),
        ...(reason.observed === undefined ? {} : { observed: scalar(reason.observed, `${reasonLabel}.observed`) }),
        ...(reason.threshold === undefined ? {} : { threshold: scalar(reason.threshold, `${reasonLabel}.threshold`) }),
      };
    });
    return {
      ticker: requiredString(row.ticker, `${label}.ticker`),
      sector: requiredString(row.sector, `${label}.sector`),
      reference_price: requiredNumber(row.reference_price, `${label}.reference_price`),
      eligible: requiredBoolean(row.eligible, `${label}.eligible`),
      rank: row.rank === null ? null : requiredInteger(row.rank, `${label}.rank`),
      status: requiredEnum(row.status, `${label}.status`, new Set(["candidate", "watch", "outside", "excluded"] as const)),
      total_score: requiredNumber(row.total_score, `${label}.total_score`),
      momentum_score: nullableNumber(row.momentum_score, `${label}.momentum_score`),
      quality_score: nullableNumber(row.quality_score, `${label}.quality_score`),
      value_score: nullableNumber(row.value_score, `${label}.value_score`),
      risk_score: nullableNumber(row.risk_score, `${label}.risk_score`),
      risk_exit: row.risk_exit === undefined ? null : nullableNumber(row.risk_exit, `${label}.risk_exit`),
      factor_coverage: requiredNumber(row.factor_coverage, `${label}.factor_coverage`),
      positive_drivers: stringArray(row.positive_drivers, `${label}.positive_drivers`),
      risk_driver: requiredString(row.risk_driver, `${label}.risk_driver`),
      factor_contributions: row.factor_contributions === undefined
        ? []
        : decodeFactorContributions(row.factor_contributions, `${label}.factor_contributions`),
      exclusion_reasons: exclusionReasons,
    };
  });
  const portfolio = value.portfolio === null ? null : (() => {
    requiredExactObject(value.portfolio, "today decision.portfolio", new Set([
      "id", "name", "mode", "cash_balance_usd", "positions",
    ]));
    return {
      id: requiredString(value.portfolio.id, "today decision.portfolio.id"),
      name: requiredString(value.portfolio.name, "today decision.portfolio.name"),
      mode: decodeDataMode(value.portfolio.mode, "today decision.portfolio.mode"),
      cash_balance_usd: nullableNumber(value.portfolio.cash_balance_usd, "today decision.portfolio.cash_balance_usd"),
      positions: requiredArray(value.portfolio.positions, "today decision.portfolio.positions").map((position, index) => {
        const label = `today decision.portfolio.positions[${index}]`;
        requiredExactObject(position, label, new Set(["ticker", "shares", "cost_basis"]));
        return {
          ticker: requiredString(position.ticker, `${label}.ticker`),
          shares: requiredNumber(position.shares, `${label}.shares`),
          ...(position.cost_basis === undefined ? {} : { cost_basis: nullableNumber(position.cost_basis, `${label}.cost_basis`) }),
        };
      }),
    };
  })();
  const summary = value.portfolio_summary === null ? null : decodeTodayPortfolioSummary(value.portfolio_summary, "today decision.portfolio_summary");
  const rebalance = value.rebalance === null ? null : (() => {
    requiredExactObject(value.rebalance, "today decision.rebalance", new Set([
      "portfolio_value", "holdings_value", "cash_balance_usd", "cash_used_for_planning",
      "account_value", "target_cash_value", "projected_cash_after", "balance_basis", "price_session",
      "price_basis", "fractional_shares", "weight_tolerance", "target_position_count",
      "target_position_weight", "sector_position_limit", "recommended_buy_value", "recommended_sell_value",
    ]));
    return {
      portfolio_value: requiredNumber(value.rebalance.portfolio_value, "today decision.rebalance.portfolio_value"),
      holdings_value: requiredNumber(value.rebalance.holdings_value, "today decision.rebalance.holdings_value"),
      cash_balance_usd: nullableNumber(value.rebalance.cash_balance_usd, "today decision.rebalance.cash_balance_usd"),
      cash_used_for_planning: requiredNumber(value.rebalance.cash_used_for_planning, "today decision.rebalance.cash_used_for_planning"),
      account_value: requiredNumber(value.rebalance.account_value, "today decision.rebalance.account_value"),
      target_cash_value: requiredNumber(value.rebalance.target_cash_value, "today decision.rebalance.target_cash_value"),
      projected_cash_after: requiredNumber(value.rebalance.projected_cash_after, "today decision.rebalance.projected_cash_after"),
      balance_basis: requiredEnum(value.rebalance.balance_basis, "today decision.rebalance.balance_basis", new Set(["holdings_only", "provided_cash"] as const)),
      price_session: requiredString(value.rebalance.price_session, "today decision.rebalance.price_session"),
      price_basis: requiredEnum(value.rebalance.price_basis, "today decision.rebalance.price_basis", new Set(["latest_adjusted_close"] as const)),
      fractional_shares: requiredBoolean(value.rebalance.fractional_shares, "today decision.rebalance.fractional_shares"),
      weight_tolerance: requiredNumber(value.rebalance.weight_tolerance, "today decision.rebalance.weight_tolerance"),
      target_position_count: requiredInteger(value.rebalance.target_position_count, "today decision.rebalance.target_position_count"),
      target_position_weight: requiredNumber(value.rebalance.target_position_weight, "today decision.rebalance.target_position_weight"),
      sector_position_limit: requiredInteger(value.rebalance.sector_position_limit, "today decision.rebalance.sector_position_limit"),
      recommended_buy_value: requiredNumber(value.rebalance.recommended_buy_value, "today decision.rebalance.recommended_buy_value"),
      recommended_sell_value: requiredNumber(value.rebalance.recommended_sell_value, "today decision.rebalance.recommended_sell_value"),
    };
  })();
  const capitalEvidence = value.capital_evidence === null ? null : (() => {
    requiredExactObject(value.capital_evidence, "today decision.capital_evidence", new Set(["state", "checksum", "limitations", "kelly_cap"]));
    return {
      state: requiredEnum(value.capital_evidence.state, "today decision.capital_evidence.state", CAPITAL_EVIDENCE_STATES),
      checksum: checksum(value.capital_evidence.checksum, "today decision.capital_evidence.checksum"),
      limitations: stringArray(value.capital_evidence.limitations, "today decision.capital_evidence.limitations"),
      kelly_cap: value.capital_evidence.kelly_cap === undefined ? null : nullableNumber(value.capital_evidence.kelly_cap, "today decision.capital_evidence.kelly_cap"),
    };
  })();
  const unavailable = requiredArray(value.unavailable_positions, "today decision.unavailable_positions").map((item, index) => {
    const label = `today decision.unavailable_positions[${index}]`;
    requiredExactObject(item, label, new Set(["ticker", "sync_state", "reason_code"]));
    return {
      ticker: requiredString(item.ticker, `${label}.ticker`),
      sync_state: requiredString(item.sync_state, `${label}.sync_state`),
      reason_code: requiredString(item.reason_code, `${label}.reason_code`),
    };
  });
  const exclusions = requiredArray(value.status.exclusions, "today decision.status.exclusions").map((item, index) => {
    const label = `today decision.status.exclusions[${index}]`;
    requiredExactObject(item, label, new Set(["ticker", "code", "message"]));
    return {
      ...(item.ticker === undefined ? {} : { ticker: requiredString(item.ticker, `${label}.ticker`) }),
      code: requiredString(item.code, `${label}.code`),
      message: requiredString(item.message, `${label}.message`),
    };
  });
  return {
    decision_id: nullableString(value.decision_id, "today decision.decision_id"),
    execution_plan_id: nullableString(value.execution_plan_id, "today decision.execution_plan_id"),
    decision_readiness: decodeDecisionReadiness(value.decision_readiness, "today decision.decision_readiness"),
    account_authority: value.account_authority === null
      ? null
      : decodeAccountAuthority(value.account_authority, "today decision.account_authority"),
    snapshot_id: requiredString(value.snapshot_id, "today decision.snapshot_id"),
    strategy_version_id: nullableString(value.strategy_version_id, "today decision.strategy_version_id"),
    portfolio_checksum: value.portfolio_checksum === null ? null : checksum(value.portfolio_checksum, "today decision.portfolio_checksum"),
    capital_evidence: capitalEvidence,
    mode: decodeDataMode(value.mode, "today decision.mode"),
    session: requiredString(value.session, "today decision.session"),
    generated_at: requiredString(value.generated_at, "today decision.generated_at"),
    status: {
      snapshot_id: requiredString(value.status.snapshot_id, "today decision.status.snapshot_id"),
      mode: decodeDataMode(value.status.mode, "today decision.status.mode"),
      state: requiredEnum(value.status.state, "today decision.status.state", new Set(["fresh", "stale", "blocked", "partial"] as const)),
      latest_session: requiredString(value.status.latest_session, "today decision.status.latest_session"),
      created_at: requiredString(value.status.created_at, "today decision.status.created_at"),
      provider: requiredString(value.status.provider, "today decision.status.provider"),
      providers: dataProviderRecord(value.status.providers, "today decision.status.providers"),
      crosscheck_status: nullableString(value.status.crosscheck_status, "today decision.status.crosscheck_status"),
      fundamental_coverage: nullableNumber(value.status.fundamental_coverage, "today decision.status.fundamental_coverage"),
      macro_latest_date: nullableString(value.status.macro_latest_date, "today decision.status.macro_latest_date"),
      symbol_count: requiredInteger(value.status.symbol_count, "today decision.status.symbol_count"),
      partial_count: requiredInteger(value.status.partial_count, "today decision.status.partial_count"),
      exclusions,
      can_generate: requiredBoolean(value.status.can_generate, "today decision.status.can_generate"),
    },
    market: {
      snapshot_id: requiredString(value.market.snapshot_id, "today decision.market.snapshot_id"),
      session: requiredString(value.market.session, "today decision.market.session"),
      regime: {
        score: requiredNumber(value.market.regime.score, "today decision.market.regime.score"),
        label: requiredEnum(value.market.regime.label, "today decision.market.regime.label", new Set(["risk_off", "neutral", "risk_on"] as const)),
        components: numberRecord(value.market.regime.components, "today decision.market.regime.components"),
        explanations: stringRecord(value.market.regime.explanations, "today decision.market.regime.explanations"),
        ten_year_yield: requiredNumber(value.market.regime.ten_year_yield, "today decision.market.regime.ten_year_yield"),
      },
      indices: {
        SPY: requiredNumber(value.market.indices.SPY, "today decision.market.indices.SPY"),
        QQQ: requiredNumber(value.market.indices.QQQ, "today decision.market.indices.QQQ"),
        SPY_RV20: requiredNumber(value.market.indices.SPY_RV20, "today decision.market.indices.SPY_RV20"),
        SPY_RV20_PERCENTILE: requiredNumber(value.market.indices.SPY_RV20_PERCENTILE, "today decision.market.indices.SPY_RV20_PERCENTILE"),
        TNX: requiredNumber(value.market.indices.TNX, "today decision.market.indices.TNX"),
      },
      breadth: requiredNumber(value.market.breadth, "today decision.market.breadth"),
    },
    screening: {
      id: requiredString(value.screening.id, "today decision.screening.id"),
      snapshot_id: requiredString(value.screening.snapshot_id, "today decision.screening.snapshot_id"),
      mode: decodeDataMode(value.screening.mode, "today decision.screening.mode"),
      session: requiredString(value.screening.session, "today decision.screening.session"),
      strategy: requiredString(value.screening.strategy, "today decision.screening.strategy"),
      strategy_version_id: nullableString(value.screening.strategy_version_id, "today decision.screening.strategy_version_id"),
      eligible_count: requiredInteger(value.screening.eligible_count, "today decision.screening.eligible_count"),
      excluded_count: requiredInteger(value.screening.excluded_count, "today decision.screening.excluded_count"),
      rows: screeningRows,
      created_at: requiredString(value.screening.created_at, "today decision.screening.created_at"),
    },
    portfolio,
    portfolio_summary: summary,
    rebalance,
    actions: requiredArray(value.actions, "today decision.actions").map((item, index) => decodeTodayAction(item, `today decision.actions[${index}]`)),
    holds: requiredArray(value.holds, "today decision.holds").map((item, index) => decodeTodayAction(item, `today decision.holds[${index}]`)),
    unavailable_positions: unavailable,
  };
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

const RESEARCH_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/;
const RESEARCH_CHECKSUM = /^[0-9a-f]{64}$/;
const RESEARCH_CURSOR = /^[A-Za-z0-9_-]+$/;
const RESEARCH_IDEMPOTENCY_KEY = /^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$/;
const RESEARCH_FAILURES: Readonly<
  Record<ResearchFailureCode, { message: string; retryable: boolean }>
> = {
  insufficient_history: {
    message: "The required research history is incomplete.",
    retryable: false,
  },
  point_in_time_invalid: {
    message: "The point-in-time research evidence is invalid.",
    retryable: false,
  },
  lookahead_detected: {
    message: "Future information was detected in the evidence.",
    retryable: false,
  },
  provider_coverage_low: {
    message: "Required provider coverage is below the threshold.",
    retryable: true,
  },
  judge_gate_failed: {
    message: "The strategy has not passed every fixed promotion gate.",
    retryable: false,
  },
  backtest_execution_failed: {
    message: "The fixed backtest could not be completed.",
    retryable: false,
  },
  stale_evidence: {
    message: "The promotion evidence is stale and must be refreshed.",
    retryable: true,
  },
  activation_conflict: {
    message: "The active strategy changed; reload before retrying.",
    retryable: true,
  },
  live_refresh_failed: {
    message: "The LIVE refresh failed; the prior strategy remains active.",
    retryable: true,
  },
  agent_failed: {
    message: "The research Agent stopped without a promotable result.",
    retryable: true,
  },
};
const RESEARCH_FAILURE_CODES = new Set<ResearchFailureCode>(
  Object.keys(RESEARCH_FAILURES) as ResearchFailureCode[],
);
const FACTOR_GATE_CODES = [
  "minimum_price_market_sessions",
  "minimum_sec_quarters",
  "minimum_news_sessions",
  "minimum_news_clusters",
  "minimum_median_coverage",
  "minimum_fold_coverage",
  "minimum_rank_ic_20d",
  "minimum_icir",
  "minimum_direction_hit_rate",
  "minimum_aligned_horizons",
  "maximum_reverse_rank_ic",
  "minimum_quintile_fold_ratio",
  "minimum_neutralized_rank_ic",
  "maximum_rank_correlation",
  "minimum_ablation_sharpe_gain",
  "minimum_deflated_sharpe_probability",
  "optional_source_coverage",
] as const satisfies readonly FactorGateCode[];
const FACTOR_GATE_CODE_SET = new Set<FactorGateCode>(FACTOR_GATE_CODES);
const FACTOR_GATE_STATES = new Set<FactorGate["state"]>([
  "passed",
  "failed",
  "warning",
  "not_applicable",
]);
const FACTOR_SOURCES = new Set<FactorVersionSummary["source_dependencies"][number]>([
  "price_volume",
  "market",
  "sec",
  "news_ai",
]);
const FACTOR_HORIZONS = new Set<FactorVersionSummary["primary_horizon"]>([1, 5, 20, 60]);
const FACTOR_VERDICTS = new Set<FactorEvaluation["verdict"]>([
  "qualified",
  "limited",
  "blocked",
  "failed",
]);
const FACTOR_GATE_STATES_BY_CODE: Readonly<
  Partial<Record<FactorGateCode, ReadonlySet<FactorGate["state"]>>>
> = {
  optional_source_coverage: new Set(["passed", "warning", "not_applicable"]),
};

function requiredBoundedString(value: unknown, label: string, maximum: number): string {
  const text = requiredNonblankString(value, label);
  if ([...text].length > maximum) {
    throw new ApiError(500, "invalid_response", `${label} is too long.`);
  }
  return text;
}

function requiredResearchId(value: unknown, label: string): string {
  const text = requiredString(value, label);
  if (!RESEARCH_ID.test(text)) {
    throw new ApiError(500, "invalid_response", `${label} is invalid.`);
  }
  return text;
}

function requiredResearchChecksum(value: unknown, label: string): string {
  const text = requiredString(value, label);
  if (!RESEARCH_CHECKSUM.test(text)) {
    throw new ApiError(500, "invalid_response", `${label} is invalid.`);
  }
  return text;
}

function nullableInteger(value: unknown, label: string): number | null {
  return value === null ? null : requiredInteger(value, label);
}

function decodeResearchCursor(value: unknown, label: string): string | null {
  const cursor = nullableString(value, label);
  if (cursor !== null && (cursor.length > 512 || !RESEARCH_CURSOR.test(cursor))) {
    throw new ApiError(500, "invalid_response", `${label} is invalid.`);
  }
  return cursor;
}

function requireUnique<T>(items: readonly T[], label: string): void {
  if (new Set(items).size !== items.length) {
    throw new ApiError(500, "invalid_response", `${label} contains duplicates.`);
  }
}

function decodeResearchFailure(value: unknown): ResearchFailure {
  requiredExactObject(value, "research failure", new Set(["code", "retryable", "message"]));
  const code = requiredEnum(value.code, "research failure.code", RESEARCH_FAILURE_CODES);
  const retryable = requiredBoolean(value.retryable, "research failure.retryable");
  const message = requiredBoundedString(value.message, "research failure.message", 500);
  const fixed = RESEARCH_FAILURES[code];
  if (retryable !== fixed.retryable || message !== fixed.message) {
    throw new ApiError(500, "invalid_response", "research failure is not a fixed safe error.");
  }
  return { code, retryable, message };
}

function decodeFactorMetrics(value: unknown): FactorMetrics {
  const keys = [
    "minimum_price_market_sessions",
    "minimum_sec_quarters",
    "minimum_news_sessions",
    "minimum_news_clusters",
    "minimum_median_coverage",
    "minimum_fold_coverage",
    "minimum_rank_ic_20d",
    "minimum_icir",
    "minimum_direction_hit_rate",
    "minimum_aligned_horizons",
    "maximum_reverse_rank_ic",
    "minimum_quintile_fold_ratio",
    "minimum_neutralized_rank_ic",
    "maximum_rank_correlation",
    "minimum_ablation_sharpe_gain",
    "minimum_deflated_sharpe_probability",
    "optional_source_coverage",
  ];
  requiredExactObject(value, "factor metrics", new Set(keys));
  return {
    minimum_price_market_sessions: nullableInteger(
      value.minimum_price_market_sessions,
      "factor metrics.minimum_price_market_sessions",
    ),
    minimum_sec_quarters: nullableInteger(
      value.minimum_sec_quarters,
      "factor metrics.minimum_sec_quarters",
    ),
    minimum_news_sessions: nullableInteger(
      value.minimum_news_sessions,
      "factor metrics.minimum_news_sessions",
    ),
    minimum_news_clusters: nullableInteger(
      value.minimum_news_clusters,
      "factor metrics.minimum_news_clusters",
    ),
    minimum_median_coverage: nullableNumber(
      value.minimum_median_coverage,
      "factor metrics.minimum_median_coverage",
    ),
    minimum_fold_coverage: nullableNumber(
      value.minimum_fold_coverage,
      "factor metrics.minimum_fold_coverage",
    ),
    minimum_rank_ic_20d: nullableNumber(
      value.minimum_rank_ic_20d,
      "factor metrics.minimum_rank_ic_20d",
    ),
    minimum_icir: nullableNumber(value.minimum_icir, "factor metrics.minimum_icir"),
    minimum_direction_hit_rate: nullableNumber(
      value.minimum_direction_hit_rate,
      "factor metrics.minimum_direction_hit_rate",
    ),
    minimum_aligned_horizons: nullableInteger(
      value.minimum_aligned_horizons,
      "factor metrics.minimum_aligned_horizons",
    ),
    maximum_reverse_rank_ic: nullableNumber(
      value.maximum_reverse_rank_ic,
      "factor metrics.maximum_reverse_rank_ic",
    ),
    minimum_quintile_fold_ratio: nullableNumber(
      value.minimum_quintile_fold_ratio,
      "factor metrics.minimum_quintile_fold_ratio",
    ),
    minimum_neutralized_rank_ic: nullableNumber(
      value.minimum_neutralized_rank_ic,
      "factor metrics.minimum_neutralized_rank_ic",
    ),
    maximum_rank_correlation: nullableNumber(
      value.maximum_rank_correlation,
      "factor metrics.maximum_rank_correlation",
    ),
    minimum_ablation_sharpe_gain: nullableNumber(
      value.minimum_ablation_sharpe_gain,
      "factor metrics.minimum_ablation_sharpe_gain",
    ),
    minimum_deflated_sharpe_probability: nullableNumber(
      value.minimum_deflated_sharpe_probability,
      "factor metrics.minimum_deflated_sharpe_probability",
    ),
    optional_source_coverage: nullableNumber(
      value.optional_source_coverage,
      "factor metrics.optional_source_coverage",
    ),
  };
}

function decodeFactorGate(value: unknown, index: number): FactorGate {
  const label = `factor gate[${index}]`;
  requiredExactObject(
    value,
    label,
    new Set(["code", "state", "actual", "threshold", "hard", "reason"]),
  );
  const code = requiredEnum(value.code, `${label}.code`, FACTOR_GATE_CODE_SET);
  const state = requiredEnum(value.state, `${label}.state`, FACTOR_GATE_STATES);
  if (FACTOR_GATE_STATES_BY_CODE[code] && !FACTOR_GATE_STATES_BY_CODE[code]?.has(state)) {
    throw new ApiError(500, "invalid_response", `${label}.state is invalid for its code.`);
  }
  return {
    code,
    state,
    actual: nullableNumber(value.actual, `${label}.actual`),
    threshold: nullableNumber(value.threshold, `${label}.threshold`),
    hard: requiredBoolean(value.hard, `${label}.hard`),
    reason: rejectUnsafeResearchText(
      requiredBoundedString(value.reason, `${label}.reason`, 500),
      `${label}.reason`,
    ),
  };
}

function decodeFactorEvaluation(value: unknown): FactorEvaluation {
  requiredExactObject(
    value,
    "factor evaluation",
    new Set([
      "id",
      "factor_version_id",
      "context_snapshot_id",
      "data_manifest_checksum",
      "judge_policy_version",
      "metrics",
      "gates",
      "verdict",
      "checksum",
      "created_at",
    ]),
  );
  const gates = requiredArray(value.gates, "factor evaluation.gates").map(decodeFactorGate);
  if (
    gates.length !== FACTOR_GATE_CODES.length
    || gates.some((gate, index) => gate.code !== FACTOR_GATE_CODES[index])
  ) {
    throw new ApiError(500, "invalid_response", "factor evaluation gates are incomplete.");
  }
  const policy = requiredString(value.judge_policy_version, "factor evaluation.judge_policy_version");
  if (policy !== "factor-promotion-v1") {
    throw new ApiError(500, "invalid_response", "factor evaluation policy is invalid.");
  }
  return {
    id: requiredResearchId(value.id, "factor evaluation.id"),
    factor_version_id: requiredResearchId(
      value.factor_version_id,
      "factor evaluation.factor_version_id",
    ),
    context_snapshot_id: requiredResearchId(
      value.context_snapshot_id,
      "factor evaluation.context_snapshot_id",
    ),
    data_manifest_checksum: requiredResearchChecksum(
      value.data_manifest_checksum,
      "factor evaluation.data_manifest_checksum",
    ),
    judge_policy_version: policy,
    metrics: decodeFactorMetrics(value.metrics),
    gates,
    verdict: requiredEnum(value.verdict, "factor evaluation.verdict", FACTOR_VERDICTS),
    checksum: requiredResearchChecksum(value.checksum, "factor evaluation.checksum"),
    created_at: requiredTimestamp(value.created_at, "factor evaluation.created_at"),
  };
}

function decodeFactorVersionSummary(value: unknown): FactorVersionSummary {
  requiredExactObject(
    value,
    "factor version",
    new Set([
      "id",
      "name",
      "family",
      "source_dependencies",
      "expected_direction",
      "primary_horizon",
      "code_checksum",
      "parent_factor_version_id",
      "created_by_run_id",
      "created_at",
      "latest_evaluation",
    ]),
  );
  const sourceDependencies = requiredArray(
    value.source_dependencies,
    "factor version.source_dependencies",
  ).map((item, index) => requiredEnum(
    item,
    `factor version.source_dependencies[${index}]`,
    FACTOR_SOURCES,
  ));
  if (sourceDependencies.length < 1 || sourceDependencies.length > 4) {
    throw new ApiError(500, "invalid_response", "factor version sources are out of bounds.");
  }
  requireUnique(sourceDependencies, "factor version sources");
  const direction = requiredInteger(value.expected_direction, "factor version.expected_direction");
  if (direction !== -1 && direction !== 1) {
    throw new ApiError(500, "invalid_response", "factor version direction is invalid.");
  }
  const horizon = requiredInteger(value.primary_horizon, "factor version.primary_horizon");
  if (!FACTOR_HORIZONS.has(horizon as FactorVersionSummary["primary_horizon"])) {
    throw new ApiError(500, "invalid_response", "factor version horizon is invalid.");
  }
  return {
    id: requiredResearchId(value.id, "factor version.id"),
    name: requiredBoundedString(value.name, "factor version.name", 200),
    family: requiredBoundedString(value.family, "factor version.family", 120),
    source_dependencies: sourceDependencies,
    expected_direction: direction,
    primary_horizon: horizon as FactorVersionSummary["primary_horizon"],
    code_checksum: requiredResearchChecksum(value.code_checksum, "factor version.code_checksum"),
    parent_factor_version_id: value.parent_factor_version_id === null
      ? null
      : requiredResearchId(value.parent_factor_version_id, "factor version.parent_factor_version_id"),
    created_by_run_id: value.created_by_run_id === null
      ? null
      : requiredResearchId(value.created_by_run_id, "factor version.created_by_run_id"),
    created_at: requiredTimestamp(value.created_at, "factor version.created_at"),
    latest_evaluation: value.latest_evaluation === null
      ? null
      : decodeFactorEvaluation(value.latest_evaluation),
  };
}

function decodeFactorExpression(value: unknown, depth = 0): Record<string, unknown> {
  if (depth > 16) {
    throw new ApiError(500, "invalid_response", "factor expression is too deep.");
  }
  requiredObject(value, "factor expression");
  const operator = requiredString(value.operator, "factor expression.operator");
  if (operator === "column") {
    requiredExactObject(value, "factor expression", new Set(["operator", "name"]));
    return { operator, name: requiredBoundedString(value.name, "factor expression.name", 120) };
  }
  if (operator === "return") {
    requiredExactObject(value, "factor expression", new Set(["operator", "input", "period"]));
    const period = requiredInteger(value.period, "factor expression.period");
    if (period < 1 || period > 2520) {
      throw new ApiError(500, "invalid_response", "factor expression period is invalid.");
    }
    return { operator, input: decodeFactorExpression(value.input, depth + 1), period };
  }
  if (operator === "rolling_mean" || operator === "rolling_std") {
    requiredExactObject(value, "factor expression", new Set(["operator", "input", "window"]));
    const window = requiredInteger(value.window, "factor expression.window");
    if (window < 1 || window > 2520) {
      throw new ApiError(500, "invalid_response", "factor expression window is invalid.");
    }
    return { operator, input: decodeFactorExpression(value.input, depth + 1), window };
  }
  if (operator === "ratio" || operator === "difference") {
    requiredExactObject(value, "factor expression", new Set(["operator", "left", "right"]));
    return {
      operator,
      left: decodeFactorExpression(value.left, depth + 1),
      right: decodeFactorExpression(value.right, depth + 1),
    };
  }
  if (operator === "negate" || operator === "zscore") {
    requiredExactObject(value, "factor expression", new Set(["operator", "input"]));
    return { operator, input: decodeFactorExpression(value.input, depth + 1) };
  }
  if (operator === "winsorize") {
    requiredExactObject(
      value,
      "factor expression",
      new Set(["operator", "input", "lower", "upper"]),
    );
    const lower = requiredNumber(value.lower, "factor expression.lower");
    const upper = requiredNumber(value.upper, "factor expression.upper");
    if (lower < 0 || lower >= upper || upper > 1) {
      throw new ApiError(500, "invalid_response", "factor expression bounds are invalid.");
    }
    return { operator, input: decodeFactorExpression(value.input, depth + 1), lower, upper };
  }
  if (operator === "weighted_sum") {
    requiredExactObject(value, "factor expression", new Set(["operator", "terms"]));
    const terms = requiredArray(value.terms, "factor expression.terms");
    if (terms.length < 1 || terms.length > 32) {
      throw new ApiError(500, "invalid_response", "factor expression terms are out of bounds.");
    }
    return {
      operator,
      terms: terms.map((term, index) => {
        const label = `factor expression.terms[${index}]`;
        requiredExactObject(term, label, new Set(["weight", "input"]));
        const weight = requiredNumber(term.weight, `${label}.weight`);
        if (weight < -1000 || weight > 1000) {
          throw new ApiError(500, "invalid_response", `${label}.weight is invalid.`);
        }
        return { weight, input: decodeFactorExpression(term.input, depth + 1) };
      }),
    };
  }
  throw new ApiError(500, "invalid_response", "factor expression operator is invalid.");
}

function decodeFactorVersionDetail(value: unknown): FactorVersionDetail {
  requiredExactObject(
    value,
    "factor detail",
    new Set(["version", "expression", "observation_policy", "evaluations"]),
  );
  requiredExactObject(
    value.observation_policy,
    "factor detail.observation_policy",
    new Set(["as_of", "lag_sessions", "missing"]),
  );
  const asOf = requiredString(value.observation_policy.as_of, "factor observation.as_of");
  const lag = requiredInteger(value.observation_policy.lag_sessions, "factor observation.lag_sessions");
  if (asOf !== "session_close" || lag !== 1 || value.observation_policy.missing !== null) {
    throw new ApiError(500, "invalid_response", "factor observation policy is invalid.");
  }
  const version = decodeFactorVersionSummary(value.version);
  const evaluations = requiredArray(value.evaluations, "factor detail.evaluations").map(
    decodeFactorEvaluation,
  );
  requireUnique(evaluations.map((evaluation) => evaluation.id), "factor evaluations");
  if (evaluations.some((evaluation) => evaluation.factor_version_id !== version.id)) {
    throw new ApiError(500, "invalid_response", "factor evaluations are not version-bound.");
  }
  const latest = evaluations.at(-1) ?? null;
  if (
    (latest === null) !== (version.latest_evaluation === null)
    || (
      latest !== null
      && JSON.stringify(version.latest_evaluation) !== JSON.stringify(latest)
    )
  ) {
    throw new ApiError(500, "invalid_response", "factor latest evaluation is inconsistent.");
  }
  return {
    version,
    expression: decodeFactorExpression(value.expression),
    observation_policy: { as_of: "session_close", lag_sessions: 1, missing: null },
    evaluations,
  };
}

function decodeFactorEvidence(value: unknown): FactorEvidence {
  requiredExactObject(value, "factor evidence", new Set([
    "factor_version_id", "lifecycle_state", "semantic_trial_count", "first_hard_failure",
    "analytics", "equity", "partitions", "benchmarks", "strategy_version_id", "backtest_id",
    "backtest_trial_id",
  ]));
  const lifecycleStates = new Set([
    "pending_backtest", "backtest_running", "qualified_not_active", "strategy_candidate",
    "shadow", "active", "blocked", "failed", "rejected", "inconclusive", "degraded",
    "suspended", "retired",
  ] as const);
  requiredObject(value.analytics, "factor evidence.analytics");
  const benchmarks = requiredArray(value.benchmarks, "factor evidence.benchmarks");
  if (benchmarks.length !== 2 || benchmarks[0] !== "SPY" || benchmarks[1] !== "investable_equal_weight") {
    throw new ApiError(500, "invalid_response", "factor evidence benchmarks are invalid.");
  }
  return {
    factor_version_id: requiredResearchId(value.factor_version_id, "factor evidence.factor_version_id"),
    lifecycle_state: requiredEnum(value.lifecycle_state, "factor evidence.lifecycle_state", lifecycleStates),
    semantic_trial_count: requiredInteger(value.semantic_trial_count, "factor evidence.semantic_trial_count"),
    first_hard_failure: nullableString(value.first_hard_failure, "factor evidence.first_hard_failure"),
    analytics: { ...value.analytics },
    equity: requiredArray(value.equity, "factor evidence.equity").map((point, index) => {
      const label = `factor evidence.equity[${index}]`;
      requiredExactObject(point, label, new Set(["session", "candidate", "SPY", "investable_equal_weight"]));
      return {
        session: requiredString(point.session, `${label}.session`),
        candidate: requiredNumber(point.candidate, `${label}.candidate`),
        SPY: nullableNumber(point.SPY, `${label}.SPY`),
        investable_equal_weight: nullableNumber(point.investable_equal_weight, `${label}.investable_equal_weight`),
      };
    }),
    partitions: requiredArray(value.partitions, "factor evidence.partitions").map((partition, index) => {
      const label = `factor evidence.partitions[${index}]`;
      requiredExactObject(partition, label, new Set(["partition", "start_session", "end_session", "metrics", "checksum"]));
      requiredObject(partition.metrics, `${label}.metrics`);
      return {
        partition: requiredEnum(partition.partition, `${label}.partition`, new Set([
          "full", "walk_forward_1", "walk_forward_2", "walk_forward_3", "walk_forward_4",
          "walk_forward_5", "final_holdout",
        ] as const)),
        start_session: requiredString(partition.start_session, `${label}.start_session`),
        end_session: requiredString(partition.end_session, `${label}.end_session`),
        metrics: { ...partition.metrics },
        checksum: checksum(partition.checksum, `${label}.checksum`),
      };
    }),
    benchmarks: ["SPY", "investable_equal_weight"],
    strategy_version_id: nullableString(value.strategy_version_id, "factor evidence.strategy_version_id"),
    backtest_id: nullableString(value.backtest_id, "factor evidence.backtest_id"),
    backtest_trial_id: nullableString(value.backtest_trial_id, "factor evidence.backtest_trial_id"),
  };
}

function decodeFactorVersionPage(value: unknown): FactorVersionPage {
  requiredExactObject(value, "factor versions", new Set(["items", "next_cursor"]));
  const items = requiredArray(value.items, "factor versions.items").map(decodeFactorVersionSummary);
  requireUnique(items.map((item) => item.id), "factor versions");
  return { items, next_cursor: decodeResearchCursor(value.next_cursor, "factor versions.next_cursor") };
}

function decodeFactorEvaluationPage(value: unknown): FactorEvaluationPage {
  requiredExactObject(value, "factor evaluations", new Set(["items", "next_cursor"]));
  const items = requiredArray(value.items, "factor evaluations.items").map(decodeFactorEvaluation);
  requireUnique(items.map((item) => item.id), "factor evaluations");
  return {
    items,
    next_cursor: decodeResearchCursor(value.next_cursor, "factor evaluations.next_cursor"),
  };
}

const FACTOR_DISCOVERY_CANDIDATE_STATES = new Set<FactorDiscoveryCandidate["state"]>([
  "registered", "development_running", "development_completed", "judge_locked",
  "qualified", "rejected", "blocked", "failed",
]);
const FACTOR_DISCOVERY_BATCH_STATES = new Set<FactorDiscoveryBatch["state"]>([
  "registered", "running", "completed", "partial", "failed",
]);

function decodeFactorDiscoveryCandidate(value: unknown): FactorDiscoveryCandidate {
  requiredExactObject(value, "factor discovery candidate", new Set([
    "id", "sequence", "name", "family", "factor_version_id", "trial_attempt_id",
    "recipe_checksum", "state", "development_evaluation_id", "evaluation_id",
    "safe_failure_code", "checksum",
  ]));
  const sequence = requiredInteger(value.sequence, "factor discovery candidate.sequence");
  if (sequence < 1 || sequence > 10) {
    throw new ApiError(500, "invalid_response", "factor discovery candidate.sequence is invalid.");
  }
  return {
    id: requiredResearchId(value.id, "factor discovery candidate.id"),
    sequence,
    name: requiredBoundedString(value.name, "factor discovery candidate.name", 160),
    family: requiredBoundedString(value.family, "factor discovery candidate.family", 80),
    factor_version_id: requiredResearchId(value.factor_version_id, "factor discovery candidate.factor_version_id"),
    trial_attempt_id: requiredResearchId(value.trial_attempt_id, "factor discovery candidate.trial_attempt_id"),
    recipe_checksum: checksum(value.recipe_checksum, "factor discovery candidate.recipe_checksum"),
    state: requiredEnum(value.state, "factor discovery candidate.state", FACTOR_DISCOVERY_CANDIDATE_STATES),
    development_evaluation_id: nullableString(value.development_evaluation_id, "factor discovery candidate.development_evaluation_id"),
    evaluation_id: nullableString(value.evaluation_id, "factor discovery candidate.evaluation_id"),
    safe_failure_code: nullableString(value.safe_failure_code, "factor discovery candidate.safe_failure_code"),
    checksum: checksum(value.checksum, "factor discovery candidate.checksum"),
  };
}

function decodeFactorDiscoveryBatch(value: unknown): FactorDiscoveryBatch {
  requiredExactObject(value, "factor discovery batch", new Set([
    "id", "template_id", "template_checksum", "context_snapshot_id", "state",
    "counts", "candidates", "blend", "challenger_strategy_version_id",
    "strategy_lifecycle_state", "backtest_id", "strategy_failure_code", "checksum", "created_at",
  ]));
  const rawCounts = value.counts;
  requiredExactObject(rawCounts, "factor discovery batch.counts", new Set([
    "qualified", "rejected", "blocked", "failed",
  ]));
  const candidates = requiredArray(value.candidates, "factor discovery batch.candidates")
    .map(decodeFactorDiscoveryCandidate);
  if (candidates.length !== 10 || candidates.some((item, index) => item.sequence !== index + 1)) {
    throw new ApiError(500, "invalid_response", "factor discovery batch candidates are incomplete.");
  }
  requireUnique(candidates.map((item) => item.id), "factor discovery candidates");
  const count = (key: "qualified" | "rejected" | "blocked" | "failed") => {
    const result = requiredInteger(rawCounts[key], `factor discovery batch.counts.${key}`);
    if (result < 0 || result > 10) {
      throw new ApiError(500, "invalid_response", "factor discovery batch counts are invalid.");
    }
    return result;
  };
  const counts = {
    qualified: count("qualified"), rejected: count("rejected"),
    blocked: count("blocked"), failed: count("failed"),
  };
  const terminalCount = candidates.filter((item) =>
    ["qualified", "rejected", "blocked", "failed"].includes(item.state)).length;
  if (Object.values(counts).reduce((sum, item) => sum + item, 0) !== terminalCount) {
    throw new ApiError(500, "invalid_response", "factor discovery batch counts are inconsistent.");
  }
  const templateId = requiredString(value.template_id, "factor discovery batch.template_id");
  if (templateId !== "northstar-public-evidence-ten-v1") {
    throw new ApiError(500, "invalid_response", "factor discovery batch template is invalid.");
  }
  let blend: FactorDiscoveryBatch["blend"] = null;
  if (value.blend !== null) {
    requiredExactObject(value.blend, "factor discovery batch.blend", new Set([
      "state", "included_factor_ids", "weights", "excluded", "correlation_evidence_checksum",
      "source_evaluation_ids", "source_evaluations", "development_sessions_checksum",
      "safe_failure_code", "checksum",
    ]));
    requiredObject(value.blend.weights, "factor discovery batch.blend.weights");
    requiredObject(value.blend.excluded, "factor discovery batch.blend.excluded");
    requiredObject(value.blend.source_evaluations, "factor discovery batch.blend.source_evaluations");
    const blendStates = new Set([
      "created", "blocked_insufficient_families", "blocked_evidence_incomplete",
      "blocked_strategy_validation_failed",
    ] as const);
    blend = {
      state: requiredEnum(value.blend.state, "factor discovery batch.blend.state", blendStates),
      included_factor_ids: requiredArray(value.blend.included_factor_ids, "factor discovery batch.blend.included_factor_ids").map((item) => requiredResearchId(item, "factor discovery blend factor id")),
      weights: Object.fromEntries(Object.entries(value.blend.weights).map(([key, item]) => [requiredResearchId(key, "factor discovery blend weight id"), requiredNumber(item, "factor discovery blend weight")])),
      excluded: Object.fromEntries(Object.entries(value.blend.excluded).map(([key, item]) => [requiredResearchId(key, "factor discovery blend excluded id"), requiredString(item, "factor discovery blend excluded reason")])),
      correlation_evidence_checksum: value.blend.correlation_evidence_checksum === null ? null : checksum(value.blend.correlation_evidence_checksum, "factor discovery blend correlation checksum"),
      source_evaluation_ids: requiredArray(value.blend.source_evaluation_ids, "factor discovery blend evaluation ids").map((item) => requiredResearchId(item, "factor discovery blend evaluation id")),
      source_evaluations: Object.fromEntries(Object.entries(value.blend.source_evaluations).map(([key, item]) => [requiredResearchId(key, "factor discovery blend source factor id"), requiredResearchId(item, "factor discovery blend source evaluation id")])),
      development_sessions_checksum: value.blend.development_sessions_checksum === null ? null : checksum(value.blend.development_sessions_checksum, "factor discovery blend sessions checksum"),
      safe_failure_code: nullableString(value.blend.safe_failure_code, "factor discovery blend failure code"),
      checksum: checksum(value.blend.checksum, "factor discovery blend checksum"),
    };
  }
  return {
    id: requiredResearchId(value.id, "factor discovery batch.id"),
    template_id: templateId,
    template_checksum: checksum(value.template_checksum, "factor discovery batch.template_checksum"),
    context_snapshot_id: requiredResearchId(value.context_snapshot_id, "factor discovery batch.context_snapshot_id"),
    state: requiredEnum(value.state, "factor discovery batch.state", FACTOR_DISCOVERY_BATCH_STATES),
    counts,
    candidates,
    blend,
    challenger_strategy_version_id: nullableString(value.challenger_strategy_version_id, "factor discovery batch.challenger_strategy_version_id"),
    strategy_lifecycle_state: nullableString(value.strategy_lifecycle_state, "factor discovery batch.strategy_lifecycle_state"),
    backtest_id: nullableString(value.backtest_id, "factor discovery batch.backtest_id"),
    strategy_failure_code: nullableString(value.strategy_failure_code, "factor discovery batch.strategy_failure_code"),
    checksum: checksum(value.checksum, "factor discovery batch.checksum"),
    created_at: requiredString(value.created_at, "factor discovery batch.created_at"),
  };
}

function decodeFactorDiscoveryBatchPage(value: unknown): FactorDiscoveryBatchPage {
  requiredExactObject(value, "factor discovery batches", new Set(["items", "next_cursor"]));
  const items = requiredArray(value.items, "factor discovery batches.items")
    .map(decodeFactorDiscoveryBatch);
  requireUnique(items.map((item) => item.id), "factor discovery batches");
  return {
    items,
    next_cursor: decodeResearchCursor(value.next_cursor, "factor discovery batches.next_cursor"),
  };
}

const RESEARCH_UNSAFE_TEXT =
  /(?:\bbearer\s+|(?:api[_ -]?key|access[_ -]?token|password|passwd|secret)\s*[:=])/i;
const ACTIVATION_WARNINGS = new Set<ActivationWarning>([
  "short_shadow_history",
  "optional_provider_coverage",
  "large_holding_change",
  "small_regime_sample",
]);
const SUBMITTABLE_ACTIVATION_WARNINGS = new Set<ActivationWarning>([
  "optional_provider_coverage",
  "large_holding_change",
  "small_regime_sample",
]);
const STRATEGY_GATE_CODES = [
  "positive_holdout_sharpe",
  "sharpe_improvement",
  "net_return_improvement",
  "drawdown_tolerance",
  "walk_forward_majority",
  "cost_30bps_ir",
  "stress_50bps",
  "delay_resilience",
  "breakeven_cost",
  "adv_capacity",
  "portfolio_validity",
  "deflated_sharpe",
] as const satisfies readonly StrategyGateCode[];
const STRATEGY_GATE_CODE_SET = new Set<StrategyGateCode>(STRATEGY_GATE_CODES);
const STRATEGY_GATE_STATES = new Set<StrategyGate["state"]>(["passed", "failed"]);
const STRATEGY_VERSION_STATUSES = new Set<StrategyVersionStatus>([
  "formal",
  "reference",
  "pending",
  "candidate",
  "validating",
  "rejected",
  "shadow",
  "paper_ready",
  "retired",
  "rollback_pending",
]);
const STRATEGY_REBALANCE_RULES = new Set<StrategyVersionSummary["rebalance_rule"]>([
  "weekly",
  "biweekly",
  "monthly",
]);
const BACKTEST_SCENARIO_CODES = [
  "base_open",
  "cost_30",
  "cost_50",
  "next_vwap",
  "delay_one_session",
] as const satisfies readonly BacktestScenario["code"][];
const BACKTEST_SCENARIO_CODE_SET = new Set<BacktestScenario["code"]>(
  BACKTEST_SCENARIO_CODES,
);
const STRATEGY_EVENT_TYPES = new Set<StrategyEvent["event_type"]>([
  "created",
  "validation_started",
  "validation_failed",
  "shadow_started",
  "paper_ready",
  "activation_requested",
  "activated",
  "superseded",
  "rejected",
  "rollback_requested",
  "reactivated",
]);
const STRATEGY_ACTOR_TYPES = new Set<StrategyEvent["actor_type"]>([
  "system",
  "agent",
  "user",
]);
const STRATEGY_ACTIVATION_STATES = new Set<StrategyActivation["state"]>([
  "pending",
  "activated",
  "failed",
  "cancelled",
  "superseded",
]);
const RESEARCH_RUN_STATES = new Set<Run["state"]>([
  "queued",
  "running",
  "succeeded",
  "failed",
]);
const TICKER = /^[A-Z0-9][A-Z0-9.-]{0,15}$/;

function rejectUnsafeResearchText(text: string, label: string): string {
  if (RESEARCH_UNSAFE_TEXT.test(text)) {
    throw new ApiError(500, "invalid_response", `${label} is unsafe.`);
  }
  return text;
}

function decodeStrategyGate(value: unknown, index: number): StrategyGate {
  const label = `strategy gate[${index}]`;
  requiredExactObject(
    value,
    label,
    new Set(["code", "state", "actual", "threshold", "reason"]),
  );
  return {
    code: requiredEnum(value.code, `${label}.code`, STRATEGY_GATE_CODE_SET),
    state: requiredEnum(value.state, `${label}.state`, STRATEGY_GATE_STATES),
    actual: nullableNumber(value.actual, `${label}.actual`),
    threshold: requiredNumber(value.threshold, `${label}.threshold`),
    reason: rejectUnsafeResearchText(
      requiredBoundedString(value.reason, `${label}.reason`, 500),
      `${label}.reason`,
    ),
  };
}

function decodeStrategyPromotionMetrics(value: unknown): StrategyPromotionMetrics {
  const keys = [
    "holdout_sharpe",
    "holdout_sharpe_gain",
    "holdout_net_return_gain",
    "drawdown_degradation",
    "better_fold_ratio",
    "cost_30bps_ir",
    "stress_holdout_return",
    "delayed_excess_return",
    "breakeven_cost_multiple",
    "maximum_adv_participation",
    "portfolio_valid",
    "deflated_sharpe_probability",
  ];
  requiredExactObject(value, "strategy metrics", new Set(keys));
  const portfolioValid = nullableInteger(value.portfolio_valid, "strategy metrics.portfolio_valid");
  if (portfolioValid !== null && portfolioValid !== 0 && portfolioValid !== 1) {
    throw new ApiError(500, "invalid_response", "strategy metrics.portfolio_valid is invalid.");
  }
  return {
    holdout_sharpe: nullableNumber(value.holdout_sharpe, "strategy metrics.holdout_sharpe"),
    holdout_sharpe_gain: nullableNumber(
      value.holdout_sharpe_gain,
      "strategy metrics.holdout_sharpe_gain",
    ),
    holdout_net_return_gain: nullableNumber(
      value.holdout_net_return_gain,
      "strategy metrics.holdout_net_return_gain",
    ),
    drawdown_degradation: nullableNumber(
      value.drawdown_degradation,
      "strategy metrics.drawdown_degradation",
    ),
    better_fold_ratio: nullableNumber(
      value.better_fold_ratio,
      "strategy metrics.better_fold_ratio",
    ),
    cost_30bps_ir: nullableNumber(value.cost_30bps_ir, "strategy metrics.cost_30bps_ir"),
    stress_holdout_return: nullableNumber(
      value.stress_holdout_return,
      "strategy metrics.stress_holdout_return",
    ),
    delayed_excess_return: nullableNumber(
      value.delayed_excess_return,
      "strategy metrics.delayed_excess_return",
    ),
    breakeven_cost_multiple: nullableNumber(
      value.breakeven_cost_multiple,
      "strategy metrics.breakeven_cost_multiple",
    ),
    maximum_adv_participation: nullableNumber(
      value.maximum_adv_participation,
      "strategy metrics.maximum_adv_participation",
    ),
    portfolio_valid: portfolioValid,
    deflated_sharpe_probability: nullableNumber(
      value.deflated_sharpe_probability,
      "strategy metrics.deflated_sharpe_probability",
    ),
  };
}

function decodeScenarioChecksums(value: unknown, label: string): string[] {
  const checksums = requiredArray(value, label).map((item, index) =>
    requiredResearchChecksum(item, `${label}[${index}]`),
  );
  if (checksums.length !== 5) {
    throw new ApiError(500, "invalid_response", `${label} must contain five folds.`);
  }
  return checksums;
}

function decodeBacktestScenario(value: unknown, index: number): BacktestScenario {
  const label = `backtest scenario[${index}]`;
  requiredExactObject(
    value,
    label,
    new Set([
      "code",
      "status",
      "reason_code",
      "full_checksum",
      "fold_checksums",
      "holdout_checksum",
      "formal_full_checksum",
      "formal_fold_checksums",
      "formal_holdout_checksum",
    ]),
  );
  const status = requiredEnum(
    value.status,
    `${label}.status`,
    new Set<BacktestScenario["status"]>(["completed", "unavailable"]),
  );
  const reasonCode = value.reason_code === null
    ? null
    : requiredBoundedString(value.reason_code, `${label}.reason_code`, 80);
  if ((status === "completed") !== (reasonCode === null)) {
    throw new ApiError(500, "invalid_response", `${label} status and reason do not agree.`);
  }
  return {
    code: requiredEnum(value.code, `${label}.code`, BACKTEST_SCENARIO_CODE_SET),
    status,
    reason_code: reasonCode,
    full_checksum: requiredResearchChecksum(value.full_checksum, `${label}.full_checksum`),
    fold_checksums: decodeScenarioChecksums(value.fold_checksums, `${label}.fold_checksums`),
    holdout_checksum: requiredResearchChecksum(
      value.holdout_checksum,
      `${label}.holdout_checksum`,
    ),
    formal_full_checksum: requiredResearchChecksum(
      value.formal_full_checksum,
      `${label}.formal_full_checksum`,
    ),
    formal_fold_checksums: decodeScenarioChecksums(
      value.formal_fold_checksums,
      `${label}.formal_fold_checksums`,
    ),
    formal_holdout_checksum: requiredResearchChecksum(
      value.formal_holdout_checksum,
      `${label}.formal_holdout_checksum`,
    ),
  };
}

function decodeActivationWarnings(value: unknown, label: string): ActivationWarning[] {
  const warnings = requiredArray(value, label).map((item, index) =>
    requiredEnum(item, `${label}[${index}]`, ACTIVATION_WARNINGS),
  );
  if (warnings.length > 4) {
    throw new ApiError(500, "invalid_response", `${label} contains too many warnings.`);
  }
  requireUnique(warnings, label);
  return warnings;
}

function decodeStrategyVersionSummary(value: unknown): StrategyVersionSummary {
  requiredExactObject(
    value,
    "strategy version",
    new Set([
      "id",
      "parent_version_id",
      "target_size",
      "rebalance_rule",
      "hard_risk_policy_id",
      "created_by_run_id",
      "content_checksum",
      "created_at",
      "status",
      "backtest_id",
      "gates",
      "required_warnings",
      "activation_eligible",
      "failure",
    ]),
  );
  const targetSize = requiredInteger(value.target_size, "strategy version.target_size");
  if (targetSize < 5 || targetSize > 40) {
    throw new ApiError(500, "invalid_response", "strategy version.target_size is invalid.");
  }
  const riskPolicy = requiredString(
    value.hard_risk_policy_id,
    "strategy version.hard_risk_policy_id",
  );
  if (riskPolicy !== "northstar-hard-risk-v1") {
    throw new ApiError(500, "invalid_response", "strategy risk policy is invalid.");
  }
  const gates = requiredArray(value.gates, "strategy version.gates").map(decodeStrategyGate);
  if (
    gates.length !== 0
    && (
      gates.length !== STRATEGY_GATE_CODES.length
      || gates.some((gate, index) => gate.code !== STRATEGY_GATE_CODES[index])
    )
  ) {
    throw new ApiError(500, "invalid_response", "strategy gates are incomplete.");
  }
  const activationEligible = requiredBoolean(
    value.activation_eligible,
    "strategy version.activation_eligible",
  );
  if (
    activationEligible
    && (gates.length === 0 || gates.some((gate) => gate.state !== "passed"))
  ) {
    throw new ApiError(500, "invalid_response", "eligible strategy has failed fixed gates.");
  }
  return {
    id: requiredResearchId(value.id, "strategy version.id"),
    parent_version_id: value.parent_version_id === null
      ? null
      : requiredResearchId(value.parent_version_id, "strategy version.parent_version_id"),
    target_size: targetSize,
    rebalance_rule: requiredEnum(
      value.rebalance_rule,
      "strategy version.rebalance_rule",
      STRATEGY_REBALANCE_RULES,
    ),
    hard_risk_policy_id: "northstar-hard-risk-v1",
    created_by_run_id: value.created_by_run_id === null
      ? null
      : requiredResearchId(value.created_by_run_id, "strategy version.created_by_run_id"),
    content_checksum: requiredResearchChecksum(
      value.content_checksum,
      "strategy version.content_checksum",
    ),
    created_at: requiredTimestamp(value.created_at, "strategy version.created_at"),
    status: requiredEnum(value.status, "strategy version.status", STRATEGY_VERSION_STATUSES),
    backtest_id: value.backtest_id === null
      ? null
      : requiredResearchId(value.backtest_id, "strategy version.backtest_id"),
    gates,
    required_warnings: decodeActivationWarnings(
      value.required_warnings,
      "strategy version.required_warnings",
    ),
    activation_eligible: activationEligible,
    failure: value.failure === null ? null : decodeResearchFailure(value.failure),
  };
}

function decodeStrategyFactor(value: unknown, index: number): StrategyFactor {
  const label = `strategy factor[${index}]`;
  requiredExactObject(
    value,
    label,
    new Set(["factor_version_id", "weight", "direction", "transform", "missing_policy"]),
  );
  requiredExactObject(value.transform, `${label}.transform`, new Set(["operator"]));
  requiredExactObject(value.missing_policy, `${label}.missing_policy`, new Set(["missing"]));
  if (value.transform.operator !== "identity" || value.missing_policy.missing !== null) {
    throw new ApiError(500, "invalid_response", `${label} policy is invalid.`);
  }
  const direction = requiredInteger(value.direction, `${label}.direction`);
  if (direction !== -1 && direction !== 1) {
    throw new ApiError(500, "invalid_response", `${label}.direction is invalid.`);
  }
  const weight = requiredNumber(value.weight, `${label}.weight`);
  if (weight <= 0) {
    throw new ApiError(500, "invalid_response", `${label}.weight is invalid.`);
  }
  return {
    factor_version_id: requiredResearchId(
      value.factor_version_id,
      `${label}.factor_version_id`,
    ),
    weight,
    direction,
    transform: { operator: "identity" },
    missing_policy: { missing: null },
  };
}

function decodeStrategyEvent(value: unknown, index: number): StrategyEvent {
  const label = `strategy event[${index}]`;
  requiredExactObject(
    value,
    label,
    new Set([
      "id",
      "strategy_version_id",
      "event_type",
      "actor_type",
      "actor_id",
      "created_at",
    ]),
  );
  return {
    id: requiredResearchId(value.id, `${label}.id`),
    strategy_version_id: requiredResearchId(
      value.strategy_version_id,
      `${label}.strategy_version_id`,
    ),
    event_type: requiredEnum(value.event_type, `${label}.event_type`, STRATEGY_EVENT_TYPES),
    actor_type: requiredEnum(value.actor_type, `${label}.actor_type`, STRATEGY_ACTOR_TYPES),
    actor_id: value.actor_id === null
      ? null
      : requiredBoundedString(value.actor_id, `${label}.actor_id`, 128),
    created_at: requiredTimestamp(value.created_at, `${label}.created_at`),
  };
}

function decodeStrategyVersionDetail(value: unknown): StrategyVersionDetail {
  requiredExactObject(
    value,
    "strategy detail",
    new Set(["version", "factors", "events", "scenarios", "metrics"]),
  );
  const version = decodeStrategyVersionSummary(value.version);
  const factors = requiredArray(value.factors, "strategy detail.factors").map(decodeStrategyFactor);
  if (factors.length === 0) {
    throw new ApiError(500, "invalid_response", "strategy factors are empty.");
  }
  requireUnique(factors.map((factor) => factor.factor_version_id), "strategy factors");
  const totalWeight = factors.reduce((sum, factor) => sum + factor.weight, 0);
  if (Math.abs(totalWeight - 1) > 1e-12) {
    throw new ApiError(500, "invalid_response", "strategy factor weights do not sum to one.");
  }
  const events = requiredArray(value.events, "strategy detail.events").map(decodeStrategyEvent);
  requireUnique(events.map((event) => event.id), "strategy events");
  if (events.some((event) => event.strategy_version_id !== version.id)) {
    throw new ApiError(500, "invalid_response", "strategy events are not version-bound.");
  }
  const scenarios = requiredArray(value.scenarios, "strategy detail.scenarios").map(
    decodeBacktestScenario,
  );
  if (
    scenarios.length !== 0
    && (
      scenarios.length !== BACKTEST_SCENARIO_CODES.length
      || scenarios.some((scenario, index) => scenario.code !== BACKTEST_SCENARIO_CODES[index])
    )
  ) {
    throw new ApiError(500, "invalid_response", "strategy scenarios are incomplete.");
  }
  const metrics = value.metrics === null ? null : decodeStrategyPromotionMetrics(value.metrics);
  const hasEvidence = version.backtest_id !== null;
  if (
    (scenarios.length > 0) !== hasEvidence
    || (metrics !== null) !== hasEvidence
    || (version.gates.length > 0) !== hasEvidence
  ) {
    throw new ApiError(500, "invalid_response", "strategy evidence is incomplete.");
  }
  return { version, factors, events, scenarios, metrics };
}

function decodeStrategyVersionPage(value: unknown): StrategyVersionPage {
  requiredExactObject(value, "strategy versions", new Set(["items", "next_cursor"]));
  const items = requiredArray(value.items, "strategy versions.items").map(
    decodeStrategyVersionSummary,
  );
  requireUnique(items.map((item) => item.id), "strategy versions");
  return {
    items,
    next_cursor: decodeResearchCursor(value.next_cursor, "strategy versions.next_cursor"),
  };
}

function decodeNullableDirection(value: unknown, label: string): -1 | 1 | null {
  if (value === null) return null;
  const direction = requiredInteger(value, label);
  if (direction !== -1 && direction !== 1) {
    throw new ApiError(500, "invalid_response", `${label} is invalid.`);
  }
  return direction;
}

function decodeDiffNumberPair(value: unknown, label: string): { formal: number; candidate: number } {
  requiredExactObject(value, label, new Set(["formal", "candidate"]));
  return {
    formal: requiredNumber(value.formal, `${label}.formal`),
    candidate: requiredNumber(value.candidate, `${label}.candidate`),
  };
}

function decodeHoldingWeights(value: unknown, label: string): Array<{ ticker: string; weight: number }> {
  const holdings = requiredArray(value, label).map((item, index) => {
    const itemLabel = `${label}[${index}]`;
    requiredExactObject(item, itemLabel, new Set(["ticker", "weight"]));
    const ticker = requiredString(item.ticker, `${itemLabel}.ticker`);
    const weight = requiredNumber(item.weight, `${itemLabel}.weight`);
    if (!TICKER.test(ticker) || weight < 0 || weight > 1) {
      throw new ApiError(500, "invalid_response", `${itemLabel} is invalid.`);
    }
    return { ticker, weight };
  });
  requireUnique(holdings.map((holding) => holding.ticker), label);
  return holdings;
}

function decodeStrategyVersionDiff(value: unknown): StrategyVersionDiff {
  requiredExactObject(
    value,
    "strategy diff",
    new Set([
      "formal_strategy_version_id",
      "candidate_strategy_version_id",
      "factor_changes",
      "target_size",
      "rebalance_rule",
      "holdings",
      "cash",
      "turnover",
      "evidence_checksum",
    ]),
  );
  const factorChanges = requiredArray(value.factor_changes, "strategy diff.factor_changes").map(
    (item, index) => {
      const label = `strategy diff.factor_changes[${index}]`;
      requiredExactObject(
        item,
        label,
        new Set([
          "factor_version_id",
          "formal_weight",
          "candidate_weight",
          "formal_direction",
          "candidate_direction",
        ]),
      );
      return {
        factor_version_id: requiredResearchId(item.factor_version_id, `${label}.factor_version_id`),
        formal_weight: nullableNumber(item.formal_weight, `${label}.formal_weight`),
        candidate_weight: nullableNumber(item.candidate_weight, `${label}.candidate_weight`),
        formal_direction: decodeNullableDirection(item.formal_direction, `${label}.formal_direction`),
        candidate_direction: decodeNullableDirection(
          item.candidate_direction,
          `${label}.candidate_direction`,
        ),
      };
    },
  );
  requireUnique(factorChanges.map((change) => change.factor_version_id), "strategy factor changes");
  requiredExactObject(value.target_size, "strategy diff.target_size", new Set(["formal", "candidate"]));
  const formalTargetSize = requiredInteger(value.target_size.formal, "strategy diff.target_size.formal");
  const candidateTargetSize = requiredInteger(
    value.target_size.candidate,
    "strategy diff.target_size.candidate",
  );
  requiredExactObject(
    value.rebalance_rule,
    "strategy diff.rebalance_rule",
    new Set(["formal", "candidate"]),
  );
  requiredExactObject(value.holdings, "strategy diff.holdings", new Set(["formal", "candidate"]));
  const formalHoldings = decodeHoldingWeights(
    value.holdings.formal,
    "strategy diff.holdings.formal",
  );
  const candidateHoldings = decodeHoldingWeights(
    value.holdings.candidate,
    "strategy diff.holdings.candidate",
  );
  return {
    formal_strategy_version_id: requiredResearchId(
      value.formal_strategy_version_id,
      "strategy diff.formal_strategy_version_id",
    ),
    candidate_strategy_version_id: requiredResearchId(
      value.candidate_strategy_version_id,
      "strategy diff.candidate_strategy_version_id",
    ),
    factor_changes: factorChanges,
    target_size: { formal: formalTargetSize, candidate: candidateTargetSize },
    rebalance_rule: {
      formal: requiredBoundedString(
        value.rebalance_rule.formal,
        "strategy diff.rebalance_rule.formal",
        80,
      ),
      candidate: requiredBoundedString(
        value.rebalance_rule.candidate,
        "strategy diff.rebalance_rule.candidate",
        80,
      ),
    },
    holdings: { formal: formalHoldings, candidate: candidateHoldings },
    cash: decodeDiffNumberPair(value.cash, "strategy diff.cash"),
    turnover: decodeDiffNumberPair(value.turnover, "strategy diff.turnover"),
    evidence_checksum: requiredResearchChecksum(
      value.evidence_checksum,
      "strategy diff.evidence_checksum",
    ),
  };
}

function decodeActiveStrategy(value: unknown): ResearchOverview["active_strategy"] {
  requiredExactObject(
    value,
    "active strategy",
    new Set([
      "mode",
      "strategy_version_id",
      "activation_event_id",
      "activation_id",
      "rollback_eligible",
      "lock_version",
      "updated_at",
    ]),
  );
  if (value.mode !== "live") {
    throw new ApiError(500, "invalid_response", "active strategy mode is invalid.");
  }
  const lockVersion = requiredInteger(value.lock_version, "active strategy.lock_version");
  if (lockVersion < 0) {
    throw new ApiError(500, "invalid_response", "active strategy.lock_version is invalid.");
  }
  return {
    mode: "live",
    strategy_version_id: requiredResearchId(
      value.strategy_version_id,
      "active strategy.strategy_version_id",
    ),
    activation_event_id: requiredResearchId(
      value.activation_event_id,
      "active strategy.activation_event_id",
    ),
    activation_id: requiredResearchId(
      value.activation_id,
      "active strategy.activation_id",
    ),
    rollback_eligible: requiredBoolean(
      value.rollback_eligible,
      "active strategy.rollback_eligible",
    ),
    lock_version: lockVersion,
    updated_at: requiredTimestamp(value.updated_at, "active strategy.updated_at"),
  };
}

function decodeStrategyActivation(value: unknown): StrategyActivation {
  requiredExactObject(
    value,
    "strategy activation",
    new Set([
      "id",
      "mode",
      "strategy_version_id",
      "replaced_strategy_version_id",
      "request_event_id",
      "approved_by",
      "approved_at",
      "evidence_checksum",
      "effective_snapshot_id",
      "effective_signal_batch_id",
      "rollback_of_activation_id",
      "state",
      "warnings",
      "note",
      "idempotency_key",
      "safe_error",
      "created_at",
      "activated_at",
    ]),
  );
  if (value.mode !== "live") {
    throw new ApiError(500, "invalid_response", "strategy activation mode is invalid.");
  }
  const state = requiredEnum(
    value.state,
    "strategy activation.state",
    STRATEGY_ACTIVATION_STATES,
  );
  const activatedAt = value.activated_at === null
    ? null
    : requiredTimestamp(value.activated_at, "strategy activation.activated_at");
  const safeError = value.safe_error === null ? null : decodeResearchFailure(value.safe_error);
  if (
    (state === "pending" && (activatedAt !== null || safeError !== null))
    || (state === "activated" && (activatedAt === null || safeError !== null))
    || (state === "failed" && (activatedAt !== null || safeError === null))
    || (["cancelled", "superseded"].includes(state) && (activatedAt !== null || safeError !== null))
  ) {
    throw new ApiError(500, "invalid_response", "strategy activation outcome is invalid.");
  }
  const approvedBy = rejectUnsafeResearchText(
    requiredBoundedString(value.approved_by, "strategy activation.approved_by", 128),
    "strategy activation.approved_by",
  );
  const note = rejectUnsafeResearchText(
    requiredBoundedString(value.note, "strategy activation.note", 1000),
    "strategy activation.note",
  );
  const idempotencyKey = requiredString(
    value.idempotency_key,
    "strategy activation.idempotency_key",
  );
  if (!RESEARCH_IDEMPOTENCY_KEY.test(idempotencyKey)) {
    throw new ApiError(500, "invalid_response", "strategy activation idempotency key is invalid.");
  }
  const nullableId = (item: unknown, label: string) =>
    item === null ? null : requiredResearchId(item, label);
  return {
    id: requiredResearchId(value.id, "strategy activation.id"),
    mode: "live",
    strategy_version_id: requiredResearchId(
      value.strategy_version_id,
      "strategy activation.strategy_version_id",
    ),
    replaced_strategy_version_id: nullableId(
      value.replaced_strategy_version_id,
      "strategy activation.replaced_strategy_version_id",
    ),
    request_event_id: nullableId(value.request_event_id, "strategy activation.request_event_id"),
    approved_by: approvedBy,
    approved_at: requiredTimestamp(value.approved_at, "strategy activation.approved_at"),
    evidence_checksum: requiredResearchChecksum(
      value.evidence_checksum,
      "strategy activation.evidence_checksum",
    ),
    effective_snapshot_id: nullableId(
      value.effective_snapshot_id,
      "strategy activation.effective_snapshot_id",
    ),
    effective_signal_batch_id: nullableId(
      value.effective_signal_batch_id,
      "strategy activation.effective_signal_batch_id",
    ),
    rollback_of_activation_id: nullableId(
      value.rollback_of_activation_id,
      "strategy activation.rollback_of_activation_id",
    ),
    state,
    warnings: decodeActivationWarnings(value.warnings, "strategy activation.warnings"),
    note,
    idempotency_key: idempotencyKey,
    safe_error: safeError,
    created_at: requiredTimestamp(value.created_at, "strategy activation.created_at"),
    activated_at: activatedAt,
  };
}

function decodeResearchOverview(value: unknown): ResearchOverview {
  requiredExactObject(
    value,
    "research overview",
    new Set(["active_strategy", "pending_activation", "factors", "strategies"]),
  );
  const factors = requiredArray(value.factors, "research overview.factors").map(
    decodeFactorVersionSummary,
  );
  const strategies = requiredArray(value.strategies, "research overview.strategies").map(
    decodeStrategyVersionSummary,
  );
  requireUnique(factors.map((factor) => factor.id), "research overview factors");
  requireUnique(strategies.map((strategy) => strategy.id), "research overview strategies");
  return {
    active_strategy: decodeActiveStrategy(value.active_strategy),
    pending_activation: value.pending_activation === null
      ? null
      : decodeStrategyActivation(value.pending_activation),
    factors,
    strategies,
  };
}

function decodeResearchRun(value: unknown): Run {
  requiredExactObject(
    value,
    "research run",
    new Set([
      "id",
      "kind",
      "state",
      "progress",
      "result_id",
      "error",
      "created_at",
      "updated_at",
    ]),
  );
  const state = requiredEnum(value.state, "research run.state", RESEARCH_RUN_STATES);
  const progress = requiredNumber(value.progress, "research run.progress");
  if (progress < 0 || progress > 1) {
    throw new ApiError(500, "invalid_response", "research run.progress is invalid.");
  }
  let error: ErrorBody | null = null;
  if (value.error !== null) {
    requiredExactObject(
      value.error,
      "research run.error",
      new Set(["code", "message", "details", "retryable"]),
    );
    requiredObject(value.error.details, "research run.error.details");
    error = {
      code: requiredBoundedString(value.error.code, "research run.error.code", 80),
      message: rejectUnsafeResearchText(
        requiredBoundedString(value.error.message, "research run.error.message", 500),
        "research run.error.message",
      ),
      details: {},
      retryable: requiredBoolean(value.error.retryable, "research run.error.retryable"),
    };
  }
  if ((state === "failed") !== (error !== null)) {
    throw new ApiError(500, "invalid_response", "research run state and error do not agree.");
  }
  requiredTimestamp(value.created_at, "research run.created_at");
  requiredTimestamp(value.updated_at, "research run.updated_at");
  return {
    id: requiredResearchId(value.id, "research run.id"),
    kind: requiredBoundedString(value.kind, "research run.kind", 80),
    state,
    progress,
    result_id: value.result_id === null
      ? null
      : requiredResearchId(value.result_id, "research run.result_id"),
    error,
  };
}

function decodeResearchRunAccepted(value: unknown): { run_id: string; state: "queued" } {
  requiredExactObject(value, "research run accepted", new Set(["run_id", "state"]));
  if (value.state !== "queued") {
    throw new ApiError(500, "invalid_response", "research run accepted state is invalid.");
  }
  return {
    run_id: requiredResearchId(value.run_id, "research run accepted.run_id"),
    state: "queued",
  };
}

function invalidRequest(message: string): never {
  throw new ApiError(400, "invalid_request", message);
}

function validateResearchRequestId(value: unknown, label: string): string {
  if (typeof value !== "string" || !RESEARCH_ID.test(value)) {
    return invalidRequest(`${label} is invalid.`);
  }
  return value;
}

function validateResearchListInput(limit: number, cursor?: string): URLSearchParams {
  if (!Number.isInteger(limit) || limit < 1 || limit > 50) {
    return invalidRequest("Research list limit must be between 1 and 50.");
  }
  if (cursor !== undefined && (!cursor.trim() || cursor.length > 512)) {
    return invalidRequest("Research cursor is invalid.");
  }
  const params = new URLSearchParams({ limit: String(limit) });
  if (cursor !== undefined) params.set("cursor", cursor);
  return params;
}

function validateResearchNote(value: unknown, label: string): string {
  if (typeof value !== "string") return invalidRequest(`${label} is invalid.`);
  const normalized = value.trim();
  if (!normalized || [...normalized].length > 1000 || RESEARCH_UNSAFE_TEXT.test(normalized)) {
    return invalidRequest(`${label} is invalid.`);
  }
  return normalized;
}

function validateIdempotencyKey(value: unknown): string {
  if (typeof value !== "string" || !RESEARCH_IDEMPOTENCY_KEY.test(value)) {
    return invalidRequest("Research idempotency key is invalid.");
  }
  return value;
}

function exactRequestObject(
  value: unknown,
  label: string,
  keys: ReadonlySet<string>,
): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    return invalidRequest(`${label} is invalid.`);
  }
  if (Object.keys(value).some((key) => !keys.has(key))) {
    return invalidRequest(`${label} contains an unknown field.`);
  }
  return value as Record<string, unknown>;
}

const CAPITAL_READINESS_STATES = new Set<CapitalReadinessState>([
  "blocked",
  "historically_qualified",
  "shadow_observing",
  "capital_reference_ready",
]);
const CAPITAL_GATE_CODES = new Set<CapitalGateCode>([
  "live_only",
  "historical_promotion",
  "authoritative_data",
  "qlib_baselines",
  "qlib_incremental_rank_ic",
  "qlib_seed_stability",
  "deflated_sharpe",
  "backtest_overfitting",
  "execution_calibration",
  "stress_tests",
  "shadow_observations",
  "shadow_duration",
  "shadow_tracking_error",
  "unresolved_warnings",
]);
const CAPITAL_WARNINGS = new Set<CapitalWarning>([
  "missing_delisted_prices",
  "missing_corporate_actions",
  "missing_authoritative_vwap",
  "insufficient_shadow_history",
  "execution_model_uncalibrated",
  "provider_license_unverified",
]);
const QLIB_STATUSES = new Set<QlibValidationSummary["status"]>([
  "completed",
  "unavailable",
  "failed",
]);
const QLIB_REASON_CODES = new Set<QlibReason>([
  "qlib_not_installed",
  "qlib_worker_failed",
  "qlib_worker_timeout",
  "qlib_result_invalid",
  "authoritative_vwap_unavailable",
  "corporate_action_evidence_unavailable",
  "insufficient_qlib_history",
]);
const CHECKSUM_64 = /^[0-9a-f]{64}$/;

function decodeCapitalGateValue(
  value: unknown,
  label: string,
): CapitalReadinessGate["actual"] {
  if (value === null || typeof value === "boolean") return value;
  if (typeof value === "number") return requiredNumber(value, label);
  if (typeof value === "string") return requiredBoundedString(value, label, 200);
  if (Array.isArray(value)) {
    if (value.length > 20) {
      throw new ApiError(500, "invalid_response", `${label} contains too many values.`);
    }
    return value.map((item, index) =>
      requiredBoundedString(item, `${label}[${index}]`, 100),
    );
  }
  throw new ApiError(500, "invalid_response", `${label} has an invalid value.`);
}

function decodeCapitalGate(value: unknown, index: number): CapitalReadinessGate {
  const label = `capital readiness.gates[${index}]`;
  requiredExactObject(value, label, new Set(["code", "passed", "actual", "required"]));
  return {
    code: requiredEnum(value.code, `${label}.code`, CAPITAL_GATE_CODES),
    passed: requiredBoolean(value.passed, `${label}.passed`),
    actual: decodeCapitalGateValue(value.actual, `${label}.actual`),
    required: decodeCapitalGateValue(value.required, `${label}.required`),
  };
}

function decodeCapitalMetrics(value: unknown): CapitalReadinessMetrics {
  requiredExactObject(
    value,
    "capital readiness.metrics",
    new Set([
      "qlib_status",
      "qlib_reason",
      "qlib_incremental_rank_ic",
      "qlib_seed_runs",
      "dsr_probability",
      "pbo_probability",
      "execution_status",
      "execution_observations",
      "execution_rmse",
      "regime_status",
      "shadow_observations",
      "shadow_sessions",
      "shadow_tracking_error",
      "warnings",
      "required_license_providers",
      "missing_license_providers",
    ]),
  );
  const qlibStatus = requiredEnum(
    value.qlib_status,
    "capital readiness.metrics.qlib_status",
    new Set(["not_run", "completed", "unavailable", "failed"] as const),
  );
  const rawQlibReason = nullableString(
    value.qlib_reason,
    "capital readiness.metrics.qlib_reason",
  );
  const qlibReason = rawQlibReason === null
    ? null
    : requiredEnum(rawQlibReason, "capital readiness.metrics.qlib_reason", QLIB_REASON_CODES);
  if (
    (qlibStatus === "completed" || qlibStatus === "not_run") !== (qlibReason === null)
  ) {
    throw new ApiError(500, "invalid_response", "capital readiness Qlib status is invalid.");
  }
  const warnings = requiredArray(value.warnings, "capital readiness.metrics.warnings").map(
    (item, index) => requiredEnum(
      item,
      `capital readiness.metrics.warnings[${index}]`,
      CAPITAL_WARNINGS,
    ),
  );
  requireUnique(warnings, "capital readiness.metrics.warnings");
  if (warnings.length > CAPITAL_WARNINGS.size) {
    throw new ApiError(500, "invalid_response", "capital readiness warnings are invalid.");
  }
  const requiredLicenseProviders = requiredArray(
    value.required_license_providers,
    "capital readiness.metrics.required_license_providers",
  ).map((item, index) => requiredBoundedString(
    item,
    `capital readiness.metrics.required_license_providers[${index}]`,
    128,
  ));
  const missingLicenseProviders = requiredArray(
    value.missing_license_providers,
    "capital readiness.metrics.missing_license_providers",
  ).map((item, index) => requiredBoundedString(
    item,
    `capital readiness.metrics.missing_license_providers[${index}]`,
    128,
  ));
  requireUnique(requiredLicenseProviders, "capital readiness.metrics.required_license_providers");
  requireUnique(missingLicenseProviders, "capital readiness.metrics.missing_license_providers");
  if (
    requiredLicenseProviders.length > 32
    || missingLicenseProviders.length > 32
    || requiredLicenseProviders.some((value, index) =>
      value !== [...requiredLicenseProviders].sort()[index])
    || missingLicenseProviders.some((value, index) =>
      value !== [...missingLicenseProviders].sort()[index])
    || missingLicenseProviders.some((value) => !requiredLicenseProviders.includes(value))
    || (missingLicenseProviders.length > 0)
      !== warnings.includes("provider_license_unverified")
  ) {
    throw new ApiError(500, "invalid_response", "capital license providers are invalid.");
  }
  const qlibSeedRuns = requiredInteger(
    value.qlib_seed_runs,
    "capital readiness.metrics.qlib_seed_runs",
  );
  const executionObservations = requiredInteger(
    value.execution_observations,
    "capital readiness.metrics.execution_observations",
  );
  const shadowObservations = requiredInteger(
    value.shadow_observations,
    "capital readiness.metrics.shadow_observations",
  );
  const shadowSessions = requiredInteger(
    value.shadow_sessions,
    "capital readiness.metrics.shadow_sessions",
  );
  if (
    qlibSeedRuns < 0 || qlibSeedRuns > 20
    || executionObservations < 0 || executionObservations > 1_000_000
    || shadowObservations < 0 || shadowObservations > 1_000_000
    || shadowSessions < 0 || shadowSessions > 100_000
  ) {
    throw new ApiError(500, "invalid_response", "capital readiness counts are invalid.");
  }
  return {
    qlib_status: qlibStatus,
    qlib_reason: qlibReason,
    qlib_incremental_rank_ic: nullableNumber(
      value.qlib_incremental_rank_ic,
      "capital readiness.metrics.qlib_incremental_rank_ic",
    ),
    qlib_seed_runs: qlibSeedRuns,
    dsr_probability: nullableNumber(value.dsr_probability, "capital readiness.metrics.dsr_probability"),
    pbo_probability: nullableNumber(value.pbo_probability, "capital readiness.metrics.pbo_probability"),
    execution_status: requiredEnum(
      value.execution_status,
      "capital readiness.metrics.execution_status",
      new Set(["completed", "unavailable"] as const),
    ),
    execution_observations: executionObservations,
    execution_rmse: nullableNumber(value.execution_rmse, "capital readiness.metrics.execution_rmse"),
    regime_status: requiredEnum(
      value.regime_status,
      "capital readiness.metrics.regime_status",
      new Set(["completed", "unavailable"] as const),
    ),
    shadow_observations: shadowObservations,
    shadow_sessions: shadowSessions,
    shadow_tracking_error: nullableNumber(
      value.shadow_tracking_error,
      "capital readiness.metrics.shadow_tracking_error",
    ),
    warnings,
    required_license_providers: requiredLicenseProviders,
    missing_license_providers: missingLicenseProviders,
  };
}

function decodeDataLicenseAttestation(value: unknown): DataLicenseAttestation {
  requiredExactObject(value, "data license attestation", new Set([
    "id",
    "provider",
    "usage_scope",
    "terms_url",
    "document_checksum",
    "private_research_permitted",
    "source",
    "checksum",
    "expires_at",
    "created_at",
  ]));
  const checksum = requiredString(value.checksum, "data license attestation.checksum");
  const documentChecksum = requiredString(
    value.document_checksum,
    "data license attestation.document_checksum",
  );
  if (!CHECKSUM_64.test(checksum) || !CHECKSUM_64.test(documentChecksum)) {
    throw new ApiError(500, "invalid_response", "data license checksum is invalid.");
  }
  const permitted = requiredBoolean(
    value.private_research_permitted,
    "data license attestation.private_research_permitted",
  );
  if (!permitted) {
    throw new ApiError(500, "invalid_response", "data license permission is invalid.");
  }
  return {
    id: requiredNonblankString(value.id, "data license attestation.id"),
    provider: requiredBoundedString(value.provider, "data license attestation.provider", 128),
    usage_scope: requiredEnum(
      value.usage_scope,
      "data license attestation.usage_scope",
      new Set(["private_research"] as const),
    ),
    terms_url: requiredBoundedString(value.terms_url, "data license attestation.terms_url", 2048),
    document_checksum: documentChecksum,
    private_research_permitted: true,
    source: requiredEnum(
      value.source,
      "data license attestation.source",
      new Set(["user_attested"] as const),
    ),
    checksum,
    expires_at: requiredTimestamp(value.expires_at, "data license attestation.expires_at"),
    created_at: requiredTimestamp(value.created_at, "data license attestation.created_at"),
  };
}

function decodeCapitalReadiness(value: unknown): CapitalReadiness {
  requiredExactObject(
    value,
    "capital readiness",
    new Set([
      "id",
      "strategy_version_id",
      "context_snapshot_id",
      "qlib_run_id",
      "policy_version",
      "state",
      "ready",
      "metrics",
      "gates",
      "checksum",
      "created_at",
    ]),
  );
  const state = requiredEnum(value.state, "capital readiness.state", CAPITAL_READINESS_STATES);
  const ready = requiredBoolean(value.ready, "capital readiness.ready");
  if (ready !== (state === "capital_reference_ready")) {
    throw new ApiError(500, "invalid_response", "capital readiness state is inconsistent.");
  }
  const gates = requiredArray(value.gates, "capital readiness.gates").map(decodeCapitalGate);
  requireUnique(gates.map((gate) => gate.code), "capital readiness.gates");
  if (gates.length !== CAPITAL_GATE_CODES.size) {
    throw new ApiError(500, "invalid_response", "capital readiness gates are incomplete.");
  }
  const checksum = requiredString(value.checksum, "capital readiness.checksum");
  if (!CHECKSUM_64.test(checksum)) {
    throw new ApiError(500, "invalid_response", "capital readiness checksum is invalid.");
  }
  const policyVersion = requiredString(value.policy_version, "capital readiness.policy_version");
  if (policyVersion !== "capital-reference-v1") {
    throw new ApiError(500, "invalid_response", "capital readiness policy is invalid.");
  }
  return {
    id: requiredNonblankString(value.id, "capital readiness.id"),
    strategy_version_id: requiredNonblankString(
      value.strategy_version_id,
      "capital readiness.strategy_version_id",
    ),
    context_snapshot_id: requiredNonblankString(
      value.context_snapshot_id,
      "capital readiness.context_snapshot_id",
    ),
    qlib_run_id: nullableString(value.qlib_run_id, "capital readiness.qlib_run_id"),
    policy_version: policyVersion,
    state,
    ready,
    metrics: decodeCapitalMetrics(value.metrics),
    gates,
    checksum,
    created_at: requiredTimestamp(value.created_at, "capital readiness.created_at"),
  };
}

function decodeQlibSummary(value: unknown): QlibValidationSummary {
  requiredExactObject(
    value,
    "Qlib validation summary",
    new Set([
      "id",
      "strategy_version_id",
      "context_snapshot_id",
      "feature_family",
      "status",
      "reason_code",
      "qlib_version",
      "seed_count",
      "incremental_rank_ic",
      "median_lightgbm_rank_ic",
      "linear_rank_ic",
      "created_at",
    ]),
  );
  const status = requiredEnum(value.status, "Qlib validation summary.status", QLIB_STATUSES);
  const rawReason = nullableString(value.reason_code, "Qlib validation summary.reason_code");
  const reason = rawReason === null
    ? null
    : requiredEnum(rawReason, "Qlib validation summary.reason_code", QLIB_REASON_CODES);
  if ((status === "completed") !== (reason === null)) {
    throw new ApiError(500, "invalid_response", "Qlib validation status is invalid.");
  }
  const featureFamily = requiredString(value.feature_family, "Qlib validation summary.feature_family");
  if (featureFamily !== "qlib-alpha158-v1") {
    throw new ApiError(500, "invalid_response", "Qlib feature family is invalid.");
  }
  const seedCount = requiredInteger(value.seed_count, "Qlib validation summary.seed_count");
  if (seedCount < 0 || seedCount > 20 || (status === "completed" && seedCount !== 20)) {
    throw new ApiError(500, "invalid_response", "Qlib validation seed count is invalid.");
  }
  return {
    id: requiredNonblankString(value.id, "Qlib validation summary.id"),
    strategy_version_id: requiredNonblankString(
      value.strategy_version_id,
      "Qlib validation summary.strategy_version_id",
    ),
    context_snapshot_id: requiredNonblankString(
      value.context_snapshot_id,
      "Qlib validation summary.context_snapshot_id",
    ),
    feature_family: featureFamily,
    status,
    reason_code: reason,
    qlib_version: nullableString(value.qlib_version, "Qlib validation summary.qlib_version"),
    seed_count: seedCount,
    incremental_rank_ic: nullableNumber(
      value.incremental_rank_ic,
      "Qlib validation summary.incremental_rank_ic",
    ),
    median_lightgbm_rank_ic: nullableNumber(
      value.median_lightgbm_rank_ic,
      "Qlib validation summary.median_lightgbm_rank_ic",
    ),
    linear_rank_ic: nullableNumber(value.linear_rank_ic, "Qlib validation summary.linear_rank_ic"),
    created_at: requiredTimestamp(value.created_at, "Qlib validation summary.created_at"),
  };
}

function decodeQlibStatus(value: unknown): QlibValidationStatus {
  requiredExactObject(
    value,
    "Qlib validation status",
    new Set(["installed", "required_for_capital_reference", "message", "latest"]),
  );
  if (value.required_for_capital_reference !== true) {
    throw new ApiError(500, "invalid_response", "Qlib requirement is invalid.");
  }
  return {
    installed: requiredBoolean(value.installed, "Qlib validation status.installed"),
    required_for_capital_reference: true,
    message: requiredBoundedString(value.message, "Qlib validation status.message", 500),
    latest: value.latest === null ? null : decodeQlibSummary(value.latest),
  };
}

function decodeExecutionObservation(value: unknown): ExecutionObservation {
  requiredExactObject(
    value,
    "execution observation",
    new Set([
      "id",
      "strategy_version_id",
      "signal_id",
      "executed_at",
      "shares",
      "reference_price",
      "fill_price",
      "fees",
      "source",
      "checksum",
      "created_at",
    ]),
  );
  if (value.source !== "user_confirmed") {
    throw new ApiError(500, "invalid_response", "execution observation source is invalid.");
  }
  const checksum = requiredString(value.checksum, "execution observation.checksum");
  const shares = requiredNumber(value.shares, "execution observation.shares");
  const referencePrice = requiredNumber(
    value.reference_price,
    "execution observation.reference_price",
  );
  const fillPrice = requiredNumber(value.fill_price, "execution observation.fill_price");
  const fees = requiredNumber(value.fees, "execution observation.fees");
  if (!CHECKSUM_64.test(checksum) || shares <= 0 || referencePrice <= 0 || fillPrice <= 0 || fees < 0) {
    throw new ApiError(500, "invalid_response", "execution observation is invalid.");
  }
  return {
    id: requiredNonblankString(value.id, "execution observation.id"),
    strategy_version_id: requiredNonblankString(
      value.strategy_version_id,
      "execution observation.strategy_version_id",
    ),
    signal_id: requiredNonblankString(value.signal_id, "execution observation.signal_id"),
    executed_at: requiredTimestamp(value.executed_at, "execution observation.executed_at"),
    shares,
    reference_price: referencePrice,
    fill_price: fillPrice,
    fees,
    source: "user_confirmed",
    checksum,
    created_at: requiredTimestamp(value.created_at, "execution observation.created_at"),
  };
}

function decodeInvestmentAccount(value: unknown, label: string): InvestmentAccount {
  requiredExactObject(value, label, new Set([
    "id", "name", "currency", "portfolio_id", "activated_at", "created_at",
  ]));
  return {
    id: requiredString(value.id, `${label}.id`),
    name: requiredString(value.name, `${label}.name`),
    currency: requiredEnum(value.currency, `${label}.currency`, new Set(["USD"] as const)),
    portfolio_id: nullableString(value.portfolio_id, `${label}.portfolio_id`),
    activated_at: requiredString(value.activated_at, `${label}.activated_at`),
    created_at: requiredString(value.created_at, `${label}.created_at`),
  };
}

const ACCOUNT_TRANSACTION_TYPES = new Set([
  "opening_cash", "opening_position", "buy", "sell", "deposit", "withdrawal",
  "dividend", "fee", "refund", "tax", "split_adjustment", "reversal",
] as const);

function decodeAccountTransaction(value: unknown, label: string): AccountTransaction {
  requiredExactObject(value, label, new Set([
    "id", "account_id", "sequence", "occurred_at", "type", "ticker", "quantity",
    "price", "amount", "currency", "reversal_of", "idempotency_key", "metadata", "created_at",
  ]));
  requiredObject(value.metadata, `${label}.metadata`);
  return {
    id: requiredString(value.id, `${label}.id`),
    account_id: requiredString(value.account_id, `${label}.account_id`),
    sequence: requiredInteger(value.sequence, `${label}.sequence`),
    occurred_at: requiredString(value.occurred_at, `${label}.occurred_at`),
    type: requiredEnum(value.type, `${label}.type`, ACCOUNT_TRANSACTION_TYPES),
    ticker: nullableString(value.ticker, `${label}.ticker`),
    quantity: nullableString(value.quantity, `${label}.quantity`),
    price: nullableString(value.price, `${label}.price`),
    amount: nullableString(value.amount, `${label}.amount`),
    currency: requiredEnum(value.currency, `${label}.currency`, new Set(["USD"] as const)),
    reversal_of: nullableString(value.reversal_of, `${label}.reversal_of`),
    idempotency_key: requiredString(value.idempotency_key, `${label}.idempotency_key`),
    metadata: value.metadata,
    created_at: requiredString(value.created_at, `${label}.created_at`),
  };
}

function decodeAccountLedger(value: unknown): AccountLedger {
  requiredExactObject(value, "account ledger", new Set([
    "account_id", "snapshot_id", "checksum", "cash", "positions", "realized_profit",
    "fees", "taxes", "reversed_transaction_ids", "transaction_count",
  ]));
  return {
    account_id: requiredString(value.account_id, "account ledger.account_id"),
    snapshot_id: requiredString(value.snapshot_id, "account ledger.snapshot_id"),
    checksum: checksum(value.checksum, "account ledger.checksum"),
    cash: requiredString(value.cash, "account ledger.cash"),
    positions: requiredArray(value.positions, "account ledger.positions").map((item, index) => {
      const label = `account ledger.positions[${index}]`;
      requiredExactObject(item, label, new Set(["ticker", "quantity", "average_cost"]));
      return {
        ticker: requiredString(item.ticker, `${label}.ticker`),
        quantity: requiredString(item.quantity, `${label}.quantity`),
        average_cost: requiredString(item.average_cost, `${label}.average_cost`),
      };
    }),
    realized_profit: requiredString(value.realized_profit, "account ledger.realized_profit"),
    fees: requiredString(value.fees, "account ledger.fees"),
    taxes: requiredString(value.taxes, "account ledger.taxes"),
    reversed_transaction_ids: stringArray(value.reversed_transaction_ids, "account ledger.reversed_transaction_ids"),
    transaction_count: requiredInteger(value.transaction_count, "account ledger.transaction_count"),
  };
}

function decodeExecutionProfile(value: unknown): ExecutionProfile {
  requiredExactObject(value, "execution profile", new Set([
    "id", "account_id", "version", "share_mode", "quantity_increment",
    "minimum_order_notional", "cash_buffer_ratio", "rebalance_band_ratio", "fee_fixed",
    "fee_rate", "allow_unsettled_sale_proceeds", "single_trade_risk_ratio",
    "daily_loss_halt_ratio", "checksum", "created_at",
  ]));
  return {
    id: requiredString(value.id, "execution profile.id"),
    account_id: requiredString(value.account_id, "execution profile.account_id"),
    version: requiredInteger(value.version, "execution profile.version"),
    share_mode: requiredEnum(value.share_mode, "execution profile.share_mode", new Set(["whole", "fractional"] as const)),
    quantity_increment: requiredString(value.quantity_increment, "execution profile.quantity_increment"),
    minimum_order_notional: requiredString(value.minimum_order_notional, "execution profile.minimum_order_notional"),
    cash_buffer_ratio: requiredString(value.cash_buffer_ratio, "execution profile.cash_buffer_ratio"),
    rebalance_band_ratio: requiredString(value.rebalance_band_ratio, "execution profile.rebalance_band_ratio"),
    fee_fixed: requiredString(value.fee_fixed, "execution profile.fee_fixed"),
    fee_rate: requiredString(value.fee_rate, "execution profile.fee_rate"),
    allow_unsettled_sale_proceeds: requiredBoolean(value.allow_unsettled_sale_proceeds, "execution profile.allow_unsettled_sale_proceeds"),
    single_trade_risk_ratio: requiredString(value.single_trade_risk_ratio, "execution profile.single_trade_risk_ratio"),
    daily_loss_halt_ratio: requiredString(value.daily_loss_halt_ratio, "execution profile.daily_loss_halt_ratio"),
    checksum: checksum(value.checksum, "execution profile.checksum"),
    created_at: requiredString(value.created_at, "execution profile.created_at"),
  };
}

function decodeAccountPerformance(value: unknown): AccountPerformance {
  requiredExactObject(value, "account performance", new Set([
    "account_id", "state", "cash", "realized_profit", "fees", "taxes",
    "time_weighted_return", "money_weighted_return", "benchmark_return", "snapshot_count", "limitations",
  ]));
  return {
    account_id: requiredString(value.account_id, "account performance.account_id"),
    state: requiredEnum(value.state, "account performance.state", new Set(["available", "insufficient_history"] as const)),
    cash: requiredString(value.cash, "account performance.cash"),
    realized_profit: requiredString(value.realized_profit, "account performance.realized_profit"),
    fees: requiredString(value.fees, "account performance.fees"),
    taxes: requiredString(value.taxes, "account performance.taxes"),
    time_weighted_return: nullableNumber(value.time_weighted_return, "account performance.time_weighted_return"),
    money_weighted_return: nullableNumber(value.money_weighted_return, "account performance.money_weighted_return"),
    benchmark_return: nullableNumber(value.benchmark_return, "account performance.benchmark_return"),
    snapshot_count: requiredInteger(value.snapshot_count, "account performance.snapshot_count"),
    limitations: stringArray(value.limitations, "account performance.limitations"),
  };
}

function decodeAccountExecutionPlan(value: unknown, label: string): AccountExecutionPlanSummary {
  requiredExactObject(value, label, new Set([
    "id", "decision_id", "checksum", "created_at", "recommendations",
  ]));
  return {
    id: requiredString(value.id, `${label}.id`),
    decision_id: requiredString(value.decision_id, `${label}.decision_id`),
    checksum: checksum(value.checksum, `${label}.checksum`),
    created_at: requiredString(value.created_at, `${label}.created_at`),
    recommendations: requiredArray(value.recommendations, `${label}.recommendations`).map((item, index) => {
      const recommendationLabel = `${label}.recommendations[${index}]`;
      requiredExactObject(item, recommendationLabel, new Set([
        "ticker", "side", "quantity", "notional", "risk_exit", "planned_max_loss",
        "risk_budget", "kelly_cap",
      ]));
      return {
        ticker: requiredString(item.ticker, `${recommendationLabel}.ticker`),
        side: item.side === null ? null : requiredEnum(item.side, `${recommendationLabel}.side`, new Set(["buy", "sell", "hold"] as const)),
        quantity: nullableString(item.quantity, `${recommendationLabel}.quantity`),
        notional: nullableString(item.notional, `${recommendationLabel}.notional`),
        risk_exit: item.risk_exit === undefined ? null : nullableString(item.risk_exit, `${recommendationLabel}.risk_exit`),
        planned_max_loss: item.planned_max_loss === undefined ? null : nullableString(item.planned_max_loss, `${recommendationLabel}.planned_max_loss`),
        risk_budget: item.risk_budget === undefined ? null : nullableString(item.risk_budget, `${recommendationLabel}.risk_budget`),
        kelly_cap: item.kelly_cap === undefined ? null : nullableString(item.kelly_cap, `${recommendationLabel}.kelly_cap`),
      };
    }),
  };
}

function decodeAccountReconciliation(value: unknown): AccountReconciliation {
  requiredExactObject(value, "account reconciliation", new Set([
    "account_id", "bound_trade_count", "unbound_trade_count", "items",
  ]));
  return {
    account_id: requiredString(value.account_id, "account reconciliation.account_id"),
    bound_trade_count: requiredInteger(value.bound_trade_count, "account reconciliation.bound_trade_count"),
    unbound_trade_count: requiredInteger(value.unbound_trade_count, "account reconciliation.unbound_trade_count"),
    items: requiredArray(value.items, "account reconciliation.items").map((item, index) => {
      const label = `account reconciliation.items[${index}]`;
      requiredExactObject(item, label, new Set([
        "execution_plan_id", "decision_id", "ticker", "side", "recommended_quantity",
        "recommended_notional", "actual_quantity", "actual_notional", "quantity_variance",
        "notional_variance", "transaction_ids",
      ]));
      return {
        execution_plan_id: requiredString(item.execution_plan_id, `${label}.execution_plan_id`),
        decision_id: requiredString(item.decision_id, `${label}.decision_id`),
        ticker: requiredString(item.ticker, `${label}.ticker`),
        side: requiredEnum(item.side, `${label}.side`, new Set(["buy", "sell"] as const)),
        recommended_quantity: requiredString(item.recommended_quantity, `${label}.recommended_quantity`),
        recommended_notional: requiredString(item.recommended_notional, `${label}.recommended_notional`),
        actual_quantity: requiredString(item.actual_quantity, `${label}.actual_quantity`),
        actual_notional: requiredString(item.actual_notional, `${label}.actual_notional`),
        quantity_variance: requiredString(item.quantity_variance, `${label}.quantity_variance`),
        notional_variance: requiredString(item.notional_variance, `${label}.notional_variance`),
        transaction_ids: stringArray(item.transaction_ids, `${label}.transaction_ids`),
      };
    }),
  };
}

function decodeAccountImportPreview(value: unknown): AccountImportPreview {
  requiredExactObject(value, "account import preview", new Set([
    "valid", "row_count", "rows", "errors", "checksum",
  ]));
  return {
    valid: requiredBoolean(value.valid, "account import preview.valid"),
    row_count: requiredInteger(value.row_count, "account import preview.row_count"),
    rows: requiredArray(value.rows, "account import preview.rows").map((row, index) => {
      requiredObject(row, `account import preview.rows[${index}]`);
      return Object.fromEntries(Object.entries(row).map(([key, item]) => [
        key,
        item === null ? null : requiredString(item, `account import preview.rows[${index}].${key}`),
      ]));
    }),
    errors: requiredArray(value.errors, "account import preview.errors").map((error, index) => {
      const label = `account import preview.errors[${index}]`;
      requiredExactObject(error, label, new Set(["row", "message"]));
      return {
        row: requiredInteger(error.row, `${label}.row`),
        message: requiredString(error.message, `${label}.message`),
      };
    }),
    checksum: checksum(value.checksum, "account import preview.checksum"),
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
      requiredExactObject(payload, `${path} error envelope`, new Set(["error"]));
      requiredExactObject(
        payload.error,
        `${path} error`,
        new Set(["code", "message", "details", "retryable"]),
      );
      requiredObject(payload.error.details, `${path} error.details`);
      throw new ApiError(
        response.status,
        requiredBoundedString(payload.error.code, `${path} error.code`, 80),
        requiredBoundedString(payload.error.message, `${path} error.message`, 500),
        {},
        requiredBoolean(payload.error.retryable, `${path} error.retryable`),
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

  private waitForResearchPoll(signal?: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) {
        reject(new DOMException("The operation was aborted.", "AbortError"));
        return;
      }
      const timer = window.setTimeout(() => {
        signal?.removeEventListener("abort", onAbort);
        resolve();
      }, this.pollIntervalMs);
      const onAbort = () => {
        window.clearTimeout(timer);
        signal?.removeEventListener("abort", onAbort);
        reject(new DOMException("The operation was aborted.", "AbortError"));
      };
      signal?.addEventListener("abort", onAbort, { once: true });
    });
  }

  private async acceptedResearch(
    path: string,
    body: Record<string, unknown>,
    signal?: AbortSignal,
  ): Promise<Run> {
    if (signal?.aborted) {
      throw new DOMException("The operation was aborted.", "AbortError");
    }
    const accepted = decodeResearchRunAccepted(
      await this.request<unknown>(path, {
        method: "POST",
        body: JSON.stringify(body),
        signal,
      }),
    );
    for (;;) {
      await this.waitForResearchPoll(signal);
      const run = decodeResearchRun(
        await this.request<unknown>(`/api/v1/runs/${encodeURIComponent(accepted.run_id)}`, {
          signal,
        }),
      );
      if (run.state === "succeeded") return run;
      if (run.state === "failed") {
        const error = run.error;
        throw new ApiError(
          409,
          error?.code ?? "run_failed",
          error?.message ?? "The background operation failed.",
          {},
          error?.retryable ?? false,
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
  async capitalReadiness(
    strategyVersionId?: string,
    signal?: AbortSignal,
  ): Promise<CapitalReadiness | null> {
    const query = strategyVersionId === undefined
      ? ""
      : `?strategy_version_id=${encodeURIComponent(
        validateResearchRequestId(strategyVersionId, "Strategy version identity"),
      )}`;
    const value = await this.request<unknown>(
      `/api/v1/research/capital-readiness${query}`,
      { signal },
    );
    requiredExactObject(value, "capital readiness response", new Set(["assessment"]));
    return value.assessment === null ? null : decodeCapitalReadiness(value.assessment);
  }
  async qlibValidationStatus(
    strategyVersionId?: string,
    signal?: AbortSignal,
  ): Promise<QlibValidationStatus> {
    const query = strategyVersionId === undefined
      ? ""
      : `?strategy_version_id=${encodeURIComponent(
        validateResearchRequestId(strategyVersionId, "Strategy version identity"),
      )}`;
    return decodeQlibStatus(await this.request<unknown>(
      `/api/v1/research/capital-readiness/qlib${query}`,
      { signal },
    ));
  }
  async runQlibValidation(
    input: CapitalAuthorityInput,
    signal?: AbortSignal,
  ): Promise<Run> {
    const row = exactRequestObject(
      input,
      "Qlib validation request",
      new Set(["strategy_version_id", "context_snapshot_id"]),
    );
    return this.acceptedResearch(
      "/api/v1/research/capital-readiness/qlib",
      {
        strategy_version_id: validateResearchRequestId(
          row.strategy_version_id,
          "Strategy version identity",
        ),
        context_snapshot_id: validateResearchRequestId(
          row.context_snapshot_id,
          "Research context identity",
        ),
      },
      signal,
    );
  }
  async assessCapitalReadiness(
    input: CapitalAuthorityInput,
    signal?: AbortSignal,
  ): Promise<Run> {
    const row = exactRequestObject(
      input,
      "Capital assessment request",
      new Set(["strategy_version_id", "context_snapshot_id"]),
    );
    return this.acceptedResearch(
      "/api/v1/research/capital-readiness/assess",
      {
        strategy_version_id: validateResearchRequestId(
          row.strategy_version_id,
          "Strategy version identity",
        ),
        context_snapshot_id: validateResearchRequestId(
          row.context_snapshot_id,
          "Research context identity",
        ),
      },
      signal,
    );
  }
  async recordExecutionObservation(
    input: ExecutionObservationInput,
    signal?: AbortSignal,
  ): Promise<ExecutionObservation> {
    const row = exactRequestObject(
      input,
      "Execution observation request",
      new Set([
        "strategy_version_id",
        "signal_id",
        "executed_at",
        "shares",
        "fill_price",
        "fees",
      ]),
    );
    const executedAt = typeof row.executed_at === "string" && !Number.isNaN(Date.parse(row.executed_at))
      ? row.executed_at
      : invalidRequest("Execution timestamp is invalid.");
    const shares = typeof row.shares === "number" && Number.isFinite(row.shares)
      ? row.shares
      : invalidRequest("Execution shares are invalid.");
    const fillPrice = typeof row.fill_price === "number" && Number.isFinite(row.fill_price)
      ? row.fill_price
      : invalidRequest("Execution fill price is invalid.");
    const fees = typeof row.fees === "number" && Number.isFinite(row.fees)
      ? row.fees
      : invalidRequest("Execution fees are invalid.");
    if (shares <= 0 || fillPrice <= 0 || fees < 0) {
      return invalidRequest("Execution observation values are invalid.");
    }
    return decodeExecutionObservation(await this.request<unknown>(
      "/api/v1/research/capital-readiness/execution-observations",
      {
        method: "POST",
        body: JSON.stringify({
          strategy_version_id: validateResearchRequestId(
            row.strategy_version_id,
            "Strategy version identity",
          ),
          signal_id: validateResearchRequestId(row.signal_id, "Signal identity"),
          executed_at: executedAt,
          shares,
          fill_price: fillPrice,
          fees,
        }),
        signal,
      },
    ));
  }
  async recordDataLicenseAttestation(
    input: DataLicenseAttestationInput,
    signal?: AbortSignal,
  ): Promise<DataLicenseAttestation> {
    const row = exactRequestObject(
      input,
      "Data license attestation request",
      new Set([
        "provider",
        "terms_url",
        "document_checksum",
        "expires_at",
        "private_research_permitted",
      ]),
    );
    const provider = requiredBoundedString(row.provider, "Data provider", 128);
    const termsUrl = requiredBoundedString(row.terms_url, "License terms URL", 2048);
    const documentChecksum = requiredString(row.document_checksum, "License document checksum");
    const expiresAt = requiredString(row.expires_at, "License expiry");
    if (
      !/^https:\/\/[^?#]+$/.test(termsUrl)
      || !CHECKSUM_64.test(documentChecksum)
      || Number.isNaN(Date.parse(expiresAt))
      || row.private_research_permitted !== true
    ) {
      return invalidRequest("Data license attestation is invalid.");
    }
    return decodeDataLicenseAttestation(await this.request<unknown>(
      "/api/v1/research/capital-readiness/data-license-attestations",
      {
        method: "POST",
        body: JSON.stringify({
          provider,
          terms_url: termsUrl,
          document_checksum: documentChecksum,
          expires_at: expiresAt,
          private_research_permitted: true,
        }),
        signal,
      },
    ));
  }
  async providerStatus(signal?: AbortSignal): Promise<ProviderStatusResponse> {
    const payload = await this.request<Record<string, unknown>>("/api/v1/providers/status", { signal });
    return {
      usage_tier: requiredString(payload.usage_tier, "provider status.usage_tier"),
      providers: requiredArray(payload.providers, "provider status.providers").map(decodeProvider),
      generated_at: requiredString(payload.generated_at, "provider status.generated_at"),
    };
  }
  async providerConfigurations(signal?: AbortSignal): Promise<ProviderConfiguration[]> {
    const payload = await this.request<unknown>("/api/v1/provider-configurations", { signal });
    requiredExactObject(payload, "provider configurations", new Set(["items"]));
    const items = requiredArray(payload.items, "provider configurations.items").map(
      decodeProviderConfiguration,
    );
    if (items.length !== PROVIDER_IDS.size || new Set(items.map((item) => item.provider_id)).size !== PROVIDER_IDS.size) {
      throw new ApiError(500, "invalid_response", "Provider registry is incomplete.");
    }
    return items;
  }
  async desktopOnboarding(signal?: AbortSignal): Promise<DesktopOnboardingState> {
    return decodeDesktopOnboarding(await this.request<unknown>(
      "/api/v1/desktop/onboarding",
      { signal },
    ));
  }
  async visitDesktopOnboarding(
    requestedStep: DesktopOnboardingStep,
    signal?: AbortSignal,
  ): Promise<DesktopOnboardingState> {
    requiredEnum(requestedStep, "desktop onboarding step", ONBOARDING_STEPS);
    return decodeDesktopOnboarding(await this.request<unknown>(
      "/api/v1/desktop/onboarding",
      { method: "PUT", body: JSON.stringify({ requested_step: requestedStep }), signal },
    ));
  }
  async desktopTasks(signal?: AbortSignal): Promise<DesktopTaskSummary> {
    return decodeDesktopTasks(await this.request<unknown>("/api/v1/desktop/tasks", { signal }));
  }
  async refreshDesktopTasks(signal?: AbortSignal): Promise<DesktopTaskSummary> {
    return decodeDesktopTasks(await this.request<unknown>(
      "/api/v1/desktop/tasks/refresh",
      { method: "POST", body: "{}", signal },
    ));
  }
  async pauseDesktopTasks(paused: boolean, signal?: AbortSignal): Promise<DesktopTaskSummary> {
    requiredBoolean(paused, "desktop tasks pause");
    return decodeDesktopTasks(await this.request<unknown>(
      "/api/v1/desktop/tasks/pause",
      { method: "PUT", body: JSON.stringify({ paused }), signal },
    ));
  }
  async desktopBackups(signal?: AbortSignal): Promise<DesktopBackup[]> {
    const payload = await this.request<unknown>("/api/v1/desktop/backups", { signal });
    requiredExactObject(payload, "desktop backups", new Set(["items"]));
    return requiredArray(payload.items, "desktop backups.items").map((item) => {
      requiredExactObject(item, "desktop backup", new Set([
        "backup_id", "kind", "created_at", "schema_revision", "verified",
      ]));
      return {
        backup_id: requiredString(item.backup_id, "desktop backup.backup_id"),
        kind: requiredEnum(item.kind, "desktop backup.kind", new Set(["daily", "weekly", "monthly"])),
        created_at: requiredTimestamp(item.created_at, "desktop backup.created_at"),
        schema_revision: requiredString(item.schema_revision, "desktop backup.schema_revision"),
        verified: requiredBoolean(item.verified, "desktop backup.verified"),
      };
    });
  }
  async createDesktopBackup(signal?: AbortSignal): Promise<DesktopBackup> {
    const payload = await this.request<unknown>("/api/v1/desktop/backups", {
      method: "POST", body: "{}", signal,
    });
    requiredExactObject(payload, "desktop backup", new Set([
      "backup_id", "kind", "created_at", "schema_revision", "verified",
    ]));
    return {
      backup_id: requiredString(payload.backup_id, "desktop backup.backup_id"),
      kind: requiredEnum(payload.kind, "desktop backup.kind", new Set(["daily", "weekly", "monthly"])),
      created_at: requiredTimestamp(payload.created_at, "desktop backup.created_at"),
      schema_revision: requiredString(payload.schema_revision, "desktop backup.schema_revision"),
      verified: requiredBoolean(payload.verified, "desktop backup.verified"),
    };
  }
  async exportDesktopDiagnostics(signal?: AbortSignal): Promise<DesktopDiagnostic> {
    const payload = await this.request<unknown>("/api/v1/desktop/diagnostics", {
      method: "POST", body: "{}", signal,
    });
    requiredExactObject(payload, "desktop diagnostic", new Set(["diagnostic_id", "path"]));
    return {
      diagnostic_id: requiredString(payload.diagnostic_id, "desktop diagnostic.id"),
      path: requiredString(payload.path, "desktop diagnostic.path"),
    };
  }
  async updateProviderConfiguration(
    providerId: ProviderId,
    input: ProviderConfigurationUpdate,
    signal?: AbortSignal,
  ): Promise<ProviderConfiguration> {
    requiredEnum(providerId, "provider id", PROVIDER_IDS);
    return decodeProviderConfiguration(await this.request<unknown>(
      `/api/v1/provider-configurations/${encodeURIComponent(providerId)}`,
      { method: "PUT", body: JSON.stringify(input), signal },
    ));
  }
  async testProviderConfiguration(
    providerId: ProviderId,
    signal?: AbortSignal,
  ): Promise<ProviderConnectionResult> {
    requiredEnum(providerId, "provider id", PROVIDER_IDS);
    return decodeProviderConnection(await this.request<unknown>(
      `/api/v1/provider-configurations/${encodeURIComponent(providerId)}/test`,
      { method: "POST", body: "{}", signal },
    ));
  }
  async saveFfiecPwsToken(token: string): Promise<{ present: boolean; suffix: string | null; core_restarted: boolean }> {
    const payload = await this.request<unknown>("/api/v1/ffiec-pws/token", {
      method: "PUT", body: JSON.stringify({ token }),
    });
    requiredExactObject(payload, "FFIEC token receipt", new Set(["present", "suffix", "core_restarted"]));
    const present = requiredBoolean(payload.present, "FFIEC token receipt.present");
    const restarted = requiredBoolean(payload.core_restarted, "FFIEC token receipt.core_restarted");
    const suffix = payload.suffix === null ? null : requiredString(payload.suffix, "FFIEC token receipt.suffix");
    if (!present || suffix === null || suffix.length !== 4) throw new Error("FFIEC token receipt invalid");
    return { present, suffix, core_restarted: restarted };
  }
  async deleteFfiecPwsToken(): Promise<{ present: boolean; suffix: string | null; core_restarted: boolean }> {
    const payload = await this.request<unknown>("/api/v1/ffiec-pws/token", { method: "DELETE" });
    requiredExactObject(payload, "FFIEC token receipt", new Set(["present", "suffix", "core_restarted"]));
    const present = requiredBoolean(payload.present, "FFIEC token receipt.present");
    const restarted = requiredBoolean(payload.core_restarted, "FFIEC token receipt.core_restarted");
    if (present || payload.suffix !== null) throw new Error("FFIEC token receipt invalid");
    return { present, suffix: null, core_restarted: restarted };
  }
  async operationsStatus(signal?: AbortSignal): Promise<OperationsStatus> {
    return decodeOperationsStatus(
      await this.request<unknown>("/api/v1/operations/status", { signal }),
    );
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
  async dataAuthorityStatus(signal?: AbortSignal): Promise<DataAuthorityStatus> {
    return decodeDataAuthorityStatus(
      await this.request<unknown>("/api/v1/providers/data-authority/status", { signal }),
    );
  }
  async dataAuthorityRequirements(signal?: AbortSignal): Promise<{ items: DataAuthorityRequirement[] }> {
    return decodeDataAuthorityRequirements(
      await this.request<unknown>("/api/v1/providers/data-authority/requirements", { signal }),
    );
  }
  async refreshDataAuthorityRequirements(requirementIds: string[]): Promise<{ items: DataAuthorityRequirement[] }> {
    return decodeDataAuthorityRequirements(
      await this.post<unknown>("/api/v1/providers/data-authority/requirements/refresh", {
        requirement_ids: requirementIds,
      }),
    );
  }
  async confirmDataAuthority(input: {
    requirement_id: string;
    document_checksum: string;
    expires_at: string;
    confirmed: true;
  }): Promise<DataUsageGrant> {
    return decodeDataUsageGrant(
      await this.post<unknown>("/api/v1/providers/data-authority/confirmations", input),
    );
  }
  refreshData(mode: DataMode = this.dataMode) { return this.accepted("/api/v1/data/refresh", { mode }); }
  marketOverview(signal?: AbortSignal) { return this.request<MarketOverview>(this.modePath("/api/v1/market/overview"), { signal }); }
  async todayDecision(signal?: AbortSignal): Promise<TodayDecision> {
    return decodeTodayDecision(await this.request<unknown>(this.modePath("/api/v1/today/decision"), { signal }));
  }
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
  async companyDecision(decisionId: string, ticker: string, signal?: AbortSignal, executionPlanId?: string | null): Promise<CompanyDecision> {
    const params = executionPlanId ? `?execution_plan=${encodeURIComponent(executionPlanId)}` : "";
    return decodeCompanyDecision(await this.request<unknown>(
      `/api/v1/today/decisions/${encodeURIComponent(decisionId)}/companies/${encodeURIComponent(ticker)}${params}`,
      { signal },
    ));
  }
  async currentCompanyDecision(ticker: string, signal?: AbortSignal): Promise<CompanyDecision> {
    return decodeCompanyDecision(await this.request<unknown>(
      `/api/v1/stocks/${encodeURIComponent(ticker)}/decision?mode=live`,
      { signal },
    ));
  }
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
  async accounts(signal?: AbortSignal): Promise<{ items: InvestmentAccount[] }> {
    const value = await this.request<unknown>("/api/v1/accounts", { signal });
    requiredExactObject(value, "accounts", new Set(["items"]));
    return {
      items: requiredArray(value.items, "accounts.items").map((item, index) =>
        decodeInvestmentAccount(item, `accounts.items[${index}]`)),
    };
  }
  async createAccount(input: { name: string; portfolio_id: string | null; activate_legacy: boolean }): Promise<InvestmentAccount> {
    return decodeInvestmentAccount(await this.post<unknown>("/api/v1/accounts", input), "account");
  }
  async accountTransactions(accountId: string, signal?: AbortSignal): Promise<{ items: AccountTransaction[] }> {
    const value = await this.request<unknown>(`/api/v1/accounts/${encodeURIComponent(accountId)}/transactions`, { signal });
    requiredExactObject(value, "account transactions", new Set(["items"]));
    return {
      items: requiredArray(value.items, "account transactions.items").map((item, index) =>
        decodeAccountTransaction(item, `account transactions.items[${index}]`)),
    };
  }
  async appendAccountTransaction(accountId: string, input: {
    type: AccountTransactionType;
    occurred_at: string;
    idempotency_key: string;
    ticker?: string | null;
    quantity?: string | null;
    price?: string | null;
    amount?: string | null;
    execution_plan_id?: string | null;
  }): Promise<AccountTransaction> {
    return decodeAccountTransaction(
      await this.post<unknown>(`/api/v1/accounts/${encodeURIComponent(accountId)}/transactions`, input),
      "account transaction",
    );
  }
  async reverseAccountTransaction(accountId: string, transactionId: string): Promise<AccountTransaction> {
    return decodeAccountTransaction(
      await this.post<unknown>(
        `/api/v1/accounts/${encodeURIComponent(accountId)}/transactions/${encodeURIComponent(transactionId)}/reverse`,
        { idempotency_key: `reverse:${transactionId}:${Date.now()}` },
      ),
      "account reversal",
    );
  }
  async accountLedger(accountId: string, signal?: AbortSignal): Promise<AccountLedger> {
    return decodeAccountLedger(await this.request<unknown>(`/api/v1/accounts/${encodeURIComponent(accountId)}/ledger`, { signal }));
  }
  async accountPerformance(accountId: string, signal?: AbortSignal): Promise<AccountPerformance> {
    return decodeAccountPerformance(await this.request<unknown>(`/api/v1/accounts/${encodeURIComponent(accountId)}/performance`, { signal }));
  }
  async accountExecutionPlans(accountId: string, signal?: AbortSignal): Promise<{ items: AccountExecutionPlanSummary[] }> {
    const value = await this.request<unknown>(`/api/v1/accounts/${encodeURIComponent(accountId)}/execution-plans`, { signal });
    requiredExactObject(value, "account execution plans", new Set(["items"]));
    return {
      items: requiredArray(value.items, "account execution plans.items").map((item, index) =>
        decodeAccountExecutionPlan(item, `account execution plans.items[${index}]`)),
    };
  }
  async accountReconciliation(accountId: string, signal?: AbortSignal): Promise<AccountReconciliation> {
    return decodeAccountReconciliation(await this.request<unknown>(`/api/v1/accounts/${encodeURIComponent(accountId)}/reconciliation`, { signal }));
  }
  async accountImportPreview(accountId: string, source: "csv" | "paste", content: string): Promise<AccountImportPreview> {
    return decodeAccountImportPreview(await this.post<unknown>(
      `/api/v1/accounts/${encodeURIComponent(accountId)}/imports/preview`,
      { source, content },
    ));
  }
  async confirmAccountImport(accountId: string, source: "csv" | "paste", content: string, previewChecksum: string): Promise<void> {
    await this.post<unknown>(
      `/api/v1/accounts/${encodeURIComponent(accountId)}/imports/confirm`,
      { source, content, preview_checksum: previewChecksum },
    );
  }
  async executionProfile(accountId: string, signal?: AbortSignal): Promise<ExecutionProfile> {
    return decodeExecutionProfile(await this.request<unknown>(`/api/v1/accounts/${encodeURIComponent(accountId)}/execution-profile`, { signal }));
  }
  async executionProfiles(accountId: string, signal?: AbortSignal): Promise<{ items: ExecutionProfile[] }> {
    const value = await this.request<unknown>(`/api/v1/accounts/${encodeURIComponent(accountId)}/execution-profiles`, { signal });
    requiredExactObject(value, "execution profiles", new Set(["items"]));
    return {
      items: requiredArray(value.items, "execution profiles.items").map((item) => decodeExecutionProfile(item)),
    };
  }
  async saveExecutionProfile(accountId: string, input: {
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
  }): Promise<ExecutionProfile> {
    return decodeExecutionProfile(await this.request<unknown>(
      `/api/v1/accounts/${encodeURIComponent(accountId)}/execution-profile`,
      { method: "PUT", body: JSON.stringify(input) },
    ));
  }
  run(id: string) { return this.request<Run>(`/api/v1/runs/${id}`); }
  createBacktest(mode: DataMode = this.dataMode) { return this.accepted("/api/v1/backtests", { mode }); }
  backtests(signal?: AbortSignal) { return this.request<{ items: BacktestSummary[] }>(this.modePath("/api/v1/backtests"), { signal }); }
  backtestEquity(id: string, signal?: AbortSignal) { return this.request<{ points: EquityPoint[] }>(`/api/v1/backtests/${id}/equity`, { signal }); }
  async strategyEvidence(signal?: AbortSignal): Promise<StrategyEvidence> {
    return decodeStrategyEvidence(
      await this.request<unknown>(this.modePath("/api/v1/research/strategy-evidence"), { signal }),
    );
  }
  async researchOverview(signal?: AbortSignal): Promise<ResearchOverview> {
    return decodeResearchOverview(
      await this.request<unknown>("/api/v1/research/overview", { signal }),
    );
  }
  async factorDiscoveryBatches(
    limit = 20,
    cursor?: string,
    signal?: AbortSignal,
  ): Promise<FactorDiscoveryBatchPage> {
    const params = validateResearchListInput(limit, cursor);
    return decodeFactorDiscoveryBatchPage(await this.request<unknown>(
      `/api/v1/research/factor-discovery-batches?${params.toString()}`,
      { signal },
    ));
  }
  async factorDiscoveryBatch(id: string, signal?: AbortSignal): Promise<FactorDiscoveryBatch> {
    const batchId = validateResearchRequestId(id, "Factor discovery batch identity");
    return decodeFactorDiscoveryBatch(await this.request<unknown>(
      `/api/v1/research/factor-discovery-batches/${encodeURIComponent(batchId)}`,
      { signal },
    ));
  }
  async createFactorDiscoveryBatch(
    templateId: "northstar-public-evidence-ten-v1",
    idempotencyKey: string,
  ): Promise<FactorDiscoveryBatch> {
    if (
      templateId !== "northstar-public-evidence-ten-v1"
      || !RESEARCH_IDEMPOTENCY_KEY.test(idempotencyKey)
    ) {
      return invalidRequest("Factor discovery request is invalid.");
    }
    return decodeFactorDiscoveryBatch(await this.request<unknown>(
      "/api/v1/research/factor-discovery-batches",
      {
        method: "POST",
        body: JSON.stringify({ template_id: templateId, idempotency_key: idempotencyKey }),
      },
    ));
  }
  async resumeFactorDiscoveryBatch(id: string): Promise<FactorDiscoveryBatch> {
    const batchId = validateResearchRequestId(id, "Factor discovery batch identity");
    return decodeFactorDiscoveryBatch(await this.request<unknown>(
      `/api/v1/research/factor-discovery-batches/${encodeURIComponent(batchId)}/resume`,
      { method: "POST" },
    ));
  }
  async factorVersions(
    limit = 20,
    cursor?: string,
    signal?: AbortSignal,
  ): Promise<FactorVersionPage> {
    const params = validateResearchListInput(limit, cursor);
    return decodeFactorVersionPage(
      await this.request<unknown>(`/api/v1/research/factors?${params.toString()}`, { signal }),
    );
  }
  async factorVersion(id: string, signal?: AbortSignal): Promise<FactorVersionDetail> {
    const factorId = validateResearchRequestId(id, "Factor version identity");
    return decodeFactorVersionDetail(
      await this.request<unknown>(`/api/v1/research/factors/${encodeURIComponent(factorId)}`, {
        signal,
      }),
    );
  }
  async factorEvidence(id: string, signal?: AbortSignal): Promise<FactorEvidence> {
    const factorId = validateResearchRequestId(id, "Factor version identity");
    return decodeFactorEvidence(
      await this.request<unknown>(`/api/v1/research/factors/${encodeURIComponent(factorId)}/evidence?mode=live`, { signal }),
    );
  }
  async factorEvaluations(
    id: string,
    limit = 20,
    cursor?: string,
    signal?: AbortSignal,
  ): Promise<FactorEvaluationPage> {
    const factorId = validateResearchRequestId(id, "Factor version identity");
    const params = validateResearchListInput(limit, cursor);
    return decodeFactorEvaluationPage(
      await this.request<unknown>(
        `/api/v1/research/factors/${encodeURIComponent(factorId)}/evaluations?${params.toString()}`,
        { signal },
      ),
    );
  }
  async strategyVersions(
    limit = 20,
    cursor?: string,
    signal?: AbortSignal,
  ): Promise<StrategyVersionPage> {
    const params = validateResearchListInput(limit, cursor);
    return decodeStrategyVersionPage(
      await this.request<unknown>(
        `/api/v1/research/strategy-versions?${params.toString()}`,
        { signal },
      ),
    );
  }
  async strategyVersion(id: string, signal?: AbortSignal): Promise<StrategyVersionDetail> {
    const strategyId = validateResearchRequestId(id, "Strategy version identity");
    return decodeStrategyVersionDetail(
      await this.request<unknown>(
        `/api/v1/research/strategy-versions/${encodeURIComponent(strategyId)}`,
        { signal },
      ),
    );
  }
  async strategyVersionDiff(id: string, signal?: AbortSignal): Promise<StrategyVersionDiff> {
    const strategyId = validateResearchRequestId(id, "Strategy version identity");
    return decodeStrategyVersionDiff(
      await this.request<unknown>(
        `/api/v1/research/strategy-versions/${encodeURIComponent(strategyId)}/diff`,
        { signal },
      ),
    );
  }
  async requestStrategyActivation(
    id: string,
    input: StrategyActivationInput,
    signal?: AbortSignal,
  ): Promise<Run> {
    const strategyId = validateResearchRequestId(id, "Strategy version identity");
    const row = exactRequestObject(
      input,
      "Strategy activation request",
      new Set(["warnings", "note", "idempotency_key"]),
    );
    if (!Array.isArray(row.warnings) || row.warnings.length > 4) {
      return invalidRequest("Strategy activation warnings are invalid.");
    }
    const warnings = row.warnings.map((item) => {
      if (
        typeof item !== "string"
        || !SUBMITTABLE_ACTIVATION_WARNINGS.has(item as ActivationWarning)
      ) {
        return invalidRequest("Strategy activation warnings are invalid.");
      }
      return item as ActivationWarning;
    });
    if (new Set(warnings).size !== warnings.length) {
      return invalidRequest("Strategy activation warnings must be unique.");
    }
    return this.acceptedResearch(
      `/api/v1/research/strategy-versions/${encodeURIComponent(strategyId)}/activation-requests`,
      {
        warnings,
        note: validateResearchNote(row.note, "Strategy activation note"),
        idempotency_key: validateIdempotencyKey(row.idempotency_key),
      },
      signal,
    );
  }
  async requestStrategyRollback(
    activationId: string,
    input: StrategyRollbackInput,
    signal?: AbortSignal,
  ): Promise<Run> {
    const id = validateResearchRequestId(activationId, "Strategy activation identity");
    const row = exactRequestObject(
      input,
      "Strategy rollback request",
      new Set(["note", "idempotency_key"]),
    );
    return this.acceptedResearch(
      `/api/v1/research/strategy-activations/${encodeURIComponent(id)}/rollback-requests`,
      {
        note: validateResearchNote(row.note, "Strategy rollback note"),
        idempotency_key: validateIdempotencyKey(row.idempotency_key),
      },
      signal,
    );
  }
  async createVersionedBacktest(
    input: VersionedBacktestInput,
    signal?: AbortSignal,
  ): Promise<Run> {
    const row = exactRequestObject(
      input,
      "Versioned backtest request",
      new Set(["strategy_version_id", "context_snapshot_id", "protocol"]),
    );
    if (row.protocol !== "exploration" && row.protocol !== "promotion") {
      return invalidRequest("Versioned backtest protocol is invalid.");
    }
    return this.acceptedResearch(
      "/api/v1/backtests/versioned",
      {
        strategy_version_id: validateResearchRequestId(
          row.strategy_version_id,
          "Strategy version identity",
        ),
        context_snapshot_id: validateResearchRequestId(
          row.context_snapshot_id,
          "Research context identity",
        ),
        protocol: row.protocol,
      },
      signal,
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
