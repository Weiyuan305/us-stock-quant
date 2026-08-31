import { afterEach, describe, expect, it, vi } from "vitest";
import type { QuoteEvent } from "./contracts";
import {
  DesktopQuoteStream,
  QuoteStream,
  type SocketLike,
} from "./quoteStream";

class FakeSocket implements SocketLike {
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onclose: ((event: { code: number }) => void) | null = null;
  onerror: (() => void) | null = null;

  close() {
    this.onclose?.({ code: 1000 });
  }

  message(event: QuoteEvent) {
    this.onmessage?.({ data: JSON.stringify(event) });
  }

  closeUnexpectedly() {
    this.onclose?.({ code: 1006 });
  }
}

describe("QuoteStream", () => {
  afterEach(() => vi.useRealTimers());

  it("reconnects after one second and preserves the latest quote event", async () => {
    vi.useFakeTimers();
    const sockets: FakeSocket[] = [];
    const stream = new QuoteStream("/api/v1/quotes/stream", () => {
      const socket = new FakeSocket();
      sockets.push(socket);
      return socket;
    });
    const events: QuoteEvent[] = [];
    stream.subscribe((event) => events.push(event));
    stream.connect();
    sockets[0].message({
      type: "quote",
      quote: {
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
    });
    sockets[0].closeUnexpectedly();

    expect(events.at(-1)).toMatchObject({
      type: "provider_status",
      provider: "alpaca",
      state: "disconnected",
    });

    await vi.advanceTimersByTimeAsync(1000);

    expect(sockets).toHaveLength(2);
    stream.close();
  });

  it("does not reconnect after an explicit close", async () => {
    vi.useFakeTimers();
    const sockets: FakeSocket[] = [];
    const stream = new QuoteStream("/api/v1/quotes/stream", () => {
      const socket = new FakeSocket();
      sockets.push(socket);
      return socket;
    });
    stream.connect();
    stream.close();

    await vi.advanceTimersByTimeAsync(30_000);

    expect(sockets).toHaveLength(1);
  });
});

describe("DesktopQuoteStream", () => {
  it("receives validated events through Tauri without a renderer token", async () => {
    let listener: ((event: { payload: unknown }) => void) | undefined;
    const unlisten = vi.fn();
    const listen = vi.fn(async (_name: string, callback: typeof listener) => {
      listener = callback;
      return unlisten;
    });
    const invoke = vi.fn().mockResolvedValue(undefined);
    const stream = new DesktopQuoteStream({ invoke, listen });
    const received: QuoteEvent[] = [];
    stream.subscribe((event) => received.push(event));

    stream.connect();
    await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith("quote_stream_start"));
    listener?.({ payload: { type: "heartbeat", generated_at: "2026-08-31T08:00:00Z" } });

    expect(received).toEqual([
      { type: "heartbeat", generated_at: "2026-08-31T08:00:00Z" },
    ]);
    expect(JSON.stringify(invoke.mock.calls).toLowerCase()).not.toContain("token");
    stream.close();
    await vi.waitFor(() => expect(invoke).toHaveBeenCalledWith("quote_stream_stop"));
    expect(unlisten).toHaveBeenCalled();
  });
});
