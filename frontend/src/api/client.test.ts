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

const operationsStatusJson = {
  service: "running",
  runner: "idle",
  last_completed_session: "2026-08-21",
  current_run: null,
  next_due_at: "2026-08-24T20:30:00+00:00",
  evidence: {
    state: "partial",
    sip: "unavailable",
    corporate_actions: "healthy",
    sec: "healthy",
    latest_receipt_at: null,
  },
  backup: {
    state: "healthy",
    latest_backup_id: "backup-1",
    last_verified_at: "2026-08-24T13:00:00+00:00",
  },
  maturity: {
    monthly_observations: 3,
    monthly_required: 20,
    shadow_sessions: 14,
    shadow_required: 63,
  },
  limitations: ["sip_evidence_unavailable", "observations_immature"],
  generated_at: "2026-08-24T13:00:00+00:00",
};

it("strictly decodes safe operations status", async () => {
  const client = new ApiClient("", async () => jsonResponse(operationsStatusJson));
  await expect(client.operationsStatus()).resolves.toEqual(operationsStatusJson);

  const hostile = new ApiClient("", async () =>
    jsonResponse({ ...operationsStatusJson, api_key: "secret" }),
  );
  await expect(hostile.operationsStatus()).rejects.toMatchObject({ code: "invalid_response" });
});

it("accepts every completed phase from the real operations workflow", async () => {
  const currentRun = {
    id: "c84a13d765fedaeb17d65599337ad428a1cac09045a077e3131b972e863ccc33",
    target_session: "2026-09-03",
    status: "succeeded",
    phases: [
      "schema_audit",
      "pre_backup",
      "data_bootstrap",
      "live_publication",
      "strategy_validation",
      "holding_overlay",
      "news",
      "evidence",
      "capital_readiness",
      "health",
      "post_backup",
    ],
  };
  const client = new ApiClient("", async () =>
    jsonResponse({ ...operationsStatusJson, current_run: currentRun }),
  );

  await expect(client.operationsStatus()).resolves.toMatchObject({ current_run: currentRun });
});

describe("ApiClient", () => {
  it("accepts an older eight-source authority response while preserving new optional flags", async () => {
    const base = {
      requirement_id: "sec_edgar/company_facts",
      provider: "sec_edgar",
      dataset: "company_facts",
      terms_url: "https://www.sec.gov/about/webmaster-frequently-asked-questions",
      permissions: ["historical_backtest", "raw_storage"],
      document_checksum: null,
      captured_at: null,
      confirmed_until: null,
    };
    const fetcher = vi.fn()
      .mockResolvedValueOnce(jsonResponse({ items: [base] }))
      .mockResolvedValueOnce(jsonResponse({ items: [{ ...base, required: true }, {
        ...base,
        requirement_id: "sec_edgar/original_filing",
        dataset: "original_filing",
        required: false,
      }] }));
    const client = new ApiClient("", fetcher);

    expect((await client.dataAuthorityRequirements()).items[0].required).toBe(true);
    expect((await client.dataAuthorityRequirements()).items.map((item) => item.required)).toEqual([true, false]);
  });
  it("accepts ten authority requirements while keeping FDIC unconfirmed", async () => {
    const items = Array.from({ length: 10 }, (_, index) => ({
      requirement_id: index === 9 ? "fdic_bankfind/bank_call_reports" : `provider_${index}/dataset`,
      provider: index === 9 ? "fdic_bankfind" : `provider_${index}`,
      dataset: index === 9 ? "bank_call_reports" : "dataset",
      terms_url: "https://www.fdic.gov/about/website-policies",
      permissions: ["historical_backtest", "raw_storage"],
      required: index !== 9,
      document_checksum: null,
      captured_at: null,
      confirmed_until: null,
    }));
    const client = new ApiClient("", vi.fn().mockResolvedValue(jsonResponse({ items })));

    await expect(client.dataAuthorityRequirements()).resolves.toMatchObject({
      items: expect.arrayContaining([expect.objectContaining({
        requirement_id: "fdic_bankfind/bank_call_reports",
        required: false,
        confirmed_until: null,
      })]),
    });
  });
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

  it("strictly decodes provider configuration and capability results", async () => {
    const providerIds = [
      "alpaca", "twelve_data", "finnhub", "massive", "sec", "marketaux",
      "alpha_vantage", "openai_compatible", "nasdaq_trader", "us_treasury",
      "wikimedia_sp500", "gdelt", "yahoo", "federal_reserve", "openfda", "ffiec_pws",
    ];
    const item = (provider_id: string) => ({
      provider_id,
      display_name: provider_id,
      registration_url: "https://example.com/register",
      help_url: "https://example.com/help",
      capabilities: ["quotes"],
      credential_fields: [],
      required: false,
      enabled: true,
      non_secret: {},
      secret_present: {},
      secret_suffix: {},
      updated_at: null,
    });
    const fetcher = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ items: providerIds.map(item) }), { status: 200 }))
      .mockResolvedValueOnce(new Response(JSON.stringify({
        provider_id: "alpaca",
        state: "degraded",
        capabilities: { quotes: "available", bars: "unavailable" },
        quota: { credits_used: 2, credits_left: null, resets_at: null },
        checked_at: "2026-08-31T12:00:00Z",
        error: { code: "entitlement_missing", retryable: false, retry_at: null },
      }), { status: 200 }));
    const client = new ApiClient("", fetcher);

    await expect(client.providerConfigurations()).resolves.toHaveLength(16);
    await expect(client.testProviderConfiguration("alpaca")).resolves.toMatchObject({
      state: "degraded",
      capabilities: { quotes: "available", bars: "unavailable" },
    });
  });

  it("rejects secret fields and negative quotas in provider configuration responses", async () => {
    const configurationFetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      items: [{
        provider_id: "alpaca",
        display_name: "Alpaca",
        registration_url: "https://example.com",
        help_url: "https://example.com/help",
        capabilities: ["quotes"],
        credential_fields: [],
        required: true,
        enabled: true,
        non_secret: {},
        secret_present: {},
        secret_suffix: {},
        updated_at: null,
        token: "must-not-survive",
      }],
    }), { status: 200 }));
    const quotaFetcher = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      provider_id: "alpaca",
      state: "degraded",
      capabilities: { quotes: "available" },
      quota: { credits_used: -1, credits_left: null, resets_at: null },
      checked_at: "2026-08-31T12:00:00Z",
      error: null,
    }), { status: 200 }));

    await expect(new ApiClient("", configurationFetcher).providerConfigurations()).rejects.toMatchObject({ code: "invalid_response" });
    await expect(new ApiClient("", quotaFetcher).testProviderConfiguration("alpaca")).rejects.toMatchObject({ code: "invalid_response" });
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

  it("strictly decodes formal data authority state before a snapshot exists", async () => {
    const payload = {
      state: "rate_limited",
      active_snapshot_id: null,
      as_of: null,
      latest_session: null,
      snapshot_age_seconds: null,
      progress: { completed: 7, total: 12, next_retry_at: "2026-08-28T12:05:00Z" },
      blockers: [{
        code: "rate_limited", provider: "twelve_data_bars",
        dataset: "us_equity_daily_bars", ticker: null,
      }],
      sources: [{
        provider: "twelve_data_bars", dataset: "us_equity_daily_bars",
        role: "secondary_bars", state: "blocked", latest_available_at: null,
      }],
    };
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(payload), { status: 200 }),
    );

    await expect(new ApiClient("", fetcher).dataAuthorityStatus()).resolves.toEqual(payload);
    expect(fetcher).toHaveBeenCalledWith(
      "/api/v1/providers/data-authority/status",
      expect.any(Object),
    );
  });

  it("rejects unknown fields in the formal data authority contract", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({
        state: "ready", active_snapshot_id: "live-1", as_of: "2026-08-28T12:00:00Z",
        latest_session: "2026-08-27", snapshot_age_seconds: 3600,
        progress: { completed: 1, total: 1, next_retry_at: null },
        blockers: [], sources: [], secret: "must-not-survive",
      }), { status: 200 }),
    );

    await expect(new ApiClient("", fetcher).dataAuthorityStatus()).rejects.toMatchObject({
      code: "invalid_response",
    });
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

const researchChecksum = "a".repeat(64);
const researchFactorGateCodes = [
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
] as const;
const researchStrategyGateCodes = [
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
] as const;
const researchScenarioCodes = [
  "base_open",
  "cost_30",
  "cost_50",
  "next_vwap",
  "delay_one_session",
] as const;

const researchMetricsJson = {
  minimum_price_market_sessions: 1260,
  minimum_sec_quarters: null,
  minimum_news_sessions: null,
  minimum_news_clusters: null,
  minimum_median_coverage: 0.82,
  minimum_fold_coverage: 0.71,
  minimum_rank_ic_20d: 0.03,
  minimum_icir: 0.4,
  minimum_direction_hit_rate: 0.56,
  minimum_aligned_horizons: 3,
  maximum_reverse_rank_ic: 0,
  minimum_quintile_fold_ratio: 0.8,
  minimum_neutralized_rank_ic: 0.02,
  maximum_rank_correlation: 0.4,
  minimum_ablation_sharpe_gain: null,
  minimum_deflated_sharpe_probability: 0.97,
  optional_source_coverage: null,
};
const researchEvaluationJson = {
  id: "evaluation-1",
  factor_version_id: "factor-1",
  context_snapshot_id: "context-1",
  data_manifest_checksum: researchChecksum,
  judge_policy_version: "factor-promotion-v1",
  metrics: researchMetricsJson,
  gates: researchFactorGateCodes.map((code) => ({
    code,
    state: code === "optional_source_coverage" ? "not_applicable" : "passed",
    actual: code === "optional_source_coverage" ? null : 1,
    threshold: code === "optional_source_coverage" ? null : 0,
    hard: code !== "optional_source_coverage",
    reason: `${code} was evaluated.`,
  })),
  verdict: "qualified",
  checksum: researchChecksum,
  created_at: "2026-08-19T12:00:00Z",
};
const researchFactorSummaryJson = {
  id: "factor-1",
  name: "Price momentum",
  family: "momentum",
  source_dependencies: ["price_volume"],
  expected_direction: 1,
  primary_horizon: 20,
  code_checksum: researchChecksum,
  parent_factor_version_id: null,
  created_by_run_id: "research-run-1",
  created_at: "2026-08-19T11:00:00Z",
  latest_evaluation: researchEvaluationJson,
};
const researchFactorDetailJson = {
  version: researchFactorSummaryJson,
  expression: { operator: "column", name: "momentum_20d" },
  observation_policy: { as_of: "session_close", lag_sessions: 1, missing: null },
  evaluations: [researchEvaluationJson],
};
const researchFactorEvidenceJson = {
  factor_version_id: "factor-1",
  lifecycle_state: "blocked",
  semantic_trial_count: 3,
  first_hard_failure: "coverage_insufficient",
  analytics: {},
  equity: [],
  partitions: [],
  benchmarks: ["SPY", "investable_equal_weight"],
  strategy_version_id: null,
  backtest_id: null,
  backtest_trial_id: null,
};
const researchStrategyGatesJson = researchStrategyGateCodes.map((code) => ({
  code,
  state: "passed",
  actual: 1,
  threshold: 0,
  reason: `${code} was evaluated.`,
}));
const researchStrategySummaryJson = {
  id: "strategy-1",
  parent_version_id: "strategy-price-baseline-v2",
  target_size: 15,
  rebalance_rule: "weekly",
  hard_risk_policy_id: "northstar-hard-risk-v1",
  created_by_run_id: "research-run-1",
  content_checksum: researchChecksum,
  created_at: "2026-08-19T11:00:00Z",
  status: "candidate",
  backtest_id: "backtest-1",
  gates: researchStrategyGatesJson,
  required_warnings: [],
  activation_eligible: true,
  failure: null,
};
const researchScenariosJson = researchScenarioCodes.map((code) => ({
  code,
  status: "completed",
  reason_code: null,
  full_checksum: researchChecksum,
  fold_checksums: Array.from({ length: 5 }, () => researchChecksum),
  holdout_checksum: researchChecksum,
  formal_full_checksum: researchChecksum,
  formal_fold_checksums: Array.from({ length: 5 }, () => researchChecksum),
  formal_holdout_checksum: researchChecksum,
}));
const researchPromotionMetricsJson = {
  holdout_sharpe: 0.8,
  holdout_sharpe_gain: 0.2,
  holdout_net_return_gain: 0.04,
  drawdown_degradation: 0.01,
  better_fold_ratio: 0.8,
  cost_30bps_ir: 0.2,
  stress_holdout_return: 0.01,
  delayed_excess_return: 0.02,
  breakeven_cost_multiple: 2.4,
  maximum_adv_participation: 0.02,
  portfolio_valid: 1,
  deflated_sharpe_probability: 0.97,
};
const researchStrategyDetailJson = {
  version: researchStrategySummaryJson,
  factors: [
    {
      factor_version_id: "factor-1",
      weight: 1,
      direction: 1,
      transform: { operator: "identity" },
      missing_policy: { missing: null },
    },
  ],
  events: [],
  scenarios: researchScenariosJson,
  metrics: researchPromotionMetricsJson,
};
const researchDiffJson = {
  formal_strategy_version_id: "strategy-price-baseline-v2",
  candidate_strategy_version_id: "strategy-1",
  factor_changes: [
    {
      factor_version_id: "factor-1",
      formal_weight: 0.5,
      candidate_weight: 1,
      formal_direction: 1,
      candidate_direction: 1,
    },
  ],
  target_size: { formal: 20, candidate: 15 },
  rebalance_rule: { formal: "monthly", candidate: "weekly" },
  holdings: { formal: [], candidate: [] },
  cash: { formal: 1_000_000, candidate: 1_000_000 },
  turnover: { formal: 0, candidate: 0 },
  evidence_checksum: researchChecksum,
};
const researchOverviewJson = {
  active_strategy: {
    mode: "live",
    strategy_version_id: "strategy-price-baseline-v2",
    activation_event_id: "event-baseline",
    activation_id: "activation-baseline",
    rollback_eligible: false,
    lock_version: 1,
    updated_at: "2026-08-19T10:00:00Z",
  },
  pending_activation: null,
  factors: [researchFactorSummaryJson],
  strategies: [researchStrategySummaryJson],
};
const factorDiscoveryBatchJson = {
  id: "discovery-batch-1",
  template_id: "northstar-public-evidence-ten-v1",
  template_checksum: researchChecksum,
  context_snapshot_id: "context-1",
  state: "completed",
  counts: { qualified: 10, rejected: 0, blocked: 0, failed: 0 },
  candidates: Array.from({ length: 10 }, (_, index) => ({
    id: `candidate-${index + 1}`,
    sequence: index + 1,
    name: `公开因子 ${index + 1}`,
    family: `family-${index + 1}`,
    factor_version_id: `factor-${index + 1}`,
    trial_attempt_id: `trial-${index + 1}`,
    recipe_checksum: researchChecksum,
    state: "qualified",
    development_evaluation_id: `development-${index + 1}`,
    evaluation_id: `evaluation-${index + 1}`,
    safe_failure_code: null,
    checksum: researchChecksum,
  })),
  blend: null,
  challenger_strategy_version_id: null,
  strategy_lifecycle_state: null,
  backtest_id: null,
  strategy_failure_code: null,
  checksum: researchChecksum,
  created_at: "2026-09-03T10:00:00Z",
};

function directJsonResponse(payload: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  } as Response;
}

describe("research promotion client", () => {
  it("strictly decodes exact ten-candidate discovery batches", async () => {
    const validFetcher = vi.fn().mockResolvedValue(
      jsonResponse({ items: [factorDiscoveryBatchJson], next_cursor: null }),
    );
    const validClient = new ApiClient("", validFetcher);

    await expect(validClient.factorDiscoveryBatches()).resolves.toMatchObject({
      items: [{ counts: { qualified: 10 }, candidates: expect.any(Array) }],
    });
    expect(validFetcher).toHaveBeenCalledWith(
      "/api/v1/research/factor-discovery-batches?limit=20",
      expect.objectContaining({ signal: undefined }),
    );

    const invalidClient = new ApiClient("", vi.fn().mockResolvedValue(jsonResponse({
      items: [{
        ...factorDiscoveryBatchJson,
        candidates: factorDiscoveryBatchJson.candidates.slice(0, 9),
        counts: { qualified: 9, rejected: 0, blocked: 0, failed: 0 },
      }],
      next_cursor: null,
    })));
    await expect(invalidClient.factorDiscoveryBatches()).rejects.toMatchObject({
      code: "invalid_response",
    });
  });

  it("strictly decodes every read surface and keeps formal research LIVE-only", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse(researchOverviewJson))
      .mockResolvedValueOnce(jsonResponse({ items: [researchFactorSummaryJson], next_cursor: null }))
      .mockResolvedValueOnce(jsonResponse(researchFactorDetailJson))
      .mockResolvedValueOnce(jsonResponse({ items: [researchEvaluationJson], next_cursor: null }))
      .mockResolvedValueOnce(jsonResponse({ items: [researchStrategySummaryJson], next_cursor: null }))
      .mockResolvedValueOnce(jsonResponse(researchStrategyDetailJson))
      .mockResolvedValueOnce(jsonResponse(researchDiffJson));
    const client = new ApiClient("", fetcher);
    client.setMode("demo");
    const controller = new AbortController();

    await expect(client.researchOverview(controller.signal)).resolves.toMatchObject({
      active_strategy: { mode: "live" },
    });
    await expect(client.factorVersions(20, undefined, controller.signal)).resolves.toMatchObject({
      items: [{ id: "factor-1", latest_evaluation: { verdict: "qualified" } }],
    });
    await expect(client.factorVersion("factor-1", controller.signal)).resolves.toMatchObject({
      expression: { operator: "column", name: "momentum_20d" },
    });
    await expect(
      client.factorEvaluations("factor-1", 20, undefined, controller.signal),
    ).resolves.toMatchObject({ items: [{ metrics: { minimum_ablation_sharpe_gain: null } }] });
    await expect(client.strategyVersions(20, undefined, controller.signal)).resolves.toMatchObject({
      items: [{ id: "strategy-1", activation_eligible: true }],
    });
    const strategy = await client.strategyVersion("strategy-1", controller.signal);
    expect(strategy.scenarios.map((scenario) => scenario.code)).toEqual(researchScenarioCodes);
    await expect(
      client.strategyVersionDiff("strategy-1", controller.signal),
    ).resolves.toMatchObject({ target_size: { formal: 20, candidate: 15 } });

    expect(fetcher.mock.calls.map((call) => String(call[0]))).toEqual([
      "/api/v1/research/overview",
      "/api/v1/research/factors?limit=20",
      "/api/v1/research/factors/factor-1",
      "/api/v1/research/factors/factor-1/evaluations?limit=20",
      "/api/v1/research/strategy-versions?limit=20",
      "/api/v1/research/strategy-versions/strategy-1",
      "/api/v1/research/strategy-versions/strategy-1/diff",
    ]);
    expect(fetcher.mock.calls.every((call) => call[1]?.signal === controller.signal)).toBe(true);
  });

  it.each(["blocked", "failed"] as const)(
    "decodes %s factor evidence without changing it into another lifecycle state",
    async (lifecycleState) => {
      const fetcher = vi.fn().mockResolvedValue(jsonResponse({
        ...researchFactorEvidenceJson,
        lifecycle_state: lifecycleState,
        first_hard_failure: lifecycleState === "blocked" ? "coverage_insufficient" : "execution_failed",
      }));
      const client = new ApiClient("", fetcher);

      await expect(client.factorEvidence("factor-1")).resolves.toMatchObject({
        factor_version_id: "factor-1",
        lifecycle_state: lifecycleState,
      });
      expect(fetcher).toHaveBeenCalledWith(
        "/api/v1/research/factors/factor-1/evidence?mode=live",
        expect.objectContaining({ signal: undefined }),
      );
    },
  );

  it("encodes cursors and rejects invalid list inputs before fetching", async () => {
    const fetcher = vi.fn().mockResolvedValue(
      jsonResponse({ items: [researchFactorSummaryJson], next_cursor: "next-cursor" }),
    );
    const client = new ApiClient("", fetcher);

    await client.factorVersions(50, "cursor +/= value");
    expect(String(fetcher.mock.calls[0][0])).toBe(
      "/api/v1/research/factors?limit=50&cursor=cursor+%2B%2F%3D+value",
    );
    await expect(client.factorVersions(0)).rejects.toMatchObject({ code: "invalid_request" });
    await expect(client.strategyVersions(51)).rejects.toMatchObject({ code: "invalid_request" });
    await expect(client.factorEvaluations("factor-1", 20, " ")).rejects.toMatchObject({
      code: "invalid_request",
    });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["top-level extra", { ...researchFactorDetailJson, raw_payload: { api_key: "unsafe" } }],
    [
      "nested expression extra",
      {
        ...researchFactorDetailJson,
        expression: {
          ...researchFactorDetailJson.expression,
          raw_payload: { api_key: "unsafe" },
        },
      },
    ],
    [
      "non-finite metric",
      {
        ...researchFactorDetailJson,
        version: {
          ...researchFactorSummaryJson,
          latest_evaluation: {
            ...researchEvaluationJson,
            metrics: { ...researchMetricsJson, minimum_rank_ic_20d: Number.NaN },
          },
        },
        evaluations: [
          {
            ...researchEvaluationJson,
            metrics: { ...researchMetricsJson, minimum_rank_ic_20d: Number.NaN },
          },
        ],
      },
    ],
    [
      "unknown gate",
      {
        ...researchFactorDetailJson,
        version: {
          ...researchFactorSummaryJson,
          latest_evaluation: {
            ...researchEvaluationJson,
            gates: [
              ...researchEvaluationJson.gates.slice(0, -1),
              { ...researchEvaluationJson.gates.at(-1), code: "agent_override" },
            ],
          },
        },
        evaluations: [
          {
            ...researchEvaluationJson,
            gates: [
              ...researchEvaluationJson.gates.slice(0, -1),
              { ...researchEvaluationJson.gates.at(-1), code: "agent_override" },
            ],
          },
        ],
      },
    ],
  ])("rejects unsafe factor detail: %s", async (_name, payload) => {
    const client = new ApiClient("", vi.fn().mockResolvedValue(directJsonResponse(payload)));

    await expect(client.factorVersion("factor-1")).rejects.toMatchObject({
      code: "invalid_response",
    });
  });

  it("preserves numeric zero separately from missing null", async () => {
    const zero = {
      ...researchEvaluationJson,
      metrics: {
        ...researchMetricsJson,
        maximum_reverse_rank_ic: 0,
        minimum_ablation_sharpe_gain: null,
      },
    };
    const client = new ApiClient(
      "",
      vi.fn().mockResolvedValue(jsonResponse({ items: [zero], next_cursor: null })),
    );

    const result = await client.factorEvaluations("factor-1");

    expect(result.items[0].metrics.maximum_reverse_rank_ic).toBe(0);
    expect(result.items[0].metrics.minimum_ablation_sharpe_gain).toBeNull();
  });

  it("preserves nullable strategy, activation, scenario, and diff fields", async () => {
    const fixedFailure = {
      code: "judge_gate_failed",
      retryable: false,
      message: "The strategy has not passed every fixed promotion gate.",
    };
    const strategyWithoutEvidence = {
      ...researchStrategySummaryJson,
      parent_version_id: null,
      created_by_run_id: null,
      backtest_id: null,
      gates: [],
      required_warnings: ["short_shadow_history"],
      activation_eligible: false,
      failure: fixedFailure,
    };
    const pendingActivation = {
      id: "activation-pending",
      mode: "live",
      strategy_version_id: "strategy-1",
      replaced_strategy_version_id: null,
      request_event_id: null,
      approved_by: "user-1",
      approved_at: "2026-08-19T12:00:00Z",
      evidence_checksum: researchChecksum,
      effective_snapshot_id: null,
      effective_signal_batch_id: null,
      rollback_of_activation_id: null,
      state: "pending",
      warnings: [],
      note: "Reviewed",
      idempotency_key: "activate-1",
      safe_error: null,
      created_at: "2026-08-19T12:00:00Z",
      activated_at: null,
    };
    const unavailableScenarios = researchScenariosJson.map((scenario) =>
      scenario.code === "next_vwap"
        ? { ...scenario, status: "unavailable", reason_code: "provider_vwap_unavailable" }
        : scenario,
    );
    const nullableDiff = {
      ...researchDiffJson,
      factor_changes: [
        {
          factor_version_id: "factor-1",
          formal_weight: null,
          candidate_weight: 1,
          formal_direction: null,
          candidate_direction: 1,
        },
      ],
    };
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({
        ...researchOverviewJson,
        pending_activation: pendingActivation,
        strategies: [strategyWithoutEvidence],
      }))
      .mockResolvedValueOnce(jsonResponse({
        version: strategyWithoutEvidence,
        factors: researchStrategyDetailJson.factors,
        events: [],
        scenarios: [],
        metrics: null,
      }))
      .mockResolvedValueOnce(jsonResponse({
        ...researchStrategyDetailJson,
        scenarios: unavailableScenarios,
      }))
      .mockResolvedValueOnce(jsonResponse(nullableDiff));
    const client = new ApiClient("", fetcher);

    const overview = await client.researchOverview();
    expect(overview.pending_activation).toMatchObject({
      replaced_strategy_version_id: null,
      request_event_id: null,
      safe_error: null,
      activated_at: null,
    });
    expect(overview.strategies[0]).toMatchObject({
      parent_version_id: null,
      created_by_run_id: null,
      backtest_id: null,
      failure: fixedFailure,
    });
    await expect(client.strategyVersion("strategy-1")).resolves.toMatchObject({
      metrics: null,
      scenarios: [],
    });
    const unavailable = await client.strategyVersion("strategy-1");
    expect(unavailable.scenarios[3]).toMatchObject({
      status: "unavailable",
      reason_code: "provider_vwap_unavailable",
    });
    await expect(client.strategyVersionDiff("strategy-1")).resolves.toMatchObject({
      factor_changes: [{ formal_weight: null, formal_direction: null }],
    });
  });

  it.each([
    ["top-level extra", { ...researchStrategyDetailJson, raw_payload: { secret: "unsafe" } }],
    [
      "nested factor extra",
      {
        ...researchStrategyDetailJson,
        factors: [
          { ...researchStrategyDetailJson.factors[0], api_key: "must-not-survive" },
        ],
      },
    ],
    [
      "non-finite metric",
      {
        ...researchStrategyDetailJson,
        metrics: { ...researchPromotionMetricsJson, holdout_sharpe: Number.POSITIVE_INFINITY },
      },
    ],
    [
      "unknown gate",
      {
        ...researchStrategyDetailJson,
        version: {
          ...researchStrategySummaryJson,
          gates: [
            ...researchStrategyGatesJson.slice(0, -1),
            { ...researchStrategyGatesJson.at(-1), code: "agent_override" },
          ],
        },
      },
    ],
  ])("rejects unsafe strategy detail: %s", async (_name, payload) => {
    const client = new ApiClient("", vi.fn().mockResolvedValue(directJsonResponse(payload)));

    await expect(client.strategyVersion("strategy-1")).rejects.toMatchObject({
      code: "invalid_response",
    });
  });

  it("sanitizes HTTP error details and rejects non-object details", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(jsonResponse({
        error: {
          code: "stale_evidence",
          message: "The promotion evidence is stale and must be refreshed.",
          details: { api_key: "must-not-survive", raw_payload: { secret: "unsafe" } },
          retryable: true,
        },
      }, 409))
      .mockResolvedValueOnce(jsonResponse({
        error: {
          code: "stale_evidence",
          message: "The promotion evidence is stale and must be refreshed.",
          details: "unsafe",
          retryable: true,
        },
      }, 409));
    const client = new ApiClient("", fetcher);

    const safe = await client.researchOverview().catch((reason: unknown) => reason);
    expect(safe).toMatchObject({ code: "stale_evidence", details: {}, retryable: true });
    expect(JSON.stringify(safe)).not.toMatch(/api_key|raw_payload|secret/i);
    await expect(client.researchOverview()).rejects.toMatchObject({ code: "invalid_response" });
  });

  it("honors an already-aborted promotion write without fetching", async () => {
    const fetcher = vi.fn();
    const controller = new AbortController();
    controller.abort();
    const client = new ApiClient("", fetcher);

    await expect(client.requestStrategyActivation("strategy-1", {
      warnings: [],
      note: "Reviewed",
      idempotency_key: "activate-1",
    }, controller.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("polls activation, rollback, and versioned backtest writes with exact bodies", async () => {
    vi.useFakeTimers();
    try {
      const terminal = {
        id: "run-1",
        kind: "strategy_activation_request",
        state: "succeeded",
        progress: 1,
        result_id: "activation-1",
        error: null,
        created_at: "2026-08-19T12:00:00Z",
        updated_at: "2026-08-19T12:00:01Z",
      };
      const fetcher = vi
        .fn()
        .mockResolvedValueOnce(jsonResponse({ run_id: "run-1", state: "queued" }, 202))
        .mockResolvedValueOnce(jsonResponse(terminal))
        .mockResolvedValueOnce(jsonResponse({ run_id: "run-2", state: "queued" }, 202))
        .mockResolvedValueOnce(jsonResponse({ ...terminal, id: "run-2", result_id: "rollback-1" }))
        .mockResolvedValueOnce(jsonResponse({ run_id: "run-3", state: "queued" }, 202))
        .mockResolvedValueOnce(jsonResponse({ ...terminal, id: "run-3", result_id: "backtest-1" }));
      const client = new ApiClient("", fetcher, 10);

      const activation = client.requestStrategyActivation("strategy-1", {
        warnings: ["optional_provider_coverage"],
        note: "Activate after LIVE refresh",
        idempotency_key: "activate-1",
      });
      await vi.runAllTimersAsync();
      await expect(activation).resolves.toMatchObject({ result_id: "activation-1" });
      const rollback = client.requestStrategyRollback("activation-1", {
        note: "Restore prior formal strategy",
        idempotency_key: "rollback-1",
      });
      await vi.runAllTimersAsync();
      await expect(rollback).resolves.toMatchObject({ result_id: "rollback-1" });
      const backtest = client.createVersionedBacktest({
        strategy_version_id: "strategy-1",
        context_snapshot_id: "context-1",
        protocol: "promotion",
      });
      await vi.runAllTimersAsync();
      await expect(backtest).resolves.toMatchObject({ result_id: "backtest-1" });

      expect(JSON.parse(String(fetcher.mock.calls[0][1]?.body))).toEqual({
        warnings: ["optional_provider_coverage"],
        note: "Activate after LIVE refresh",
        idempotency_key: "activate-1",
      });
      expect(JSON.parse(String(fetcher.mock.calls[2][1]?.body))).toEqual({
        note: "Restore prior formal strategy",
        idempotency_key: "rollback-1",
      });
      expect(JSON.parse(String(fetcher.mock.calls[4][1]?.body))).toEqual({
        strategy_version_id: "strategy-1",
        context_snapshot_id: "context-1",
        protocol: "promotion",
      });
    } finally {
      vi.useRealTimers();
    }
  });

  it("sanitizes failed promotion Run details and rejects malformed error shapes", async () => {
    vi.useFakeTimers();
    try {
      const failed = {
        id: "run-failed",
        kind: "strategy_activation_request",
        state: "failed",
        progress: 1,
        result_id: null,
        error: {
          code: "stale_evidence",
          message: "The promotion evidence is stale and must be refreshed.",
          details: { api_key: "must-not-survive", raw_payload: { secret: "unsafe" } },
          retryable: true,
        },
        created_at: "2026-08-19T12:00:00Z",
        updated_at: "2026-08-19T12:00:01Z",
      };
      const fetcher = vi
        .fn()
        .mockResolvedValueOnce(jsonResponse({ run_id: "run-failed", state: "queued" }, 202))
        .mockResolvedValueOnce(jsonResponse(failed))
        .mockResolvedValueOnce(jsonResponse({ run_id: "run-invalid", state: "queued" }, 202))
        .mockResolvedValueOnce(
          jsonResponse({
            ...failed,
            id: "run-invalid",
            error: { ...failed.error, details: "unsafe" },
          }),
        );
      const client = new ApiClient("", fetcher, 10);

      const failedRequest = client.requestStrategyActivation("strategy-1", {
        warnings: [],
        note: "Reviewed",
        idempotency_key: "activate-1",
      }).catch((reason: unknown) => reason);
      await vi.runAllTimersAsync();
      const error = await failedRequest;
      expect(error).toMatchObject({
        code: "stale_evidence",
        details: {},
        retryable: true,
      });
      expect(JSON.stringify(error)).not.toMatch(/api_key|raw_payload|secret/i);

      const invalidRequest = client.requestStrategyActivation("strategy-1", {
        warnings: [],
        note: "Reviewed",
        idempotency_key: "activate-2",
      }).catch((reason: unknown) => reason);
      await vi.runAllTimersAsync();
      await expect(invalidRequest).resolves.toMatchObject({ code: "invalid_response" });
    } finally {
      vi.useRealTimers();
    }
  });

  it("rejects unsafe request fields and invalid identifiers before fetching", async () => {
    const fetcher = vi.fn();
    const client = new ApiClient("", fetcher);

    await expect(client.requestStrategyActivation("strategy-1", {
      warnings: [],
      note: "Reviewed",
      idempotency_key: "activate-1",
      judge_override: true,
    } as never)).rejects.toMatchObject({ code: "invalid_request" });
    await expect(client.requestStrategyRollback("invalid\nidentity", {
      note: "Reviewed",
      idempotency_key: "rollback-1",
    })).rejects.toMatchObject({ code: "invalid_request" });
    await expect(client.createVersionedBacktest({
      strategy_version_id: "strategy-1",
      context_snapshot_id: "context-1",
      protocol: "unsafe",
    } as never)).rejects.toMatchObject({ code: "invalid_request" });
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("decodes the fixed capital-readiness contract without preserving raw extras", async () => {
    const gateCodes = [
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
    ];
    const payload = {
      assessment: {
        id: "assessment-1",
        strategy_version_id: "strategy-1",
        context_snapshot_id: "context-1",
        qlib_run_id: "qlib-1",
        policy_version: "capital-reference-v1",
        state: "shadow_observing",
        ready: false,
        metrics: {
          qlib_status: "completed",
          qlib_reason: null,
          qlib_incremental_rank_ic: 0.012,
          qlib_seed_runs: 20,
          dsr_probability: 0.96,
          pbo_probability: 0.18,
          execution_status: "unavailable",
          execution_observations: 7,
          execution_rmse: null,
          regime_status: "completed",
          shadow_observations: 31,
          shadow_sessions: 120,
          shadow_tracking_error: 0.002,
          warnings: ["execution_model_uncalibrated"],
          required_license_providers: ["market-data"],
          missing_license_providers: [],
        },
        gates: gateCodes.map((code) => ({ code, passed: code !== "execution_calibration", actual: true, required: true })),
        checksum: "a".repeat(64),
        created_at: "2026-08-20T08:00:00Z",
      },
    };
    const client = new ApiClient("", vi.fn().mockResolvedValue(jsonResponse(payload)));

    const result = await client.capitalReadiness("strategy-1");

    expect(result?.state).toBe("shadow_observing");
    expect(result?.metrics.qlib_seed_runs).toBe(20);
    expect(JSON.stringify(result)).not.toMatch(/raw_payload|api_key/i);
  });

  it("rejects incomplete capital gates and self-asserted Qlib reasons", async () => {
    const capitalFetcher = vi.fn().mockResolvedValue(jsonResponse({
      assessment: {
        id: "assessment-1",
        strategy_version_id: "strategy-1",
        context_snapshot_id: "context-1",
        qlib_run_id: null,
        policy_version: "capital-reference-v1",
        state: "blocked",
        ready: false,
        metrics: {
          qlib_status: "unavailable",
          qlib_reason: "provider said okay",
          qlib_incremental_rank_ic: null,
          qlib_seed_runs: 0,
          dsr_probability: null,
          pbo_probability: null,
          execution_status: "unavailable",
          execution_observations: 0,
          execution_rmse: null,
          regime_status: "unavailable",
          shadow_observations: 0,
          shadow_sessions: 0,
          shadow_tracking_error: null,
          warnings: [],
          required_license_providers: [],
          missing_license_providers: [],
        },
        gates: [],
        checksum: "a".repeat(64),
        created_at: "2026-08-20T08:00:00Z",
      },
    }));

    await expect(new ApiClient("", capitalFetcher).capitalReadiness()).rejects.toMatchObject({
      code: "invalid_response",
    });
  });

  it("records only user-confirmed execution observations with strict numeric input", async () => {
    const fetcher = vi.fn().mockResolvedValue(jsonResponse({
      id: "execution-1",
      strategy_version_id: "strategy-1",
      signal_id: "signal-1",
      executed_at: "2026-08-20T14:31:00Z",
      shares: 12,
      reference_price: 101.5,
      fill_price: 101.6,
      fees: 1.25,
      source: "user_confirmed",
      checksum: "b".repeat(64),
      created_at: "2026-08-20T14:32:00Z",
    }, 201));
    const client = new ApiClient("", fetcher);

    const result = await client.recordExecutionObservation({
      strategy_version_id: "strategy-1",
      signal_id: "signal-1",
      executed_at: "2026-08-20T14:31:00Z",
      shares: 12,
      fill_price: 101.6,
      fees: 1.25,
    });

    expect(result.source).toBe("user_confirmed");
    expect(JSON.stringify(result)).not.toContain("internal_model");
    await expect(client.recordExecutionObservation({
      strategy_version_id: "strategy-1",
      signal_id: "signal-1",
      executed_at: "2026-08-20T14:31:00Z",
      shares: Number.NaN,
      fill_price: 101.6,
      fees: 0,
    })).rejects.toMatchObject({ code: "invalid_request" });
  });

  it("records only explicit private-research data license attestations", async () => {
    const fetcher = vi.fn().mockResolvedValue(jsonResponse({
      id: "a".repeat(64),
      provider: "market-data",
      usage_scope: "private_research",
      terms_url: "https://licenses.example/market-data",
      document_checksum: "b".repeat(64),
      private_research_permitted: true,
      source: "user_attested",
      checksum: "a".repeat(64),
      expires_at: "2027-08-20T00:00:00Z",
      created_at: "2026-08-20T00:00:00Z",
    }, 201));
    const client = new ApiClient("", fetcher);

    const result = await client.recordDataLicenseAttestation({
      provider: "market-data",
      terms_url: "https://licenses.example/market-data",
      document_checksum: "b".repeat(64),
      expires_at: "2027-08-20T00:00:00Z",
      private_research_permitted: true,
    });

    expect(result.usage_scope).toBe("private_research");
    expect(JSON.parse(fetcher.mock.calls[0][1].body)).toEqual(expect.objectContaining({
      provider: "market-data",
      private_research_permitted: true,
    }));
    await expect(client.recordDataLicenseAttestation({
      provider: "market-data",
      terms_url: "https://licenses.example/market-data?api_key=secret",
      document_checksum: "b".repeat(64),
      expires_at: "2027-08-20T00:00:00Z",
      private_research_permitted: true,
    })).rejects.toMatchObject({ code: "invalid_request" });
  });
});
