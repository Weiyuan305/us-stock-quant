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

  it("presents a current closed-session quote as the latest close", () => {
    render(
      <LiveQuote
        quote={{
          ...quote,
          price: 308.26,
          market_timestamp: "2026-08-10T20:00:00Z",
          latency_state: "stale",
          market_session: "closed",
          provider: "twelve-data",
        }}
        referencePrice={313.33}
        referenceSession="2026-08-07"
      />,
    );

    expect(screen.getByText("$308.26")).toBeInTheDocument();
    expect(screen.getByText("最近收盘")).toBeInTheDocument();
    expect(screen.getByText("Twelve Data")).toBeInTheDocument();
    expect(screen.queryByText("已过期")).not.toBeInTheDocument();
    expect(screen.getByText("最近收盘").closest(".live-quote")).toHaveClass("quote-delayed");
  });

  it("uses the ranked daily close instead of showing an unavailable observation", () => {
    render(
      <LiveQuote
        quote={null}
        referencePrice={313.33}
        referenceSession="2026-08-07"
      />,
    );

    expect(screen.getByText("$313.33")).toBeInTheDocument();
    expect(screen.getByText("排名收盘")).toBeInTheDocument();
    expect(screen.getByText("Yahoo Finance")).toBeInTheDocument();
    expect(screen.getByText("2026-08-07")).toBeInTheDocument();
    expect(screen.queryByText("不可用")).not.toBeInTheDocument();
    expect(screen.getByText("排名收盘").closest(".live-quote")).toHaveClass("quote-delayed");
  });

  it.each([
    ["finnhub", "Finnhub"],
    ["massive", "Massive"],
  ])("labels %s quotes with the provider name", (provider, label) => {
    render(<LiveQuote quote={{ ...quote, provider }} referencePrice={200} />);

    expect(screen.getByText(label)).toBeInTheDocument();
  });
});
