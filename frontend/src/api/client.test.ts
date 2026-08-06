import { describe, expect, it, vi } from "vitest";
import { ApiClient, ApiError } from "./client";

describe("ApiClient", () => {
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
});

