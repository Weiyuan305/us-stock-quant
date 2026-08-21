import { render, screen } from "@testing-library/react";
import { DataStatusBanner } from "./DataStatusBanner";
import { RunProgress } from "./RunProgress";

const base = {
  snapshot_id: "demo-1",
  mode: "demo" as const,
  latest_session: "2026-08-05",
  created_at: "2026-08-05T21:00:00Z",
  provider: "deterministic-demo",
  providers: { prices: "deterministic-demo" },
  crosscheck_status: null,
  fundamental_coverage: null,
  macro_latest_date: null,
  symbol_count: 60,
  partial_count: 0,
  exclusions: [],
};

it("explains fresh stale blocked and partial states without color-only meaning", () => {
  const { rerender } = render(
    <DataStatusBanner status={{ ...base, state: "fresh", can_generate: true }} />,
  );
  expect(screen.getByText("数据已就绪")).toBeInTheDocument();
  expect(screen.getByText(/2026-08-05/)).toBeInTheDocument();

  rerender(<DataStatusBanner status={{ ...base, state: "stale", can_generate: false }} />);
  expect(screen.getByText("仅查看缓存")).toBeInTheDocument();

  rerender(<DataStatusBanner status={{ ...base, state: "blocked", can_generate: false }} />);
  expect(screen.getByText("需要刷新数据")).toBeInTheDocument();

  rerender(
    <DataStatusBanner status={{ ...base, state: "partial", can_generate: true, partial_count: 2 }} />,
  );
  expect(screen.getByText(/2 只股票已单独排除/)).toBeInTheDocument();
});

it("announces run progress and failure accessibly", () => {
  const { rerender } = render(
    <RunProgress run={{ id: "run-1", kind: "backtest", state: "running", progress: 0.42 }} />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("42%");

  rerender(
    <RunProgress
      run={{
        id: "run-1",
        kind: "backtest",
        state: "failed",
        progress: 1,
        error: { code: "run_failed", message: "No data", details: {}, retryable: false },
      }}
    />,
  );
  expect(screen.getByRole("alert")).toHaveTextContent("No data");
});

it("does not present the AI run placeholder as real percentage progress", () => {
  render(
    <RunProgress
      run={{ id: "run-ai", kind: "ai_single_stock", state: "running", progress: 0.1 }}
    />,
  );

  expect(screen.getByRole("status")).toHaveTextContent("多智能体分析进行中");
  expect(screen.queryByText("10%")).not.toBeInTheDocument();
});
