import type {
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
