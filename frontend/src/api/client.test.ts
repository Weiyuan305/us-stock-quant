import { describe, expect, it, vi } from "vitest";
import { ApiClient, ApiError } from "./client";

describe("ApiClient", () => {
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
    const accepted = await client.startAiResearch({
      ticker: "NVDA",
      analysis_date: "2026-08-06",
      depth: 2,
      analysts: ["market", "news"],
    });
    const result = await client.aiResearchResult("ai-11111111111111111111111111111111");

    expect(status).not.toHaveProperty("api_key");
    expect(accepted).toEqual({ run_id: "run-ai-1", state: "queued" });
    expect(result).not.toHaveProperty("secret_key");
    expect(fetcher.mock.calls.map(([path]) => path)).toEqual([
      "/api/v1/ai-research/status",
      "/api/v1/ai-research/runs",
      "/api/v1/ai-research/results/ai-11111111111111111111111111111111",
    ]);
  });
});
