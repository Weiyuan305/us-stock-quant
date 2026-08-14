import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ApiClient } from "./client";
import type { PortfolioHoldingSync } from "./contracts";
import { useHoldingSync } from "./useHoldingSync";

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((next) => {
    resolve = next;
  });
  return { promise, resolve };
}

function status(portfolioId: string, state: PortfolioHoldingSync["state"]): PortfolioHoldingSync {
  return {
    portfolio_id: portfolioId,
    run_id: `run-${portfolioId}`,
    state,
    items: [
      {
        ticker: portfolioId === "portfolio-new" ? "INTC" : "AAPL",
        stage: state === "running" ? "prices" : "complete",
        state,
        sources: {},
        data_as_of: null,
        last_success_at: null,
        error: null,
      },
    ],
  };
}

describe("useHoldingSync", () => {
  it("does not let an old portfolio request overwrite the new portfolio", async () => {
    const oldRequest = deferred<PortfolioHoldingSync>();
    const newRequest = deferred<PortfolioHoldingSync>();
    const client = {
      holdingSync: vi.fn((portfolioId: string) =>
        portfolioId === "portfolio-old" ? oldRequest.promise : newRequest.promise),
      retryHoldingSync: vi.fn(),
    } as unknown as ApiClient;
    const { result, rerender } = renderHook(
      ({ portfolioId }) => useHoldingSync(portfolioId, { client, pollIntervalMs: 60_000 }),
      { initialProps: { portfolioId: "portfolio-old" } },
    );

    rerender({ portfolioId: "portfolio-new" });
    await act(async () => {
      newRequest.resolve(status("portfolio-new", "ready"));
    });
    await waitFor(() => expect(result.current.status?.portfolio_id).toBe("portfolio-new"));
    await act(async () => {
      oldRequest.resolve(status("portfolio-old", "ready"));
    });

    expect(result.current.status?.portfolio_id).toBe("portfolio-new");
  });

  it("polls active work and stops once all ticker states are terminal", async () => {
    vi.useFakeTimers();
    const client = {
      holdingSync: vi
        .fn()
        .mockResolvedValueOnce(status("portfolio-intc", "running"))
        .mockResolvedValueOnce(status("portfolio-intc", "partial")),
      retryHoldingSync: vi.fn(),
    } as unknown as ApiClient;
    const { result } = renderHook(() =>
      useHoldingSync("portfolio-intc", { client, pollIntervalMs: 10 }),
    );

    await act(async () => Promise.resolve());
    expect(result.current.status?.state).toBe("running");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(result.current.status?.state).toBe("partial");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(client.holdingSync).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });
});
