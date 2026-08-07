import type {
  AiResearchAnalyst,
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
  MarketOverview,
  PortfolioAnalysis,
  PortfolioInput,
  PriceBar,
  ProviderHealth,
  ProviderStatusResponse,
  QuotesResponse,
  RealtimeQuote,
  MarketAlert,
  ResearchNote,
  Run,
  Screening,
  ScreeningRow,
  SignalBatch,
  StockDetail,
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

function requiredBoolean(value: unknown, label: string): boolean {
  if (typeof value !== "boolean") {
    throw new ApiError(500, "invalid_response", `${label} is not a boolean.`);
  }
  return value;
}

function nullableNumber(value: unknown, label: string): number | null {
  return value === null ? null : requiredNumber(value, label);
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
  private dataMode: DataMode = "demo";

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

  health(signal?: AbortSignal) { return this.request<HealthResponse>("/api/v1/health", { signal }); }
  async aiResearchStatus(signal?: AbortSignal): Promise<AiResearchStatus> {
    return decodeAiResearchStatus(await this.request<unknown>("/api/v1/ai-research/status", { signal }));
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
  dataStatus(signal?: AbortSignal) { return this.request<DataStatus>(this.modePath("/api/v1/data/status"), { signal }); }
  refreshData(mode: DataMode = this.dataMode) { return this.accepted("/api/v1/data/refresh", { mode }); }
  marketOverview(signal?: AbortSignal) { return this.request<MarketOverview>(this.modePath("/api/v1/market/overview"), { signal }); }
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
  defaultPortfolio(signal?: AbortSignal) { return this.request<{ portfolio: PortfolioInput | null }>("/api/v1/portfolio/default", { signal }); }
  importPortfolio(input: PortfolioInput) {
    return this.post<{ id: string; name: string; mode: DataMode; invalid_tickers: string[] }>("/api/v1/portfolio/import", input);
  }
  portfolioAnalysis(id: string, signal?: AbortSignal) { return this.request<PortfolioAnalysis>(`/api/v1/portfolio/${id}/analysis`, { signal }); }
  run(id: string) { return this.request<Run>(`/api/v1/runs/${id}`); }
  createBacktest(mode: DataMode = "demo") { return this.accepted("/api/v1/backtests", { mode }); }
  backtests(signal?: AbortSignal) { return this.request<{ items: BacktestSummary[] }>("/api/v1/backtests", { signal }); }
  backtestEquity(id: string, signal?: AbortSignal) { return this.request<{ points: EquityPoint[] }>(`/api/v1/backtests/${id}/equity`, { signal }); }
  factorStudies(signal?: AbortSignal) { return this.request<{ items: FactorStudy[] }>("/api/v1/research/factors", { signal }); }
  createFactorStudy(factor = "momentum") { return this.accepted("/api/v1/research/factors", { factor }); }
  experiments(signal?: AbortSignal) { return this.request<{ items: Experiment[] }>("/api/v1/research/experiments", { signal }); }
  createExperiment(name: string) { return this.accepted("/api/v1/research/experiments", { name }); }
  experimentNotes(id: string, signal?: AbortSignal) { return this.request<{ items: ResearchNote[] }>(`/api/v1/research/experiments/${id}/notes`, { signal }); }
  addExperimentNote(id: string, content: string) { return this.post<ResearchNote>(`/api/v1/research/experiments/${id}/notes`, { content }); }
  signals(signal?: AbortSignal) { return this.request<{ batches: SignalBatch[] }>("/api/v1/research/signals", { signal }); }
  createSignals(mode: DataMode = "demo") { return this.accepted("/api/v1/research/signals", { mode }); }
}

export const apiClient = new ApiClient();
