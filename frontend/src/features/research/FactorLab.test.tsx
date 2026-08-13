import { render, screen } from "@testing-library/react";
import type { BacktestSummary } from "../../api/contracts";
import { FactorLab } from "./FactorLab";

it("labels cumulative backtest costs and turnover in their stored units", () => {
  const backtest: BacktestSummary = {
    id: "backtest-units",
    snapshot_id: "live-snapshot",
    mode: "live",
    strategy: "price-baseline-v2",
    parameters: { cost_bps: 15 },
    metrics: {
      full: {
        cagr: 0.105,
        sharpe: 0.83,
        maximum_drawdown: 0.088,
        costs: 12_627.557,
        turnover: 40.777,
      },
      benchmark: { cagr: 0.06 },
    },
    checksum: "checksum",
    created_at: "2026-08-13T00:00:00Z",
  };

  render(<FactorLab studies={[]} backtest={backtest} equity={[]} />);

  expect(screen.getByText("累计交易成本").nextElementSibling).toHaveTextContent("$12,627.56");
  expect(screen.getByText("累计换手").nextElementSibling).toHaveTextContent("40.78x");
  expect(screen.queryByText("1262755.7%")).not.toBeInTheDocument();
  expect(screen.queryByText("4077.7%")).not.toBeInTheDocument();
});
