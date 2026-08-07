import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { RealtimeQuote } from "../api/contracts";
import { LiveQuote } from "./LiveQuote";

const quote: RealtimeQuote = {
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
};

describe("LiveQuote", () => {
  it.each([
    ["realtime", "实时"],
    ["delayed", "延迟"],
    ["stale", "已过期"],
    ["unavailable", "不可用"],
  ] as const)("shows %s state as text as well as color", (state, label) => {
    render(<LiveQuote quote={{ ...quote, latency_state: state }} referencePrice={200} />);

    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.getByText("+10.25%")).toBeInTheDocument();
  });
});
