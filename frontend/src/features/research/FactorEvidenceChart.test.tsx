import { render, screen } from "@testing-library/react";
import type { FactorEvidence } from "../../api/contracts";
import { FactorEvidenceChart } from "./FactorEvidenceChart";

const evidence: FactorEvidence = {
  factor_version_id: "factor-1", lifecycle_state: "rejected", semantic_trial_count: 3,
  first_hard_failure: "cost_rejected", analytics: {},
  equity: [
    { session: "2026-01-02", candidate: 1, SPY: 1, investable_equal_weight: 1 },
    { session: "2026-01-05", candidate: 1.02, SPY: 1.01, investable_equal_weight: 0.99 },
  ],
  partitions: [], benchmarks: ["SPY", "investable_equal_weight"],
  strategy_version_id: "strategy-1", backtest_id: "backtest-1", backtest_trial_id: "trial-1",
};

it("shows candidate and both immutable benchmark series", () => {
  render(<FactorEvidenceChart evidence={evidence} />);
  expect(screen.getByText("候选净值")).toBeInTheDocument();
  expect(screen.getByText("SPY")).toBeInTheDocument();
  expect(screen.getByText("同期可投资股票池等权")).toBeInTheDocument();
  expect(screen.getByRole("img")).toHaveAccessibleName(/候选净值、SPY/);
});
