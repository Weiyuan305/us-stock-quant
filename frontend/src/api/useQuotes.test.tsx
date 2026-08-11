import { act, renderHook, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ApiClient } from "./client";
import type { QuoteEvent, RealtimeQuote } from "./contracts";
import type { QuoteStreamLike } from "./quoteStream";
import { useQuotes } from "./useQuotes";

const AAPL: RealtimeQuote = {
  ticker: "AAPL",
  price: 200,
  bid: 199.99,
  ask: 200.01,
  last_size: 10,
  market_timestamp: "2026-08-07T14:30:00Z",
  received_at: "2026-08-07T14:30:00Z",
  provider: "alpaca",
  feed: "iex",
  latency_state: "realtime",
  market_session: "regular",
};

class FakeStream implements QuoteStreamLike {
  listeners = new Set<(event: QuoteEvent) => void>();
  connect = vi.fn(() => this.emit({ type: "snapshot", quotes: [] }));
  close = vi.fn();

  subscribe(listener: (event: QuoteEvent) => void) {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  emit(event: QuoteEvent) {
    this.listeners.forEach((listener) => listener(event));
  }
}

function fakeClient(configured = true): ApiClient {
  return {
    providerStatus: vi.fn().mockResolvedValue({
      usage_tier: "personal_research",
      generated_at: "2026-08-07T14:30:00Z",
      providers: [
        {
          provider: "alpaca",
          role: "realtime_quotes",
          configured,
          state: configured ? "healthy" : "unconfigured",
          last_success_at: null,
          message: null,
          usage: {},
        },
      ],
    }),
    quotes: vi.fn().mockResolvedValue({
      quotes: [AAPL],
      generated_at: "2026-08-07T14:30:00Z",
    }),
    alerts: vi.fn().mockResolvedValue({ alerts: [] }),
  } as unknown as ApiClient;
}

describe("useQuotes", () => {
  it("loads the REST snapshot then overlays WebSocket quote updates", async () => {
    const stream = new FakeStream();
    const client = fakeClient();
    const streamFactory = () => stream;
    const { result, unmount } = renderHook(() =>
      useQuotes(["AAPL"], { client, streamFactory }),
    );

    await waitFor(() => expect(result.current.connectionState).toBe("connected"));
    expect(result.current.quotes.AAPL.price).toBe(200);

    act(() => stream.emit({ type: "quote", quote: { ...AAPL, price: 201 } }));
    expect(result.current.quotes.AAPL.price).toBe(201);

    unmount();
    expect(stream.close).toHaveBeenCalledOnce();
    expect(stream.listeners.size).toBe(0);
  });

  it("reports unconfigured without opening a socket", async () => {
    const stream = new FakeStream();
    const client = fakeClient(false);
    const streamFactory = () => stream;
    const { result } = renderHook(() =>
      useQuotes(["AAPL"], {
        client,
        streamFactory,
      }),
    );

    await waitFor(() => expect(result.current.connectionState).toBe("unconfigured"));
    expect(stream.connect).not.toHaveBeenCalled();
  });

  it("opens the shared quote socket when Finnhub is configured without Alpaca", async () => {
    const stream = new FakeStream();
    const client = fakeClient(false);
    vi.mocked(client.providerStatus).mockResolvedValue({
      usage_tier: "personal_research",
      generated_at: "2026-08-07T14:30:00Z",
      providers: [
        {
          provider: "alpaca",
          role: "realtime_quotes",
          configured: false,
          state: "unconfigured",
          last_success_at: null,
          message: null,
          usage: {},
        },
        {
          provider: "finnhub",
          role: "realtime_quote_overflow",
          configured: true,
          state: "pending",
          last_success_at: null,
          message: null,
          usage: { streaming_symbols: 1, streaming_limit: 50 },
        },
      ],
    });
    const streamFactory = () => stream;

    const { result } = renderHook(() =>
      useQuotes(["AAPL"], { client, streamFactory }),
    );

    await waitFor(() => expect(result.current.connectionState).toBe("connected"));
    expect(stream.connect).toHaveBeenCalledOnce();
  });

  it("keeps the connection usable when one realtime provider fails", async () => {
    const stream = new FakeStream();
    const client = fakeClient();
    vi.mocked(client.providerStatus).mockResolvedValue({
      usage_tier: "personal_research",
      generated_at: "2026-08-07T14:30:00Z",
      providers: [
        {
          provider: "alpaca",
          role: "realtime_quotes",
          configured: true,
          state: "pending",
          last_success_at: null,
          message: null,
          usage: {},
        },
        {
          provider: "finnhub",
          role: "realtime_quote_overflow",
          configured: true,
          state: "healthy",
          last_success_at: "2026-08-07T14:30:00Z",
          message: null,
          usage: {},
        },
      ],
    });
    const streamFactory = () => stream;
    const { result } = renderHook(() =>
      useQuotes(["AAPL"], { client, streamFactory }),
    );
    await waitFor(() => expect(result.current.connectionState).toBe("connected"));

    act(() => {
      stream.emit({ type: "quote", quote: { ...AAPL, provider: "finnhub" } });
      stream.emit({
        type: "provider_status",
        provider: "alpaca",
        state: "authentication",
      });
    });

    expect(result.current.connectionState).toBe("connected");
    expect(result.current.quotes.AAPL.provider).toBe("finnhub");
  });

  it("marks browser disconnects as reconnecting without dropping the latest quote", async () => {
    const stream = new FakeStream();
    const client = fakeClient();
    const streamFactory = () => stream;
    const { result } = renderHook(() =>
      useQuotes(["AAPL"], { client, streamFactory }),
    );

    await waitFor(() => expect(result.current.connectionState).toBe("connected"));
    act(() => window.dispatchEvent(new Event("offline")));
    expect(result.current.connectionState).toBe("reconnecting");
    expect(result.current.quotes.AAPL.price).toBe(200);

    act(() => window.dispatchEvent(new Event("online")));
    expect(result.current.connectionState).toBe("connecting");
    act(() => stream.emit({ type: "quote", quote: { ...AAPL, price: 201 } }));
    expect(result.current.connectionState).toBe("connected");
  });
});
