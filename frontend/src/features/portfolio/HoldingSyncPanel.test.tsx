import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";
import type { PortfolioHoldingSync } from "../../api/contracts";
import { HoldingSyncPanel } from "./HoldingSyncPanel";

const status: PortfolioHoldingSync = {
  portfolio_id: "portfolio-intc",
  run_id: "run-intc",
  state: "partial",
  items: [
    {
      ticker: "AAPL",
      stage: "complete",
      state: "ready",
      sources: { history: "yahoo", fundamentals: "sec-edgar" },
      data_as_of: "2026-08-13",
      last_success_at: "2026-08-14T10:00:00Z",
      error: null,
    },
    {
      ticker: "INTC",
      stage: "prices",
      state: "failed",
      sources: {},
      data_as_of: null,
      last_success_at: null,
      error: { code: "history_unavailable", retryable: true, details: {} },
    },
  ],
};

it("shows ready evidence and a ticker-scoped retry without replacing the page", async () => {
  const retry = vi.fn();
  render(
    <HoldingSyncPanel
      status={status}
      loading={false}
      retrying={false}
      error={null}
      onRetry={retry}
    />,
  );

  expect(screen.getByText("AAPL 数据可用")).toBeInTheDocument();
  expect(screen.getByText("Yahoo · SEC EDGAR")).toBeInTheDocument();
  expect(screen.getByText("INTC 数据待修复")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "重试 INTC" }));
  expect(retry).toHaveBeenCalledOnce();
});

it("renders an active ticker stage as a polite live status", () => {
  render(
    <HoldingSyncPanel
      status={{
        portfolio_id: "portfolio-intc",
        run_id: "run-intc",
        state: "running",
        items: [{ ...status.items[1], state: "running", stage: "validating", error: null }],
      }}
      loading={false}
      retrying={false}
      error={null}
      onRetry={vi.fn()}
    />,
  );

  expect(screen.getByRole("status")).toHaveTextContent("验证代码");
});
