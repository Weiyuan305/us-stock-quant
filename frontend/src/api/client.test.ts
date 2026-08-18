import { describe, expect, it, vi } from "vitest";
import { ApiClient, ApiError } from "./client";

const eventJson = {
  id: "event-2",
  cluster_id: "cluster-1",
  version: 2,
  title: "Apple raises quarterly guidance",
  summary: "Revenue guidance increased.",
  event_type: "guidance",
  importance: "high",
  importance_score: 72,
  importance_reasons: [{ rule: "official", points: 30, reason: "Official source" }],
  official: true,
  conflicting_sources: false,
  low_confidence: false,
  published_at: "2026-08-10T12:00:00Z",
  event_at: null,
  first_seen_at: "2026-08-10T12:00:01Z",
  last_seen_at: "2026-08-10T12:01:00Z",
  symbols: [
    {
      ticker: "AAPL",
      confidence: 0.99,
      match_basis: "issuer_cik",
      is_holding: true,
      is_top30: true,
      raw_symbol_payload: "must-not-survive",
    },
  ],
  source_count: 2,
  ai: {
    state: "succeeded",
    summary_zh: "公司上调季度指引。",
    impact_direction: "positive",
    horizon: "weeks",
    created_at: "2026-08-10T12:02:00Z",
    prompt: "must-not-survive",
  },
  raw_payload: { api_key: "must-not-survive" },
};

const snapshotJson = {
  mode: "live",
  universe_id: "universe-1",
  universe_source: "latest_screening",
  screening_id: "screening-1",
  market_snapshot_id: "snapshot-1",
  created_at: "2026-08-10T11:50:00Z",
  universe_count: 30,
  holding_count: 4,
  secret: "must-not-survive",
};

const pageJson = {
  items: [eventJson],
  next_cursor: "opaque-cursor",
  snapshot: snapshotJson,
  internal_cursor: "must-not-survive",
};

const analysisPayloadJson = {
  summary_zh: "公司上调指引，短期情绪偏正面。",
  confirmed_facts: ["公司已发布公告"],
  impact_direction: "positive",
  horizon: "weeks",
  catalysts: ["收入指引上调"],
  risks: ["需求不及预期"],
  uncertainties: ["利润率影响待确认"],
  needs_human_review: ["核对原始公告"],
  chain_of_thought: "must-not-survive",
};

const detailJson = {
  ...eventJson,
  sources: [
    {
      id: "source-1",
      provider: "sec",
      source_name: "SEC filing",
      url: "https://www.sec.gov/example",
      title: "Apple filing",
      excerpt: null,
      published_at: "2026-08-10T12:00:00Z",
      event_at: null,
      is_official: true,
      raw_body: "must-not-survive",
    },
  ],
  versions: [
    {
      id: "event-1",
      version: 1,
      title: "Apple publishes guidance",
      event_type: "guidance",
      importance: "normal",
      importance_score: 48,
      published_at: "2026-08-10T11:58:00Z",
      created_at: "2026-08-10T11:59:00Z",
      content_hash: "must-not-survive",
    },
  ],
  ai_analysis: {
    id: "analysis-1",
    event_id: "event-2",
    event_version: 2,
    prompt_version: "news-v1",
    model: "offline-model",
    state: "succeeded",
    analysis: analysisPayloadJson,
    safe_error: null,
    created_at: "2026-08-10T12:02:00Z",
    provider_response: "must-not-survive",
  },
};

const statusJson = {
  mode: "live",
  market_phase: "pre_market",
  generated_at: "2026-08-10T12:05:00Z",
  last_successful_snapshot: snapshotJson,
  next_fixed_slot: { name: "08:45", scheduled_for: "2026-08-10T12:45:00Z" },
  stale_age_seconds: 180,
  coverage: { universe_count: 30, symbols_checked: 24, symbols_pending: 6 },
  sources: [
    {
      provider: "sec",
      configured: true,
      state: "healthy",
      last_success_at: "2026-08-10T12:00:00Z",
      retry_after: null,
      message: "Last collection succeeded.",
      api_key: "must-not-survive",
    },
  ],
  upcoming_earnings: {
    state: "available",
    count: 1,
    items: [
      {
        id: "earnings-1",
        title: "Apple earnings",
        event_type: "earnings",
        event_at: "2026-08-20T20:00:00Z",
        symbols: ["AAPL"],
      },
    ],
  },
  event_count: 18,
};

const runJson = {
  id: "news-run-1",
  phase: "fixed",
  mode: "live",
  slot: "08:45",
  scheduled_for: "2026-08-10T12:45:00Z",
  started_at: "2026-08-10T12:45:01Z",
  completed_at: "2026-08-10T12:46:00Z",
  status: "partial",
  universe_id: "universe-1",
  requested_providers: ["sec", "finnhub"],
  source_count: 15,
  event_count: 8,
  symbol_count: 25,
  unmatched_count: 2,
  report_id: null,
  error_summary: {
    failures: [{ provider: "finnhub", provider_state: "rate_limited" }],
    stack: "must-not-survive",
  },
  raw_error: "must-not-survive",
};

function jsonResponse(payload: unknown, status = 200) {
  return new Response(JSON.stringify(payload), { status });
}

describe("ApiClient", () => {
  it("creates and reads a strict LIVE quantitative research run", async () => {
    const run = {
      id: "quant-run-1",
      mode: "live",
      question: "Improve holdout quality without increasing drawdown.",
      max_rounds: 8,
      include_trading_reports: true,
      state: "awaiting_approval",
      current_node: "approval",
      completed_rounds: 0,
      campaign_id: null,
      stop_reason: null,
      context: {
        id: "context-1",
        checksum: "checksum-1",
        mode: "live",
        snapshot_id: "live-snapshot-1",
        strategy_id: "price-baseline-v2",
        latest_session: "2026-08-13",
        raw_payload: "must-not-survive",
      },
      error: null,
      report: null,
      formal_factor_version_ids: [],
      formal_evaluation_ids: [],
      formal_strategy_version_id: null,
      created_at: "2026-08-14T01:00:00Z",
      updated_at: "2026-08-14T01:01:00Z",
      secret: "must-not-survive",
    };
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ run_id: "quant-run-1", state: "running" }, 202))
      .mockResolvedValueOnce(jsonResponse(run))
      .mockResolvedValueOnce(jsonResponse({ items: [run], next_cursor: "next cursor" }))
      .mockResolvedValueOnce(jsonResponse({
        items: [{
          id: "timeline-1",
          sequence: 1,
          node: "freeze_context",
          state: "running",
          title: "LIVE research context frozen",
          detail: "The run is bound to one immutable market snapshot.",
          evidence: { context_id: "context-1", api_key: "must-not-survive" },
          occurred_at: "2026-08-14T01:00:30Z",
          raw_payload: "must-not-survive",
        }],
      }));
    const client = new ApiClient("", fetcher);

    expect(await client.createQuantResearchRun({
      question: run.question,
      max_rounds: 8,
      include_trading_reports: true,
    })).toEqual({ run_id: "quant-run-1", state: "running" });
    const decodedRun = await client.quantResearchRun("quant-run-1");
    expect(decodedRun).toMatchObject({
      id: "quant-run-1",
      mode: "live",
      state: "awaiting_approval",
      context: { id: "context-1", snapshot_id: "live-snapshot-1" },
    });
    expect(JSON.stringify(decodedRun)).not.toMatch(/raw_payload|api_key|secret/i);
    expect((await client.quantResearchRuns(20, "next cursor")).next_cursor).toBe("next cursor");
    const timeline = await client.quantResearchTimeline("quant-run-1");
    expect(timeline.items[0]).toMatchObject({
      node: "freeze_context",
      evidence: {},
    });

    expect(fetcher.mock.calls.map((call) => String(call[0]))).toEqual([
      "/api/v1/quant-research/runs",
      "/api/v1/quant-research/runs/quant-run-1",
      "/api/v1/quant-research/runs?limit=20&cursor=next+cursor",
      "/api/v1/quant-research/runs/quant-run-1/timeline",
    ]);
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual({
      question: run.question,
      max_rounds: 8,
      include_trading_reports: true,
    });
  });

  it("sends explicit approval, resume, cancel, and reads the bounded report", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({ run_id: "quant-run-1", state: "running" }, 202))
      .mockResolvedValueOnce(jsonResponse({ run_id: "quant-run-1", state: "queued" }, 202))
      .mockResolvedValueOnce(jsonResponse({ run_id: "quant-run-1", state: "cancelled" }, 202))
      .mockResolvedValueOnce(jsonResponse({
        conclusion: "The candidate improved the fixed Judge score.",
        factor_version_ids: ["factor-1"],
        evaluation_ids: ["evaluation-1"],
        strategy_version_id: "strategy-1",
        raw_payload: "must-not-survive",
      }));
    const client = new ApiClient("", fetcher);

    await expect(client.approveQuantResearchRun("quant/run", true, "Proceed")).resolves.toEqual({
      run_id: "quant-run-1",
      state: "running",
    });
    await expect(client.resumeQuantResearchRun("quant/run")).resolves.toEqual({
      run_id: "quant-run-1",
      state: "queued",
    });
    await expect(client.cancelQuantResearchRun("quant/run")).resolves.toEqual({
      run_id: "quant-run-1",
      state: "cancelled",
    });
    await expect(client.quantResearchReport("quant/run")).resolves.toEqual({
      conclusion: "The candidate improved the fixed Judge score.",
      factor_version_ids: ["factor-1"],
      evaluation_ids: ["evaluation-1"],
      strategy_version_id: "strategy-1",
    });
    expect(fetcher.mock.calls.map((call) => String(call[0]))).toEqual([
      "/api/v1/quant-research/runs/quant%2Frun/approve",
      "/api/v1/quant-research/runs/quant%2Frun/resume",
      "/api/v1/quant-research/runs/quant%2Frun/cancel",
      "/api/v1/quant-research/runs/quant%2Frun/report",
    ]);
  });

  it("strictly decodes strategy evidence without retaining extra fields", async () => {
    const payload = {
      strategy: "price-baseline-v2",
      mode: "live",
      status: "research_only",
      backtest_id: "backtest-1",
      snapshot_id: "live-snapshot-1",
      checks: [{ code: "universe_coverage", state: "limited", message: "覆盖不足。" }],
      limitations: ["覆盖不足。"],
      created_at: "2026-08-13T08:00:00Z",
    };
    const client = new ApiClient("", vi.fn().mockResolvedValue(jsonResponse(payload)));

    await expect(client.strategyEvidence()).resolves.toEqual(payload);
  });

  it.each([
    ["unknown status", { status: "verified" }],
    ["unknown check state", { checks: [{ code: "coverage", state: "warning", message: "x" }] }],
    ["top-level secret", { api_key: "must-not-survive" }],
    [
      "nested raw payload",
      { checks: [{ code: "coverage", state: "limited", message: "x", raw_payload: "secret" }] },
    ],
  ])("rejects strategy evidence with %s", async (_name, mutation) => {
    const payload = {
      strategy: "price-baseline-v2",
      mode: "live",
      status: "research_only",
      backtest_id: "backtest-1",
      snapshot_id: "live-snapshot-1",
      checks: [{ code: "universe_coverage", state: "limited", message: "覆盖不足。" }],
      limitations: ["覆盖不足。"],
      created_at: "2026-08-13T08:00:00Z",
      ...mutation,
    };
    const client = new ApiClient("", vi.fn().mockResolvedValue(jsonResponse(payload)));

    await expect(client.strategyEvidence()).rejects.toMatchObject({
      status: 500,
      code: "invalid_response",
    });
  });

  it("strictly decodes audited signal prices and benchmark outcomes", async () => {
    const payload = {
      batches: [{
        id: "batch-1",
        key: "key-1",
        strategy: "price-baseline-v2",
        session: "2026-07-31",
        snapshot_id: "snapshot-july",
        mode: "live",
        parameters_checksum: "checksum",
        created_at: "2026-08-01T00:00:00Z",
        signals: [{
          id: "signal-1",
          ticker: "AAPL",
          rank: 1,
          score: 0.9,
          action: "add",
          reasons: ["价格策略 V2 月末研究候选"],
          reference_price: 200,
          outcomes: [{
            horizon: 20,
            outcome_session: "2026-08-28",
            return_value: 0.08,
            reference_price: 200,
            benchmark_return: 0.04,
            snapshot_id: "snapshot-august",
          }],
        }],
      }],
    };
    const client = new ApiClient("", vi.fn().mockResolvedValue(jsonResponse(payload)));

    await expect(client.signals()).resolves.toEqual(payload);
  });

  it("rejects signal responses with unaudited extra fields", async () => {
    const client = new ApiClient("", vi.fn().mockResolvedValue(jsonResponse({
      batches: [{
        id: "batch-1",
        key: "key-1",
        strategy: "price-baseline-v2",
        session: "2026-07-31",
        snapshot_id: "snapshot-july",
        mode: "live",
        parameters_checksum: "checksum",
        created_at: "2026-08-01T00:00:00Z",
        signals: [],
        raw_payload: "must-not-survive",
      }],
    })));

    await expect(client.signals()).rejects.toMatchObject({
      status: 500,
      code: "invalid_response",
    });
  });

  it("decodes provider status and quotes without retaining secret-like fields", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            usage_tier: "personal_research",
            generated_at: "2026-08-07T14:30:00Z",
            providers: [
              {
                provider: "alpaca",
                role: "realtime_quotes",
                configured: true,
                state: "healthy",
                api_key: "must-not-survive",
                usage: { streaming_symbols: 1, streaming_limit: 30 },
              },
            ],
          }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            generated_at: "2026-08-07T14:30:00Z",
            quotes: [
              {
                ticker: "AAPL",
                price: 220.5,
                bid: 220.49,
                ask: 220.51,
                last_size: 10,
                market_timestamp: "2026-08-07T14:30:00Z",
                received_at: "2026-08-07T14:30:00Z",
                provider: "alpaca",
                feed: "iex",
                latency_state: "realtime",
                market_session: "regular",
              },
            ],
          }),
          { status: 200 },
        ),
      );
    const client = new ApiClient("", fetcher);

    const status = await client.providerStatus();
    const quotes = await client.quotes(["AAPL"]);

    expect(status.providers[0]).toMatchObject({ provider: "alpaca", configured: true });
    expect(status.providers[0]).not.toHaveProperty("api_key");
    expect(quotes.quotes[0]).toMatchObject({ ticker: "AAPL", provider: "alpaca" });
  });

  it("returns typed JSON and forwards abort signals", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "ok", service: "us-stock-quant", api_version: "v1" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const client = new ApiClient("", fetcher);
    const controller = new AbortController();

    await expect(client.health(controller.signal)).resolves.toEqual({
      status: "ok",
      service: "us-stock-quant",
      api_version: "v1",
    });
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/health",
      expect.objectContaining({ signal: controller.signal }),
    );
  });

  it("throws the server error envelope for non-success responses", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          error: { code: "stale_data", message: "Refresh required", details: { sessions: 3 }, retryable: false },
        }),
        { status: 409, headers: { "Content-Type": "application/json" } },
      ),
    );

    const error = await new ApiClient("", fetcher).dataStatus().catch((reason) => reason);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 409, code: "stale_data", message: "Refresh required" });
  });

  it("polls accepted runs until success and surfaces a failed run", async () => {
    vi.useFakeTimers();
    const successFetcher = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ run_id: "run-1", state: "queued" }), { status: 202 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: "run-1", state: "running", progress: 0.5 }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ id: "run-1", state: "succeeded", progress: 1, result_id: "screen-1" }), { status: 200 }));
    const client = new ApiClient("", successFetcher, 10);

    const pending = client.createScreening("demo");
    await vi.runAllTimersAsync();
    await expect(pending).resolves.toMatchObject({ state: "succeeded", result_id: "screen-1" });

    vi.useRealTimers();
  });

  it("uses dedicated AI research status run and result endpoints", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({
        source_installed: true,
        environment_ready: true,
        upstream_version: "0.3.1",
        upstream_commit: "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
        message: "ready",
        provider: "openai_compatible",
        quick_model: "quick/model",
        deep_model: "deep/model",
        error_code: null,
        api_key: "must-not-survive",
      }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        items: [{
          id: "run-ai-1",
          kind: "ai_single_stock",
          state: "succeeded",
          progress: 1,
          result_id: "ai-11111111111111111111111111111111",
          error: null,
          created_at: "2026-08-11T01:00:00Z",
          updated_at: "2026-08-11T01:15:00Z",
          request: {
            ticker: "NVDA",
            analysis_date: "2026-08-06",
            depth: 2,
            analysts: ["market", "news"],
            api_key: "must-not-survive",
          },
          summary: {
            ticker: "NVDA",
            analysis_date: "2026-08-06",
            depth: 2,
            analysts: ["market", "news"],
            signal: "Overweight",
            complete_report: "must-not-survive",
          },
          raw_payload: { secret: "must-not-survive" },
        }],
        next_cursor: "opaque-page-2",
        api_key: "must-not-survive",
      }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ run_id: "run-ai-1", state: "queued" }), { status: 202 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        result_id: "ai-11111111111111111111111111111111",
        ticker: "NVDA",
        analysis_date: "2026-08-06",
        depth: 2,
        analysts: ["market", "news"],
        signal: "Overweight",
        final_decision: "**Rating**: Overweight",
        sections: { market_report: "Market evidence" },
        complete_report: "# Trading Analysis Report: NVDA",
        secret_key: "must-not-survive",
      }), { status: 200 }));
    const client = new ApiClient("", fetcher);

    const status = await client.aiResearchStatus();
    const runs = await client.aiResearchRuns();
    const accepted = await client.startAiResearch({
      ticker: "NVDA",
      analysis_date: "2026-08-06",
      depth: 2,
      analysts: ["market", "news"],
    });
    const result = await client.aiResearchResult("ai-11111111111111111111111111111111");

    expect(status).not.toHaveProperty("api_key");
    expect(status).toEqual({
      source_installed: true,
      environment_ready: true,
      upstream_version: "0.3.1",
      upstream_commit: "a33fd4c0f134485a43553a2c23a63cb14adbd88f",
      message: "ready",
      provider: "openai_compatible",
      quick_model: "quick/model",
      deep_model: "deep/model",
      error_code: null,
    });
    expect(runs).toEqual({
      items: [{
        id: "run-ai-1",
        kind: "ai_single_stock",
        state: "succeeded",
        progress: 1,
        result_id: "ai-11111111111111111111111111111111",
        error: null,
        created_at: "2026-08-11T01:00:00Z",
        updated_at: "2026-08-11T01:15:00Z",
        request: {
          ticker: "NVDA",
          analysis_date: "2026-08-06",
          depth: 2,
          analysts: ["market", "news"],
        },
        summary: {
          ticker: "NVDA",
          analysis_date: "2026-08-06",
          depth: 2,
          analysts: ["market", "news"],
          signal: "Overweight",
        },
      }],
      next_cursor: "opaque-page-2",
    });
    expect(JSON.stringify(runs)).not.toMatch(/raw_payload|secret|api_key|complete_report/i);
    expect(accepted).toEqual({ run_id: "run-ai-1", state: "queued" });
    expect(result).not.toHaveProperty("secret_key");
    expect(fetcher.mock.calls.map(([path]) => path)).toEqual([
      "/api/v1/ai-research/status",
      "/api/v1/ai-research/runs?limit=20",
      "/api/v1/ai-research/runs",
      "/api/v1/ai-research/results/ai-11111111111111111111111111111111",
    ]);
  });

  it("requests an opaque AI history cursor without interpreting it", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(jsonResponse({ items: [], next_cursor: null }));
    const client = new ApiClient("", fetcher);
    const requestHistory = client.aiResearchRuns as unknown as (
      limit: number,
      cursor?: string,
    ) => Promise<unknown>;

    await requestHistory.call(client, 20, "opaque page/2");

    expect(fetcher.mock.calls[0]?.[0]).toBe(
      "/api/v1/ai-research/runs?limit=20&cursor=opaque+page%2F2",
    );
  });

  it.each([
    ["unknown analyst", { analysts: ["market", "unknown"] }, "unknown analyst"],
    ["duplicate analyst", { analysts: ["market", "market"] }, "duplicate analyst"],
    ["boolean depth", { depth: true }, "depth"],
  ])("rejects AI history with %s", async (_label, summaryPatch, expectedMessage) => {
    const fetcher = vi.fn().mockResolvedValueOnce(jsonResponse({
      items: [{
        id: "run-ai-invalid",
        kind: "ai_single_stock",
        state: "succeeded",
        progress: 1,
        result_id: "ai-11111111111111111111111111111111",
        error: null,
        created_at: "2026-08-11T01:00:00Z",
        updated_at: "2026-08-11T01:15:00Z",
        request: null,
        summary: {
          ticker: "NVDA",
          analysis_date: "2026-08-06",
          depth: 2,
          analysts: ["market", "news"],
          signal: "Overweight",
          ...summaryPatch,
        },
      }],
      next_cursor: null,
    }));
    const client = new ApiClient("", fetcher);

    await expect(client.aiResearchRuns()).rejects.toThrow(expectedMessage);
  });

  it("rejects a non-string next AI history cursor", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(jsonResponse({ items: [], next_cursor: 42 }));
    const client = new ApiClient("", fetcher);

    await expect(client.aiResearchRuns()).rejects.toThrow("next_cursor");
  });

  it("recursively decodes complete news responses into exact safe objects", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(pageJson))
      .mockResolvedValueOnce(jsonResponse(detailJson))
      .mockResolvedValueOnce(jsonResponse(statusJson))
      .mockResolvedValueOnce(jsonResponse({ items: [runJson], debug: "must-not-survive" }));
    const client = new ApiClient("", fetcher);
    client.setMode("live");

    const page = await client.newsEvents({});
    const detail = await client.newsEvent("event-2");
    const status = await client.newsStatus();
    const runs = await client.newsRuns();

    expect(page).toEqual({
      items: [
        {
          id: "event-2",
          cluster_id: "cluster-1",
          version: 2,
          title: "Apple raises quarterly guidance",
          summary: "Revenue guidance increased.",
          event_type: "guidance",
          importance: "high",
          importance_score: 72,
          importance_reasons: [{ rule: "official", points: 30, reason: "Official source" }],
          official: true,
          conflicting_sources: false,
          low_confidence: false,
          published_at: "2026-08-10T12:00:00Z",
          event_at: null,
          first_seen_at: "2026-08-10T12:00:01Z",
          last_seen_at: "2026-08-10T12:01:00Z",
          symbols: [
            {
              ticker: "AAPL",
              confidence: 0.99,
              match_basis: "issuer_cik",
              is_holding: true,
              is_top30: true,
            },
          ],
          source_count: 2,
          ai: {
            state: "succeeded",
            summary_zh: "公司上调季度指引。",
            impact_direction: "positive",
            horizon: "weeks",
            created_at: "2026-08-10T12:02:00Z",
          },
        },
      ],
      next_cursor: "opaque-cursor",
      snapshot: {
        mode: "live",
        universe_id: "universe-1",
        universe_source: "latest_screening",
        screening_id: "screening-1",
        market_snapshot_id: "snapshot-1",
        created_at: "2026-08-10T11:50:00Z",
        universe_count: 30,
        holding_count: 4,
      },
    });
    expect(detail.sources).toEqual([
      {
        id: "source-1",
        provider: "sec",
        source_name: "SEC filing",
        url: "https://www.sec.gov/example",
        title: "Apple filing",
        excerpt: null,
        published_at: "2026-08-10T12:00:00Z",
        event_at: null,
        is_official: true,
      },
    ]);
    expect(detail.versions).toEqual([
      {
        id: "event-1",
        version: 1,
        title: "Apple publishes guidance",
        event_type: "guidance",
        importance: "normal",
        importance_score: 48,
        published_at: "2026-08-10T11:58:00Z",
        created_at: "2026-08-10T11:59:00Z",
      },
    ]);
    expect(detail.ai_analysis?.analysis).toEqual({
      summary_zh: "公司上调指引，短期情绪偏正面。",
      confirmed_facts: ["公司已发布公告"],
      impact_direction: "positive",
      horizon: "weeks",
      catalysts: ["收入指引上调"],
      risks: ["需求不及预期"],
      uncertainties: ["利润率影响待确认"],
      needs_human_review: ["核对原始公告"],
    });
    expect(status).toEqual({
      mode: "live",
      market_phase: "pre_market",
      generated_at: "2026-08-10T12:05:00Z",
      last_successful_snapshot: page.snapshot,
      next_fixed_slot: { name: "08:45", scheduled_for: "2026-08-10T12:45:00Z" },
      stale_age_seconds: 180,
      coverage: { universe_count: 30, symbols_checked: 24, symbols_pending: 6 },
      sources: [
        {
          provider: "sec",
          configured: true,
          state: "healthy",
          last_success_at: "2026-08-10T12:00:00Z",
          retry_after: null,
          message: "Last collection succeeded.",
        },
      ],
      upcoming_earnings: {
        state: "available",
        count: 1,
        items: [
          {
            id: "earnings-1",
            title: "Apple earnings",
            event_type: "earnings",
            event_at: "2026-08-20T20:00:00Z",
            symbols: ["AAPL"],
          },
        ],
      },
      event_count: 18,
    });
    expect(runs).toEqual({
      items: [
        {
          id: "news-run-1",
          phase: "fixed",
          mode: "live",
          slot: "08:45",
          scheduled_for: "2026-08-10T12:45:00Z",
          started_at: "2026-08-10T12:45:01Z",
          completed_at: "2026-08-10T12:46:00Z",
          status: "partial",
          universe_id: "universe-1",
          requested_providers: ["sec", "finnhub"],
          source_count: 15,
          event_count: 8,
          symbol_count: 25,
          unmatched_count: 2,
          report_id: null,
          error_summary: {
            failures: [{ provider: "finnhub", provider_state: "rate_limited" }],
          },
        },
      ],
    });
    expect(JSON.stringify({ page, detail, status, runs })).not.toMatch(
      /raw|secret|api_key|chain_of_thought|provider_response|content_hash|debug|stack/i,
    );
  });

  it.each([
    ["unknown importance", { ...pageJson, items: [{ ...eventJson, importance: "urgent" }] }, "page"],
    ["unknown event type", { ...pageJson, items: [{ ...eventJson, event_type: "alert" }] }, "page"],
    [
      "truthy nested boolean",
      {
        ...pageJson,
        items: [
          {
            ...eventJson,
            symbols: [{ ...eventJson.symbols[0], is_holding: "true" }],
          },
        ],
      },
      "page",
    ],
    ["non-integer version", { ...pageJson, items: [{ ...eventJson, version: 1.5 }] }, "page"],
    [
      "unknown provider state",
      { ...statusJson, sources: [{ ...statusJson.sources[0], state: "recovering" }] },
      "status",
    ],
    ["unknown run status", { items: [{ ...runJson, status: "queued" }] }, "runs"],
    [
      "invalid safe-error pair",
      {
        ...detailJson,
        ai_analysis: {
          ...detailJson.ai_analysis,
          state: "failed",
          analysis: null,
          safe_error: { code: "ai_rate_limited", retryable: false },
        },
      },
      "detail",
    ],
    [
      "successful AI without analysis",
      {
        ...detailJson,
        ai_analysis: { ...detailJson.ai_analysis, analysis: null, safe_error: null },
      },
      "detail",
    ],
  ])("rejects %s at the news API boundary", async (_name, payload, method) => {
    const client = new ApiClient("", vi.fn().mockResolvedValue(jsonResponse(payload)));
    const request =
      method === "status"
        ? client.newsStatus()
        : method === "runs"
          ? client.newsRuns()
          : method === "detail"
            ? client.newsEvent("event-2")
            : client.newsEvents({});

    await expect(request).rejects.toMatchObject({ status: 500, code: "invalid_response" });
  });

  it("rejects unknown scope input before issuing a request", async () => {
    const fetcher = vi.fn();
    const client = new ApiClient("", fetcher);

    await expect(client.newsEvents({ scope: "watchlist" as "all" })).rejects.toMatchObject({
      status: 500,
      code: "invalid_response",
    });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("builds safe mode-isolated news queries, forwards signals, and polls refresh runs", async () => {
    vi.useFakeTimers();
    try {
      const fetcher = vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
        const url = String(input);
        if (url.startsWith("/api/v1/news/events/")) return jsonResponse(detailJson);
        if (url.startsWith("/api/v1/news/tickers/")) return jsonResponse(pageJson);
        if (url.startsWith("/api/v1/news/status")) return jsonResponse(statusJson);
        if (url.startsWith("/api/v1/news/runs")) return jsonResponse({ items: [runJson] });
        if (url === "/api/v1/news/refresh") {
          return jsonResponse({ run_id: "generic-news-run", state: "queued" }, 202);
        }
        if (url === "/api/v1/runs/generic-news-run") {
          return jsonResponse({
            id: "generic-news-run",
            kind: "news_refresh",
            state: "succeeded",
            progress: 1,
            result_id: "news-run-1",
            error: null,
            api_key: "must-not-survive",
            raw_payload: { secret: "must-not-survive" },
          });
        }
        return jsonResponse(pageJson);
      });
      const client = new ApiClient("", fetcher, 10);
      client.setMode("live");
      const controller = new AbortController();

      await client.newsEvents(
        {
          symbol: "AAPL",
          importance: ["critical", "high"],
          event_type: ["earnings", "sec_filing"],
          official_only: false,
          scope: "holdings",
          ai_state: "failed",
          limit: 25,
          cursor: "cursor+/?",
        },
        controller.signal,
      );
      await client.newsEvent("event/a b", controller.signal);
      await client.tickerNews("BRK/B", "next cursor", controller.signal);
      await client.newsStatus(controller.signal);
      await client.newsRuns(controller.signal);
      const refreshing = client.refreshNews(["sec", "finnhub"]);
      await vi.runAllTimersAsync();
      const refreshed = await refreshing;
      expect(refreshed).toMatchObject({
        id: "generic-news-run",
        kind: "news_refresh",
        state: "succeeded",
        result_id: "news-run-1",
      });
      expect(JSON.stringify(refreshed)).not.toMatch(/api_key|raw_payload|secret/i);

      const calls = fetcher.mock.calls;
      expect(calls[0][0]).toBe(
        "/api/v1/news/events?symbol=AAPL&importance=critical&importance=high&event_type=earnings&event_type=sec_filing&official_only=false&scope=holdings&ai_state=failed&limit=25&cursor=cursor%2B%2F%3F&mode=live",
      );
      expect(calls[1][0]).toBe("/api/v1/news/events/event%2Fa%20b?mode=live");
      expect(calls[2][0]).toBe(
        "/api/v1/news/tickers/BRK%2FB?cursor=next+cursor&mode=live",
      );
      expect(calls[3][0]).toBe("/api/v1/news/status?mode=live");
      expect(calls[4][0]).toBe("/api/v1/news/runs?mode=live");
      for (const index of [0, 1, 2, 3, 4]) {
        expect(calls[index][1]).toEqual(expect.objectContaining({ signal: controller.signal }));
      }
      expect(calls[5][0]).toBe("/api/v1/news/refresh");
      expect(calls[5][1]).toEqual(
        expect.objectContaining({
          method: "POST",
          body: JSON.stringify({ mode: "live", providers: ["sec", "finnhub"] }),
        }),
      );
      expect(calls[6][0]).toBe("/api/v1/runs/generic-news-run");
    } finally {
      vi.useRealTimers();
    }
  });

  it("omits undefined news refresh providers", async () => {
    vi.useFakeTimers();
    try {
      const fetcher = vi
        .fn()
        .mockResolvedValueOnce(jsonResponse({ run_id: "run-undefined", state: "queued" }, 202))
        .mockResolvedValueOnce(
          jsonResponse({
            id: "run-undefined",
            kind: "news_refresh",
            state: "succeeded",
            progress: 1,
            result_id: "news-run-2",
            error: null,
          }),
        );
      const client = new ApiClient("", fetcher, 10);

      const pending = client.refreshNews();
      await vi.runAllTimersAsync();
      await pending;

      expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual({ mode: "live" });
    } finally {
      vi.useRealTimers();
    }
  });

  it("uses live mode for every default product operation", () => {
    const fetcher = vi.fn((_input: RequestInfo | URL, _init?: RequestInit) => new Promise<Response>(() => undefined));
    const client = new ApiClient("", fetcher);

    void client.createBacktest();
    void client.createFactorStudy();
    void client.createExperiment("Live Review");
    void client.createSignals();

    expect(client.getMode()).toBe("live");
    expect(fetcher).toHaveBeenCalledTimes(4);
    expect(fetcher.mock.calls.map((call) => JSON.parse(String(call[1]?.body)))).toEqual([
      { mode: "live" },
      { factor: "momentum", mode: "live" },
      { name: "Live Review", mode: "live" },
      { mode: "live", strategy: "price-baseline-v2" },
    ]);
  });

  it("uses live mode for every research and portfolio history read", () => {
    const fetcher = vi.fn((_input: RequestInfo | URL, _init?: RequestInit) => new Promise<Response>(() => undefined));
    const client = new ApiClient("", fetcher);

    void client.defaultPortfolio();
    void client.backtests();
    void client.strategyEvidence();
    void client.factorStudies();
    void client.experiments();
    void client.signals();

    expect(fetcher.mock.calls.map((call) => String(call[0]))).toEqual([
      "/api/v1/portfolio/default?mode=live",
      "/api/v1/backtests?mode=live",
      "/api/v1/research/strategy-evidence?mode=live",
      "/api/v1/research/factors?mode=live",
      "/api/v1/research/experiments?mode=live",
      "/api/v1/research/signals?mode=live",
    ]);
  });

  it("uses live mode for the unified today decision read", () => {
    const fetcher = vi.fn(
      (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Promise<Response>(() => undefined),
    );
    const client = new ApiClient("", fetcher);

    void client.todayDecision();

    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/today/decision?mode=live",
      expect.objectContaining({ signal: undefined }),
    );
  });

  it("sanitizes failed news refresh details before exposing ApiError", async () => {
    vi.useFakeTimers();
    try {
      const fetcher = vi
        .fn()
        .mockResolvedValueOnce(jsonResponse({ run_id: "failed-news", state: "queued" }, 202))
        .mockResolvedValueOnce(
          jsonResponse({
            id: "failed-news",
            kind: "news_refresh",
            state: "failed",
            progress: 1,
            result_id: null,
            error: {
              code: "run_failed",
              message: "The background operation failed.",
              details: {
                api_key: "must-not-survive",
                raw_payload: { secret: "must-not-survive" },
              },
              retryable: false,
              secret: "must-not-survive",
            },
            api_key: "must-not-survive",
          }),
        );
      const client = new ApiClient("", fetcher, 10);

      const settled = client.refreshNews().catch((reason: unknown) => reason);
      await vi.runAllTimersAsync();
      const error = await settled;

      expect(error).toBeInstanceOf(ApiError);
      expect(error).toMatchObject({
        status: 409,
        code: "run_failed",
        message: "The background operation failed.",
        details: {},
        retryable: false,
      });
      expect(JSON.stringify(error)).not.toMatch(/api_key|raw_payload|secret/i);
    } finally {
      vi.useRealTimers();
    }
  });

  it("rejects non-object failed news refresh details", async () => {
    vi.useFakeTimers();
    try {
      const fetcher = vi
        .fn()
        .mockResolvedValueOnce(jsonResponse({ run_id: "invalid-news", state: "queued" }, 202))
        .mockResolvedValueOnce(
          jsonResponse({
            id: "invalid-news",
            kind: "news_refresh",
            state: "failed",
            progress: 1,
            result_id: null,
            error: {
              code: "run_failed",
              message: "The background operation failed.",
              details: "unsafe detail",
              retryable: false,
            },
          }),
        );
      const client = new ApiClient("", fetcher, 10);

      const settled = client.refreshNews().catch((reason: unknown) => reason);
      await vi.runAllTimersAsync();

      await expect(settled).resolves.toMatchObject({
        status: 500,
        code: "invalid_response",
      });
    } finally {
      vi.useRealTimers();
    }
  });

  it("counts AI summary limits by Unicode code points", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse({
          ...detailJson,
          ai_analysis: {
            ...detailJson.ai_analysis,
            analysis: { ...analysisPayloadJson, summary_zh: "😀".repeat(800) },
          },
        }),
      )
      .mockResolvedValueOnce(
        jsonResponse({
          ...detailJson,
          ai_analysis: {
            ...detailJson.ai_analysis,
            analysis: { ...analysisPayloadJson, summary_zh: "😀".repeat(801) },
          },
        }),
      );
    const client = new ApiClient("", fetcher);

    await expect(client.newsEvent("event-800")).resolves.toMatchObject({
      ai_analysis: { analysis: { summary_zh: "😀".repeat(800) } },
    });
    await expect(client.newsEvent("event-801")).rejects.toMatchObject({
      status: 500,
      code: "invalid_response",
    });
  });

  it("sends the selected data mode through portfolio import and analysis", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        jsonResponse({
          id: "portfolio-live",
          name: "我的组合",
          mode: "live",
          cash_balance_usd: 1250.5,
          invalid_tickers: [],
          sync_run_id: null,
          sync_state: "not_required",
          position_statuses: [
            {
              ticker: "AAPL",
              sync_state: "not_required",
              analysis_origin: "screening_universe",
            },
          ],
        }, 201),
      )
      .mockResolvedValueOnce(jsonResponse({ portfolio_id: "portfolio-live" }));
    const client = new ApiClient("", fetcher);
    client.setMode("live");

    await client.importPortfolio({
      name: "我的组合",
      cash_balance_usd: 1250.5,
      positions: [{ ticker: "AAPL", shares: 1, cost_basis: 333.37 }],
    });
    await client.portfolioAnalysis("portfolio-live");

    expect(fetcher.mock.calls[0][0]).toBe("/api/v1/portfolio/import");
    expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual({
      mode: "live",
      name: "我的组合",
      cash_balance_usd: 1250.5,
      positions: [{ ticker: "AAPL", shares: 1, cost_basis: 333.37 }],
    });
    expect(fetcher.mock.calls[1][0]).toBe(
      "/api/v1/portfolio/portfolio-live/analysis?mode=live",
    );
  });

  it("strictly decodes holding synchronization and retry acceptance", async () => {
    const payload = {
      portfolio_id: "portfolio-intc",
      run_id: "run-holding-intc",
      state: "running",
      items: [
        {
          ticker: "INTC",
          stage: "prices",
          state: "running",
          sources: { history: "yahoo" },
          data_as_of: "2026-08-13",
          last_success_at: null,
          error: null,
        },
      ],
    };
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(payload))
      .mockResolvedValueOnce(jsonResponse({ run_id: "run-holding-intc", state: "queued" }, 202));
    const client = new ApiClient("", fetcher);

    await expect(client.holdingSync("portfolio-intc")).resolves.toEqual(payload);
    await expect(client.retryHoldingSync("portfolio-intc")).resolves.toEqual({
      run_id: "run-holding-intc",
      state: "queued",
    });
  });

  it("rejects malformed or sensitive holding synchronization errors", async () => {
    const payload = {
      portfolio_id: "portfolio-intc",
      run_id: "run-holding-intc",
      state: "failed",
      items: [
        {
          ticker: "INTC",
          stage: "prices",
          state: "failed",
          sources: {},
          data_as_of: null,
          last_success_at: null,
          error: {
            code: "history_unavailable",
            retryable: true,
            details: "api_key=must-not-survive",
          },
        },
      ],
    };
    const fetcher = vi.fn(async () => jsonResponse(payload));

    await expect(new ApiClient("", fetcher).holdingSync("portfolio-intc")).rejects.toMatchObject({
      code: "invalid_response",
    });
  });
});
